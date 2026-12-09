#!/usr/bin/env bash
# 在目标 Linux 机器上执行：bash deploy/install.sh
# 前提：已经有 data/cookie.json（在本机跑 export_cookie.py 导出后传上来）
set -euo pipefail

APP_DIR="${APP_DIR:-$HOME/doubao-checkin}"
RUN_USER="${RUN_USER:-$(id -un)}"
PIP_INDEX="${PIP_INDEX:-https://pypi.tuna.tsinghua.edu.cn/simple}"
PW_HOST="${PLAYWRIGHT_DOWNLOAD_HOST:-https://npmmirror.com/mirrors/playwright/}"

cd "$APP_DIR"

if [ ! -f data/cookie.json ]; then
  echo "✗ 缺 data/cookie.json"
  echo "  先在本机运行 python export_cookie.py --from-client，再把它传到 $APP_DIR/data/"
  exit 1
fi

echo "==> 安装系统依赖"
sudo apt-get update -qq
sudo apt-get install -y -qq python3.12-venv >/dev/null

echo "==> 建 venv 并装 playwright"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
.venv/bin/pip install -q -i "$PIP_INDEX" --upgrade pip
.venv/bin/pip install -q -i "$PIP_INDEX" -r requirements.txt

echo "==> 装 Chromium（走镜像，约 150MB）"
PLAYWRIGHT_DOWNLOAD_HOST="$PW_HOST" .venv/bin/python -m playwright install --with-deps chromium

echo "==> 注册 systemd 服务"
mkdir -p data/shots
sudo cp deploy/doubao-checkin.service /etc/systemd/system/doubao-checkin.service
sudo sed -i "s#/home/ubuntu/doubao-checkin#$APP_DIR#g; s#^User=ubuntu#User=$RUN_USER#" \
  /etc/systemd/system/doubao-checkin.service
sudo sed -i "s#^Group=ubuntu#Group=$RUN_USER#" /etc/systemd/system/doubao-checkin.service
sudo systemctl daemon-reload
sudo systemctl enable doubao-checkin
sudo systemctl restart doubao-checkin

sleep 3
systemctl status doubao-checkin --no-pager -l | head -15
echo
echo "查看日志： journalctl -u doubao-checkin -f"
echo "手动跑一次： cd $APP_DIR && DOUBAO_COOKIE_FILE=$APP_DIR/data/cookie.json .venv/bin/python checkin.py --dry-run"
