"""add seo report projects

Revision ID: e6f7a8b9c0d1
Revises: d4e5f6a7b8c9
Create Date: 2026-11-25 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e6f7a8b9c0d1"
down_revision: Union[str, Sequence[str], None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "seo_report_projects",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("website_url", sa.String(length=2048), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("assigned_to_id", sa.Integer(), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["assigned_to_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_seo_report_projects_name", "seo_report_projects", ["name"], unique=False)
    op.create_index("ix_seo_report_projects_status", "seo_report_projects", ["status"], unique=False)
    op.create_index("ix_seo_report_projects_assigned_to_id", "seo_report_projects", ["assigned_to_id"], unique=False)
    op.create_index("ix_seo_report_projects_created_at", "seo_report_projects", ["created_at"], unique=False)
    op.create_index("ix_seo_report_projects_updated_at", "seo_report_projects", ["updated_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_seo_report_projects_updated_at", table_name="seo_report_projects")
    op.drop_index("ix_seo_report_projects_created_at", table_name="seo_report_projects")
    op.drop_index("ix_seo_report_projects_assigned_to_id", table_name="seo_report_projects")
    op.drop_index("ix_seo_report_projects_status", table_name="seo_report_projects")
    op.drop_index("ix_seo_report_projects_name", table_name="seo_report_projects")
    op.drop_table("seo_report_projects")
