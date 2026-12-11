# -*- coding: utf-8 -*-
"""pytest 固定装置：真实 PostgreSQL 16 环境（SAI_DATABASE_URL，默认 127.0.0.1:5433/sai_2565）。

流程：确保库存在 → alembic upgrade head（不 create_all 绕迁移）→ 种子数据 → 配置桩。
"""
import os
import sys
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

os.environ.setdefault("SAI_DATABASE_URL", "postgresql+psycopg2://postgres@127.0.0.1:5433/sai_assign_suggestion")
os.environ.setdefault("SAI_MAX_ATTEMPTS", "3")

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402

from app.db import Base  # noqa: E402
from app import models  # noqa: F401,E402
from app.main import app  # noqa: E402
from app.service import gateway_stub, crm_stub, iam_stub, message_stub, ranking_stub  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

DSN = os.environ["SAI_DATABASE_URL"]
ADMIN_DSN = DSN.rsplit("/", 1)[0] + "/postgres"

ORG = uuid.UUID("11111111-1111-1111-1111-111111111111")
SITE = uuid.UUID("22222222-2222-2222-2222-222222222222")

# 虚构员工（全虚构姓名，仅作隐私断言的"真实姓名"替身）
SUPERVISOR = {"staff_no": 201, "name": "沈国栋", "role": "supervisor"}
REPS = [
    {"staff_no": 301, "name": "林晓峰", "role": "rep"},
    {"staff_no": 302, "name": "陈静怡", "role": "rep"},
    {"staff_no": 303, "name": "周子昂", "role": "rep"},
]
TOP3 = [301, 302, 303]
# 排序桩给出的因子原始值（每名候选不同；真实值来自 S2 五因子排序工单）
FACTOR_VALUES = {
    301: {"industry_match": 0.92, "workload": 0.55, "win_rate": 0.78},
    302: {"industry_match": 0.88, "workload": 0.30, "win_rate": 0.81},
    303: {"industry_match": 0.71, "workload": 0.82, "win_rate": 0.66},
}


def _ensure_db() -> None:
    admin = create_engine(ADMIN_DSN, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.execute(text(
            "SELECT 1 FROM pg_database WHERE datname = 'sai_assign_suggestion'")).scalar()
        if not exists:
            conn.execute(text("CREATE DATABASE sai_assign_suggestion"))
    admin.dispose()


def _migrate() -> None:
    eng = create_engine(DSN)
    with eng.connect() as conn:
        for t in ("lead_assign_suggestions", "leads", "staff", "alembic_version"):
            conn.execute(text(f"DROP TABLE IF EXISTS {t} CASCADE"))
        conn.commit()
    eng.dispose()
    cfg = Config(str(REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO / "alembic"))
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session", autouse=True)
def _setup_db():
    _ensure_db()
    _migrate()
    yield


@pytest.fixture()
def db():
    eng = create_engine(DSN)
    Session = sessionmaker(bind=eng)
    s = Session()
    yield s
    s.close()
    eng.dispose()


@pytest.fixture()
def seeded(db):
    """清表后种入员工与两条线索，配置桩。"""
    for t in ("lead_assign_suggestions", "leads", "staff"):
        db.execute(text(f"DELETE FROM {t}"))
    db.commit()

    staff_rows = {}
    for meta in [SUPERVISOR] + REPS:
        s = models_staff(db, meta)
        staff_rows[meta["staff_no"]] = s
    iam_stub.staff_by_no = {m["staff_no"]: {**m, "id": staff_rows[m["staff_no"]].id}
                            for m in [SUPERVISOR] + REPS}

    lead_free = models_lead(db, "智能制造", "客户希望对接自动化设备供应链资源", "A档", owner=None)
    lead_owned = models_lead(db, "食品饮料", "需要渠道分销资源对接", "B档", owner=staff_rows[301].id)

    ranking_stub.top3 = [{"staff_no": n, "factor_values": FACTOR_VALUES[n]} for n in TOP3]
    gateway_stub.scenario = "valid"
    gateway_stub.calls.clear()
    crm_stub.calls.clear()
    message_stub.notifications.clear()
    db.commit()
    return {"staff": staff_rows, "lead_free": lead_free, "lead_owned": lead_owned}


def models_staff(db, meta):
    from app.models import Staff
    s = Staff(org_id=ORG, site_id=SITE, staff_no=meta["staff_no"],
              name=meta["name"], role=meta["role"])
    db.add(s)
    db.commit()
    db.refresh(s)
    return s


def models_lead(db, industry, summary, tier, owner):
    from app.models import Lead
    l = Lead(org_id=ORG, site_id=SITE, industry=industry,
             requirement_summary=summary, initial_tier=tier, owner_staff_id=owner)
    db.add(l)
    db.commit()
    db.refresh(l)
    return l


@pytest.fixture()
def client():
    return TestClient(app)


def staff_id(seeded, no: int) -> uuid.UUID:
    return seeded["staff"][no].id
