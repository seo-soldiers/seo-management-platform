"""add seo report page sitemap lastmod

Revision ID: c1d2e3f4a5b6
Revises: b1c2d3e4f5a6
Create Date: 2026-11-25 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c1d2e3f4a5b6"
down_revision: Union[str, Sequence[str], None] = "b1c2d3e4f5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("seo_report_pages", sa.Column("sitemap_lastmod", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("seo_report_pages", "sitemap_lastmod")
