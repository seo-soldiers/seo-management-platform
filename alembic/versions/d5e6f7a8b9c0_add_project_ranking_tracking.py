"""add project ranking tracking

Revision ID: d5e6f7a8b9c0
Revises: a2b3c4d5e6f7
Create Date: 2026-11-26 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d5e6f7a8b9c0"
down_revision: Union[str, Sequence[str], None] = "a2b3c4d5e6f7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "seo_report_ranking_targets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("keyword", sa.String(length=500), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["seo_report_projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_seo_report_ranking_targets_project_id", "seo_report_ranking_targets", ["project_id"], unique=False)
    op.create_index("ix_seo_ranking_targets_project_url_keyword", "seo_report_ranking_targets", ["project_id", "url", "keyword"], unique=True)

    op.create_table(
        "seo_report_ranking_updates",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("checked_date", sa.Date(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=True),
        sa.Column("serp_page", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="not_ranking"),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["target_id"], ["seo_report_ranking_targets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_seo_report_ranking_updates_target_id", "seo_report_ranking_updates", ["target_id"], unique=False)
    op.create_index("ix_seo_ranking_updates_target_date", "seo_report_ranking_updates", ["target_id", "checked_date"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_seo_ranking_updates_target_date", table_name="seo_report_ranking_updates")
    op.drop_index("ix_seo_report_ranking_updates_target_id", table_name="seo_report_ranking_updates")
    op.drop_table("seo_report_ranking_updates")
    op.drop_index("ix_seo_ranking_targets_project_url_keyword", table_name="seo_report_ranking_targets")
    op.drop_index("ix_seo_report_ranking_targets_project_id", table_name="seo_report_ranking_targets")
    op.drop_table("seo_report_ranking_targets")
