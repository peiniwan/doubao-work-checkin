# 部署到腾讯云函数（SCF）

没有服务器也能跑，每月免费额度足够。推荐用**容器镜像**方式：SCF 的普通 Python
运行时不带 Chromium，自己打层很折腾。

## 步骤

### 1. 构建并推送镜像

容器镜像服务在腾讯云控制台「容器镜像服务」里开个人版（免费），拿到命名空间。

```bash
docker build -t ccr.ccs.tencentyun.com/<命名空间>/doubao-checkin:latest .
docker login ccr.ccs.tencentyun.com
docker push ccr.ccs.tencentyun.com/<命名空间>/doubao-checkin:latest
```

镜像里 CMD 是 `--loop` 常驻模式，云函数里要覆盖成单次执行，见第 3 步。

### 2. 新建函数

- 创建方式：**容器镜像**
- 镜像：上面推上去的地址
- 启动命令：`python checkin.py`
- 内存：**512 MB 起**（Chromium 吃内存，256 MB 会 OOM）
- 超时时间：**300 秒**

### 3. 环境变量

云函数每次冷启动是干净容器，`/data` 不保留，所以 Cookie 走环境变量而不是文件。

```
DOUBAO_COOKIE=<data/cookie.txt 的全部内容>
DOUBAO_DATA_DIR=/tmp/data
DOUBAO_WAIT_MS=7000
```

`cookie.txt` 是 `export_cookie.py` 导出的紧凑格式，一行，约 1.5 KB，塞得进
SCF 的环境变量长度限制。

### 4. 定时触发器

函数配置 → 触发器 → 定时触发器，Cron 表达式（腾讯云是 **7 段**，秒在最前）：

```
0 20 9 * * * *
```

每天 09:20 触发一次。要兜底可以再加一个 `0 20 */4 * * * *`（每 4 小时），
脚本幂等，已签到会立即返回 `already`，不会重复领。

### 5. 通知

云函数本身不给你发消息，失败容易没人知道。建议开一个通道，例如 Server 酱：

```
DOUBAO_NOTIFY=serverchan
SERVERCHAN_KEY=SCT...
```

失败时才会推送（`already` 默认不发）。

## 注意

- 截图落在 `/tmp/data/shots`，函数实例销毁后就没了。云函数场景看返回值里的
  `report` 就够，要看图请用 Docker。
- 容器镜像函数的冷启动约 10～30 秒，Chromium 首次启动还要几秒，300 秒超时够用。
- 海外机房 IP（GitHub Actions 那类）跑国内产品容易被风控，SCF 是国内节点，
  这条风险小很多。
