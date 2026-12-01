"""add seo report weekly reports

Revision ID: d6e7f8a9b0c1
Revises: c4d5e6f7a8b9
Create Date: 2026-11-30 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d6e7f8a9b0c1"
down_revision: Union[str, Sequence[str], None] = "c4d5e6f7a8b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "seo_report_weekly_reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("project_name_snapshot", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("project_start_date", sa.Date(), nullable=True),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False, server_default="In Progress"),
        sa.Column("client_greeting", sa.String(length=200), nullable=False, server_default="Dear Client,"),
        sa.Column("intro_text", sa.Text(), nullable=False, server_default=""),
        sa.Column("overview_items", sa.JSON(), nullable=True),
        sa.Column("onpage_title", sa.String(length=200), nullable=False, server_default="ON-PAGE :"),
        sa.Column("onpage_items", sa.JSON(), nullable=True),
        sa.Column("offpage_title", sa.String(length=200), nullable=False, server_default="OFF PAGE:"),
        sa.Column("offpage_items", sa.JSON(), nullable=True),
        sa.Column("closing_text", sa.Text(), nullable=False, server_default="Best regards,\nFreshora Digital Technologies"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["seo_report_projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_seo_report_weekly_reports_date", "seo_report_weekly_reports", ["report_date"], unique=False)
    op.create_index("ix_seo_report_weekly_reports_project_date", "seo_report_weekly_reports", ["project_id", "report_date"], unique=False)
    op.create_index(op.f("ix_seo_report_weekly_reports_project_id"), "seo_report_weekly_reports", ["project_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_seo_report_weekly_reports_project_id"), table_name="seo_report_weekly_reports")
    op.drop_index("ix_seo_report_weekly_reports_project_date", table_name="seo_report_weekly_reports")
    op.drop_index("ix_seo_report_weekly_reports_date", table_name="seo_report_weekly_reports")
    op.drop_table("seo_report_weekly_reports")
