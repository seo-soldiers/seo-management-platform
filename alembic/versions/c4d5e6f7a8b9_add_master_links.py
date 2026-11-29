"""add master links

Revision ID: c4d5e6f7a8b9
Revises: b3c4d5e6f7a8
Create Date: 2026-11-27 00:00:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "c4d5e6f7a8b9"
down_revision: Union[str, Sequence[str], None] = "b3c4d5e6f7a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("master_links"):
        op.create_table(
            "master_links",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("title", sa.String(length=500), nullable=False, server_default=""),
            sa.Column("url", sa.Text(), nullable=False),
            sa.Column("category", sa.String(length=120), nullable=False, server_default="General"),
            sa.Column("login_details", sa.Text(), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("is_important", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("is_pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("added_date", sa.Date(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_master_links_category", "master_links", ["category"])
        op.create_index("ix_master_links_is_important", "master_links", ["is_important"])
        op.create_index("ix_master_links_is_pinned", "master_links", ["is_pinned"])
        op.create_index("ix_master_links_is_archived", "master_links", ["is_archived"])
        op.create_index("ix_master_links_added_date", "master_links", ["added_date"])


def downgrade() -> None:
    op.drop_index("ix_master_links_added_date", table_name="master_links")
    op.drop_index("ix_master_links_is_archived", table_name="master_links")
    op.drop_index("ix_master_links_is_pinned", table_name="master_links")
    op.drop_index("ix_master_links_is_important", table_name="master_links")
    op.drop_index("ix_master_links_category", table_name="master_links")
    op.drop_table("master_links")
