# 官方 Playwright 镜像自带 Chromium 与系统依赖，省掉自己装浏览器
# 若该 tag 已下线，去 https://mcr.microsoft.com/v2/playwright/python/tags/list 查一个相近版本
ARG BASE=mcr.microsoft.com/playwright/python:v1.65.1-jammy
FROM ${BASE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DOUBAO_DATA_DIR=/data \
    TZ=Asia/Shanghai

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY checkin.py export_cookie.py ./

RUN mkdir -p /data/shots
VOLUME ["/data"]

# 常驻：签完等下一天 9:20，失败 1 小时重试。幂等，多跑不会重复领。
CMD ["python", "checkin.py", "--loop"]
