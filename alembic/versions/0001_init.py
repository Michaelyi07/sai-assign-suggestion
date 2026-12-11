# -*- coding: utf-8 -*-
"""0001 init: staff / leads / lead_assign_suggestions（统一七列约定）。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0001_init"
down_revision = None
branch_labels = None
depends_on = None

_COLS = (
    "id UUID PRIMARY KEY, "
    "org_id UUID NOT NULL, "
    "site_id UUID NOT NULL, "
)


def upgrade() -> None:
    op.execute("""
        CREATE TABLE staff (
            id UUID PRIMARY KEY,
            org_id UUID NOT NULL,
            site_id UUID NOT NULL,
            staff_no INTEGER NOT NULL UNIQUE,
            name VARCHAR(80) NOT NULL,
            role VARCHAR(20) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by UUID,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            deleted_at TIMESTAMPTZ
        )
    """)
    op.execute("""
        CREATE TABLE leads (
            id UUID PRIMARY KEY,
            org_id UUID NOT NULL,
            site_id UUID NOT NULL,
            industry VARCHAR(80) NOT NULL,
            requirement_summary TEXT NOT NULL,
            initial_tier VARCHAR(20) NOT NULL,
            owner_staff_id UUID REFERENCES staff(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by UUID,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            deleted_at TIMESTAMPTZ
        )
    """)
    op.execute("""
        CREATE TABLE lead_assign_suggestions (
            id UUID PRIMARY KEY,
            org_id UUID NOT NULL,
            site_id UUID NOT NULL,
            lead_id UUID NOT NULL REFERENCES leads(id),
            status VARCHAR(20) NOT NULL DEFAULT 'pending_review',
            ranking_snapshot JSONB NOT NULL,
            model_request_snapshot JSONB NOT NULL,
            candidates JSONB NOT NULL DEFAULT '[]'::jsonb,
            violations JSONB NOT NULL DEFAULT '[]'::jsonb,
            attempts INTEGER NOT NULL DEFAULT 0,
            selected_staff_id UUID,
            decided_by UUID,
            decision_reason TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            created_by UUID,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            deleted_at TIMESTAMPTZ
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS lead_assign_suggestions")
    op.execute("DROP TABLE IF EXISTS leads")
    op.execute("DROP TABLE IF EXISTS staff")
