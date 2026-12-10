# 豆包工作 每日签到（服务器版）

每天自动领豆包工作的 200 额度，周一翻倍 400。放到服务器、NAS 或云函数上跑，**不需要开着豆包客户端**。

一句话原理：把一份 Cookie 注入无头浏览器，UA 里带上客户端标识，活动页就当成电脑版客户端放行，然后把「每日签到」那个按钮点掉。

## 和现成项目的关系

同类的 `tututashu/doubao-auto-checkin` 做的是同一件事，但它系在本机客户端上：靠 Windows DPAPI / macOS 钥匙串解密客户端 Cookie 库，所以只能跑在装了客户端的那台机器。

这个项目把凭据来源换成了**一份可搬运的 Cookie**，于是能跑在服务器上：

| | 客户端版（现有项目） | 本项目 |
|---|---|---|
| 凭据来源 | 本机客户端 Cookie 库（DPAPI/钥匙串） | 一份 Cookie（JSON 或 `a=1; b=2`） |
| 运行位置 | 只有装了客户端的机器 | VPS / NAS / 群晖 / 云函数 / 容器 |
| 换机器 | 要重新解密 | 直接带走 Cookie |
| 首个 Cookie | 无需登录 | 本机 `export_cookie.py` 导一次 |
| Serverless | 不适合 | 支持（腾讯云 SCF 容器镜像） |

两者共用一个已验证的结论：活动页判断「是不是电脑版」，看的是 `navigator.userAgent` 里有没有 `SamanthaDoubao` 这个子串。

## 原理

1. 活动页 `https://www.doubao.com/pc/agent-explore` 的前端用正则 `/SamanthaDoubao/` 校验 `navigator.userAgent`，不带就被挡在「该活动仅支持在豆包电脑版参与」。
2. 签到卡片有稳定的 `data-reward-code="daily_signin"` 属性：未签时卡片里是一个 `button`，已签时 `button` 消失、换成对勾图标。所以幂等判断不靠文案，靠这个属性。
3. 全程走页面 UI，不调私有接口，不碰 `a_bogus` 之类的签名参数——签名由浏览器自己算。

## 快速开始

### 第 0 步：先在本机拿一份 Cookie

```bash
pip install pycryptodome      # 只有 --from-client 需要
python export_cookie.py --from-client    # Windows，读本机豆包工作客户端（零登录）
python export_cookie.py --login          # 跨平台，开个窗口扫码登录后导出
```

产出两份：

- `data/cookie.json` —— 带 domain 和过期时间的完整格式
- `data/cookie.txt` —— 一行紧凑格式，给塞不进长环境变量的云函数用

`--from-client` 会提示「客户端正在运行会锁库」，那就先把豆包工作彻底退出（托盘右键退出）再跑。解密全在本机内存完成，不联网。

### A. Docker（VPS / NAS / 群晖）

```bash
cp .env.example .env
# 编辑 .env，把 DOUBAO_COOKIE_FILE 指向挂载进来的 cookie.json
docker compose up -d
docker logs -f doubao-checkin
```

`data/` 挂到宿主机，截图和日志都留在那儿。容器内是常驻模式：签完等下一天 09:20，失败 1 小时重试。

想换时间改 `DOUBAO_SCHEDULE_HOUR` / `DOUBAO_SCHEDULE_MINUTE`。

国内拉不到 Docker Hub 的话，把基础镜像换成 `docker.m.daocloud.io/mcr.microsoft.com/playwright/python:v1.65.1-jammy`。

### B. 腾讯云函数（没有服务器）

见 [`scf/README.md`](scf/README.md)：容器镜像 + 定时触发器，Cookie 走环境变量，内存要给到 512 MB（Chromium 吃内存）。

### C. 裸机 / VPS（systemd 常驻，本次实装方式）

```bash
# 本机导出后传上去
scp data/cookie.json user@your-server:~/doubao-checkin/data/

# 服务器上
cd ~/doubao-checkin
bash deploy/install.sh
```

`install.sh` 会做四件事：装 `python3-venv`、建 venv 装 playwright、走镜像装 Chromium、注册 systemd 服务。装完 `journalctl -u doubao-checkin -f` 就能看日志。

不想用 systemd 也可以 cron：

```bash
20 9 * * * cd /path/to/doubao-work-checkin && DOUBAO_COOKIE_FILE=./data/cookie.json .venv/bin/python checkin.py >> data/cron.log 2>&1
```

## 用法

```bash
python checkin.py            # 签一次，输出一行 JSON
python checkin.py --dry-run  # 只探测能不能签，不点
python checkin.py --loop     # 常驻定时
```

返回：

```json
{"result":"success","report":"豆包工作签到成功，200 额度已到账","mode":"cookie","needs_attention":false,"screenshot":"/app/data/shots/result-20261209-092003.png"}
```

`result` 取值：`success` / `already` / `dry-run` / `client_only` / `auth_error` / `network` / `unknown` / `error`。

退出码：`0` 成功或已签到，`1` 失败，`2` 配置错误（比如没给 Cookie）。接 cron 时可以直接看退出码。

## 什么时候跑 / 错过怎么办

`--loop` 是个常驻进程，结构是「先跑一次，再睡到下一个时间点」：

| 情况 | 行为 |
|---|---|
| 服务启动（开机 / 重启 / 崩溃被 systemd 拉起） | **立刻签一次**，当天就补上了 |
| 到点执行失败（网络等） | 隔 `DOUBAO_POLL_SECONDS`（默认 1 小时）重试，直到成功为止 |
| 成功、或当天已签过 | 睡到下一个 `DOUBAO_SCHEDULE_HOUR:MINUTE`（默认 09:20） |

所以「9:20 那一刻机器没开」不等于漏签，只要当天开过机就会补。唯一补不回来的是**一整天都没开机**——额度当天 24 点过期，过了零点连重试的机会都没有。

用 cron 的话没有这个能力：只有到点那一次，失败就等明天。想要兜底就用 `--loop` + systemd。

## 环境变量

| 变量 | 说明 |
|---|---|
| `DOUBAO_COOKIE` | Cookie 内容，`a=1; b=2` 或 JSON 数组 |
| `DOUBAO_COOKIE_FILE` | 从文件读 Cookie，`DOUBAO_COOKIE` 为空时生效 |
| `DOUBAO_SCHEDULE_HOUR` / `_MINUTE` | 常驻模式下每天几点跑，默认 9:20 |
| `DOUBAO_POLL_SECONDS` | 失败重试间隔，默认 3600 |
| `DOUBAO_CLIENT_UA_VERSION` | UA 里的 `SamanthaDoubao/<版本>`，默认 2.33.3 |
| `DOUBAO_WAIT_MS` | 页面加载后等待毫秒，默认 7000 |
| `DOUBAO_BUDGET_SECONDS` | 单次运行时间预算，默认 300 |
| `DOUBAO_DATA_DIR` | 数据目录，默认 `./data`，Docker 里是 `/data` |
| `DOUBAO_NOTIFY` | 通知通道，逗号分隔：`serverchan,wecom,telegram,bark,webhook` |
| `DOUBAO_NOTIFY_ON_ALREADY` | 设为 `1` 时「今日已签到」也发通知 |
| `DOUBAO_NOTIFY_ON_SUCCESS` | 设为 `1` 时签到成功也发通知（默认只在失败时发） |

通知默认**只在失败时发**，成功和已签到静默。

| 通道 | 需要的变量 |
|---|---|
| `serverchan` | `SERVERCHAN_KEY` |
| `wecom` | `WECOM_WEBHOOK` |
| `feishu` | `FEISHU_WEBHOOK` |
| `telegram` | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`；可选 `TELEGRAM_THREAD_ID`（话题）、`TELEGRAM_PROXY`（走代理） |
| `bark` | `BARK_URL` |
| `webhook` | `CUSTOM_WEBHOOK`；可选 `CUSTOM_WEBHOOK_TOKEN`，会作为 `X-Relay-Token` 请求头发出去 |

> ⚠️ **国内服务器直连 `api.telegram.org` 是不通的**（实测返回 `000`、12 秒超时，DNS 还会被污染）。要在服务器上收 TG，得先给它一个境外出口。嫌麻烦就用**飞书**或**企业微信**，国内直连，不需要任何代理，配置也简单。

## 排错

| 现象 | 处理 |
|---|---|
| `client_only` | UA 伪装失效了。先把 `DOUBAO_CLIENT_UA_VERSION` 调成客户端当前版本，再跑一次 |
| `auth_error` | Cookie 过期，重新 `export_cookie.py` 导一份 |
| `unknown` / `no_card` | 页面改版，打开 `data/shots/` 最新截图看实际结构，多半是 `data-reward-code` 变了 |
| `network` | 机器出不去外网，或 DNS 有问题。脚本已按 5/15/30 秒退避重试 |
| 容器里 OOM | 给到 512 MB 以上，Chromium 冷启动吃内存 |
| `--from-client` 报锁库 | 豆包工作还在运行，托盘右键彻底退出再导 |

## 实测记录

本机 Windows 11 + 豆包工作客户端（数据目录 `%LOCALAPPDATA%\DoubaoWork`，不是老版 `Doubao`，脚本和导出器都按「目录名含 doubao 且带 Local State」探测，两种都覆盖）。

| 日期 | 场景 | 结果 |
|---|---|---|
| 2026-12-08 | 客户端 Cookie + 客户端 UA | 正常显示「每日签到 +200 额度」 |
| 2026-12-08 | 同一份 Cookie + 普通 Chrome UA | 被拦：该活动仅支持在豆包电脑版参与 |
| 2026-12-08 | 纯 Cookie 注入无头浏览器（无任何客户端环境） | 判定「今日已签到」，未触发 `client_only` |
| 2026-12-08 | 腾讯云 Ubuntu 24.04（4 核 / 3.6G 内存），纯 Cookie + systemd 常驻 | 跑通，返回 `already`，自动排到次日 09:20 |
| 2026-12-09 09:20 | 服务器定时自动执行，全程无人值守 | **`success`**：点中「每日签到」，累计额度 200 → 400 |
| 2026-12-10 09:20 | 第二天继续自动执行 | **`success`**，累计额度 400 → 600 |

对照组只差 UA 一个变量，说明凭据本身不带客户端绑定，服务器方案成立。服务器侧进程内存峰值 655 MB，给 1G 以上的机器都不紧。

2026-12-09 那次是完整的端到端验证，日志时间线：

```
09:20:00  载入 23 条 Cookie
09:20:08  已点击「每日签到」按钮
09:20:11  关闭浮层「关闭」
09:20:13  结果: success — 200 额度已到账
09:20:13  下次运行: 2026-12-10 09:20:00
```

截图里「每日签到」卡片已变成对勾、额度从 200 涨到 400，确认不是误判。

若你跑到的 `result` 是 `unknown` / `no_card`，基本就是页面改版，按 `data/shots/` 最新截图改 `CARD_SEL` 即可。

## 风险与免责

- 非官方工具，与字节跳动 / 豆包无隶属关系。页面改版、校验升级都可能让它失效。
- 只操作你自己的登录态，不批量、不代他人签到。Cookie 等同于账号凭据，别提交进仓库、别发给别人。
- 多账号、自动化滥用、商业转售这类用法不在支持范围，风险自负。
- 签到规则以豆包官方为准。额度当天 24 点过期，脚本只是为了让你别漏领。

## License

MIT。思路来自 [tututashu/doubao-auto-checkin](https://github.com/tututashu/doubao-auto-checkin) 的公开结论（UA 判据、幂等思路），本项目的差异是凭据可搬运与服务端部署。
