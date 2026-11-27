"""cycle B: submission edit authorisation and role permissions

Revision ID: f1a2b3c4d5e6
Revises: c8d1e6f2a4b7
Create Date: 2026-11-03 22:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "c8d1e6f2a4b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add edit authorisation columns and the role permission table."""
    with op.batch_alter_table("submissions", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("edit_authorised_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("edit_authorised_by_id", sa.Integer(), nullable=True)
        )
        batch_op.add_column(sa.Column("edit_authorised_reason", sa.Text(), nullable=True))
        batch_op.create_foreign_key(
            "fk_submissions_edit_authorised_by_id_users",
            "users",
            ["edit_authorised_by_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            batch_op.f("ix_submissions_edit_authorised_by_id"),
            ["edit_authorised_by_id"],
            unique=False,
        )

    op.create_table(
        "role_permissions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("permission", sa.String(length=80), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("role", "permission", name="uq_role_permission"),
    )
    with op.batch_alter_table("role_permissions", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_role_permissions_created_at"), ["created_at"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_role_permissions_permission"), ["permission"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_role_permissions_role"), ["role"], unique=False
        )


def downgrade() -> None:
    """Remove the role permission table and edit authorisation columns."""
    with op.batch_alter_table("role_permissions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_role_permissions_role"))
        batch_op.drop_index(batch_op.f("ix_role_permissions_permission"))
        batch_op.drop_index(batch_op.f("ix_role_permissions_created_at"))
    op.drop_table("role_permissions")

    with op.batch_alter_table("submissions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_submissions_edit_authorised_by_id"))
        batch_op.drop_constraint(
            "fk_submissions_edit_authorised_by_id_users", type_="foreignkey"
        )
        batch_op.drop_column("edit_authorised_reason")
        batch_op.drop_column("edit_authorised_by_id")
        batch_op.drop_column("edit_authorised_at")
