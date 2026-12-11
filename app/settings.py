# -*- coding: utf-8 -*-
"""配置只从环境变量读取（统一技术约定）。"""
import os


def _dsn() -> str:
    return os.environ.get(
        "SAI_DATABASE_URL",
        "postgresql+psycopg2://postgres@127.0.0.1:5433/sai_assign_suggestion",
    )


DATABASE_URL = _dsn()
MAX_ATTEMPTS = int(os.environ.get("SAI_MAX_ATTEMPTS", "3"))
