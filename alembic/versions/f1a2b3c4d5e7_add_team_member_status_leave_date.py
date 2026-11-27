"""add team member status and leave date

Revision ID: f1a2b3c4d5e7
Revises: e1f2a3b4c5d6
Create Date: 2026-11-26 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f1a2b3c4d5e7"
down_revision: Union[str, Sequence[str], None] = "e1f2a3b4c5d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("seo_report_team_members", sa.Column("status", sa.String(length=20), nullable=False, server_default="active"))
    op.add_column("seo_report_team_members", sa.Column("leave_date", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("seo_report_team_members", "leave_date")
    op.drop_column("seo_report_team_members", "status")
