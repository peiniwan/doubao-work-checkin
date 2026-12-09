# 部署到 VPS / NAS（systemd）

本项目实装环境：腾讯云 Ubuntu 24.04（4 核 / 3.6G 内存），进程峰值内存 655 MB。

## 一键安装

前提：机器上有 `data/cookie.json`。

```bash
# 本机
scp data/cookie.json user@server:~/doubao-checkin/data/

# 服务器
cd ~/doubao-checkin
bash deploy/install.sh
```

`install.sh` 依次做：

1. `apt install python3.12-venv`（Ubuntu 24.04 不自带）
2. 建 `.venv`，从清华源装 `playwright==1.65.1`
3. 走 `npmmirror` 镜像装 Chromium + 系统依赖（约 126 MB，实测 57 秒）
4. 把 `doubao-checkin.service` 装到 `/etc/systemd/system/`，替换路径与运行用户，`enable --now`

## 手动步骤

```bash
sudo apt-get update && sudo apt-get install -y python3.12-venv
python3 -m venv .venv
.venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
PLAYWRIGHT_DOWNLOAD_HOST=https://npmmirror.com/mirrors/playwright/ \
  .venv/bin/python -m playwright install --with-deps chromium

sudo cp deploy/doubao-checkin.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now doubao-checkin
```

## 日常运维

```bash
# 看日志
journalctl -u doubao-checkin -f

# 看状态（含下次运行时间在日志里）
systemctl status doubao-checkin

# 手动跑一次，不点
cd ~/doubao-checkin && DOUBAO_COOKIE_FILE=$PWD/data/cookie.json .venv/bin/python checkin.py --dry-run

# 改签到时间
sudo systemctl edit doubao-checkin    # 加 Environment=DOUBAO_SCHEDULE_HOUR=8
sudo systemctl restart doubao-checkin
```

## 更新代码

服务器上是直接解包部署的，没有 git 仓库，覆盖文件即可：

```bash
# 本机重新打包（排除 data，别把 cookie 传上去）
tar czf /tmp/dwc.tgz --exclude=./data --exclude=./__pycache__ .
scp /tmp/dwc.tgz user@server:/tmp/
ssh user@server 'tar xzf /tmp/dwc.tgz -C ~/doubao-checkin && sudo systemctl restart doubao-checkin'
```

## Cookie 失效了

签到会返回 `auth_error`。本机重新导一份，覆盖服务器上的 `data/cookie.json`，然后：

```bash
sudo systemctl restart doubao-checkin
```

Cookie 有效期内不用重复导，一般能撑几个月。

## 卸载

```bash
sudo systemctl disable --now doubao-checkin
sudo rm /etc/systemd/system/doubao-checkin.service
sudo systemctl daemon-reload
rm -rf ~/doubao-checkin ~/.cache/ms-playwright
```
