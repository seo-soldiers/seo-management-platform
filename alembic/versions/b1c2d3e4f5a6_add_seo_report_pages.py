"""add seo report pages

Revision ID: b1c2d3e4f5a6
Revises: f7a8b9c0d1e2
Create Date: 2026-11-25 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b1c2d3e4f5a6"
down_revision: Union[str, Sequence[str], None] = "f7a8b9c0d1e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "seo_report_pages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("page_type", sa.String(length=40), nullable=False, server_default="other"),
        sa.Column("source", sa.String(length=40), nullable=False, server_default="sitemap"),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("last_crawled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["seo_report_projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_seo_report_pages_project_id", "seo_report_pages", ["project_id"], unique=False)
    op.create_index("ix_seo_report_pages_page_type", "seo_report_pages", ["page_type"], unique=False)
    op.create_index("ix_seo_report_pages_project_url", "seo_report_pages", ["project_id", "url"], unique=True)
    op.create_index("ix_seo_report_pages_project_type", "seo_report_pages", ["project_id", "page_type"], unique=False)
    op.create_index("ix_seo_report_pages_created_at", "seo_report_pages", ["created_at"], unique=False)
    op.create_index("ix_seo_report_pages_updated_at", "seo_report_pages", ["updated_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_seo_report_pages_updated_at", table_name="seo_report_pages")
    op.drop_index("ix_seo_report_pages_created_at", table_name="seo_report_pages")
    op.drop_index("ix_seo_report_pages_project_type", table_name="seo_report_pages")
    op.drop_index("ix_seo_report_pages_project_url", table_name="seo_report_pages")
    op.drop_index("ix_seo_report_pages_page_type", table_name="seo_report_pages")
    op.drop_index("ix_seo_report_pages_project_id", table_name="seo_report_pages")
    op.drop_table("seo_report_pages")
