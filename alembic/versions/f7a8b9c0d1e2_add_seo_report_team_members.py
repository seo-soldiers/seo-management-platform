"""add seo report team members

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
Create Date: 2026-11-25 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f7a8b9c0d1e2"
down_revision: Union[str, Sequence[str], None] = "e6f7a8b9c0d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "seo_report_team_members",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_seo_report_team_members_name", "seo_report_team_members", ["name"], unique=False)
    op.create_index("ix_seo_report_team_members_created_at", "seo_report_team_members", ["created_at"], unique=False)
    op.create_index("ix_seo_report_team_members_updated_at", "seo_report_team_members", ["updated_at"], unique=False)

    with op.batch_alter_table("seo_report_projects") as batch_op:
        batch_op.add_column(sa.Column("team_member_id", sa.Integer(), nullable=True))
        batch_op.create_index("ix_seo_report_projects_team_member_id", ["team_member_id"], unique=False)
        batch_op.create_foreign_key(
            "fk_seo_report_projects_team_member_id",
            "seo_report_team_members",
            ["team_member_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("seo_report_projects") as batch_op:
        batch_op.drop_constraint("fk_seo_report_projects_team_member_id", type_="foreignkey")
        batch_op.drop_index("ix_seo_report_projects_team_member_id")
        batch_op.drop_column("team_member_id")

    op.drop_index("ix_seo_report_team_members_updated_at", table_name="seo_report_team_members")
    op.drop_index("ix_seo_report_team_members_created_at", table_name="seo_report_team_members")
    op.drop_index("ix_seo_report_team_members_name", table_name="seo_report_team_members")
    op.drop_table("seo_report_team_members")
