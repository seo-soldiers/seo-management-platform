"""add team member leaves

Revision ID: a2b3c4d5e6f7
Revises: f1a2b3c4d5e7
Create Date: 2026-11-26 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "a2b3c4d5e6f7"
down_revision: Union[str, Sequence[str], None] = "f1a2b3c4d5e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "seo_report_team_member_leaves",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("team_member_id", sa.Integer(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("leave_type", sa.String(length=40), nullable=False, server_default="leave"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["team_member_id"], ["seo_report_team_members.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_seo_report_team_member_leaves_team_member_id", "seo_report_team_member_leaves", ["team_member_id"], unique=False)
    op.create_index("ix_seo_team_member_leaves_member_date", "seo_report_team_member_leaves", ["team_member_id", "date"], unique=False)
    op.create_index("ix_seo_report_team_member_leaves_created_at", "seo_report_team_member_leaves", ["created_at"], unique=False)
    op.create_index("ix_seo_report_team_member_leaves_updated_at", "seo_report_team_member_leaves", ["updated_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_seo_report_team_member_leaves_updated_at", table_name="seo_report_team_member_leaves")
    op.drop_index("ix_seo_report_team_member_leaves_created_at", table_name="seo_report_team_member_leaves")
    op.drop_index("ix_seo_team_member_leaves_member_date", table_name="seo_report_team_member_leaves")
    op.drop_index("ix_seo_report_team_member_leaves_team_member_id", table_name="seo_report_team_member_leaves")
    op.drop_table("seo_report_team_member_leaves")
