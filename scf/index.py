# -*- coding: utf-8 -*-
"""腾讯云函数（SCF）入口。

两种用法：
1. 容器镜像方式（推荐）：直接用仓库根目录的 Dockerfile 构建镜像，SCF 里把
   启动命令改成 `python checkin.py`，不需要这个文件，定时触发器每天跑一次。
2. Python 运行时方式：把本仓库连同 playwright 依赖打进层，函数入口设为
   `index.main_handler`。此时必须把数据目录指到 /tmp（只有它可写）。

返回体是调用时能直接看到的签到结果。
"""

import json
import os
import pathlib
import sys

os.environ.setdefault("DOUBAO_DATA_DIR", "/tmp/data")

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import checkin  # noqa: E402


def main_handler(event, context):
    try:
        out = checkin.run_once()
    except checkin.ConfigError as exc:
        out = {"result": "config_error", "report": str(exc), "needs_attention": True}
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json; charset=utf-8"},
        "body": json.dumps(out, ensure_ascii=False),
    }
