"""add seo report impressions

Revision ID: e1f2a3b4c5d6
Revises: d1e2f3a4b5c6
Create Date: 2026-11-26 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e1f2a3b4c5d6"
down_revision: Union[str, Sequence[str], None] = "d1e2f3a4b5c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "seo_report_impressions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("impressions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["seo_report_projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_seo_report_impressions_project_id", "seo_report_impressions", ["project_id"], unique=False)
    op.create_index("ix_seo_report_impressions_date", "seo_report_impressions", ["date"], unique=False)
    op.create_index("ix_seo_report_impressions_project_date", "seo_report_impressions", ["project_id", "date"], unique=True)
    op.create_index("ix_seo_report_impressions_created_at", "seo_report_impressions", ["created_at"], unique=False)
    op.create_index("ix_seo_report_impressions_updated_at", "seo_report_impressions", ["updated_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_seo_report_impressions_updated_at", table_name="seo_report_impressions")
    op.drop_index("ix_seo_report_impressions_created_at", table_name="seo_report_impressions")
    op.drop_index("ix_seo_report_impressions_project_date", table_name="seo_report_impressions")
    op.drop_index("ix_seo_report_impressions_date", table_name="seo_report_impressions")
    op.drop_index("ix_seo_report_impressions_project_id", table_name="seo_report_impressions")
    op.drop_table("seo_report_impressions")
