"""add ranking status date

Revision ID: f9a0b1c2d3e4
Revises: d5e6f7a8b9c0
Create Date: 2026-11-27 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f9a0b1c2d3e4"
down_revision: Union[str, Sequence[str], None] = "d5e6f7a8b9c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("seo_report_ranking_updates", sa.Column("status_date", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("seo_report_ranking_updates", "status_date")
