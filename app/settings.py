# -*- coding: utf-8 -*-
"""配置只从环境变量读取（统一技术约定）。"""
import os


def _dsn() -> str:
    return os.environ.get(
        "SAI_DATABASE_URL",
        "postgresql+psycopg2://postgres@127.0.0.1:5433/sai_assign_suggestion",
    )


DATABASE_URL = _dsn()
# 下界守卫：重试上限至少 1（≤0 会让重试循环不执行，建议将带空候选入库）
MAX_ATTEMPTS = max(1, int(os.environ.get("SAI_MAX_ATTEMPTS", "3")))
