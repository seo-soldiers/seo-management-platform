"""add team member leave range reason duration

Revision ID: e7f8a9b0c1d2
Revises: d6e7f8a9b0c1
Create Date: 2026-11-30 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e7f8a9b0c1d2"
down_revision: Union[str, Sequence[str], None] = "d6e7f8a9b0c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("seo_report_team_member_leaves") as batch:
        batch.add_column(sa.Column("start_date", sa.Date(), nullable=True))
        batch.add_column(sa.Column("end_date", sa.Date(), nullable=True))
        batch.add_column(sa.Column("reason", sa.Text(), nullable=True))
        batch.add_column(sa.Column("duration_days", sa.Float(), nullable=False, server_default="1.0"))
        batch.alter_column("date", existing_type=sa.Date(), nullable=True)
        batch.create_index("ix_seo_team_member_leaves_member_range", ["team_member_id", "start_date", "end_date"], unique=False)
    op.execute("UPDATE seo_report_team_member_leaves SET start_date = date WHERE start_date IS NULL AND date IS NOT NULL")
    op.execute("UPDATE seo_report_team_member_leaves SET end_date = date WHERE end_date IS NULL AND date IS NOT NULL")
    op.execute("UPDATE seo_report_team_member_leaves SET duration_days = 1.0 WHERE duration_days IS NULL")


def downgrade() -> None:
    with op.batch_alter_table("seo_report_team_member_leaves") as batch:
        batch.drop_index("ix_seo_team_member_leaves_member_range")
        batch.drop_column("duration_days")
        batch.drop_column("reason")
        batch.drop_column("end_date")
        batch.drop_column("start_date")
        batch.alter_column("date", existing_type=sa.Date(), nullable=False)
