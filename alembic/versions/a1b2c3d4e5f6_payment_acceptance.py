"""payment acceptance workflow: admin marks paid, publisher accepts

Revision ID: a1b2c3d4e5f6
Revises: f1a2b3c4d5e6
Create Date: 2026-11-06 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "f1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("payouts", schema=None) as batch_op:
        batch_op.add_column(sa.Column("marked_paid_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("marked_paid_by_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("accepted_by_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("dispute_message", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("disputed_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_foreign_key(
            "fk_payouts_marked_paid_by_id_users", "users", ["marked_paid_by_id"], ["id"], ondelete="SET NULL"
        )
        batch_op.create_foreign_key(
            "fk_payouts_accepted_by_id_users", "users", ["accepted_by_id"], ["id"], ondelete="SET NULL"
        )
        batch_op.create_index("ix_payouts_accepted_at", ["accepted_at"])
        batch_op.create_index("ix_payouts_marked_paid_at", ["marked_paid_at"])
    # Migrate legacy "paid" payouts to the new terminal "accepted" state.
    op.execute("UPDATE payouts SET status='accepted', accepted_at=COALESCE(accepted_at, paid_at) WHERE status='paid'")


def downgrade() -> None:
    with op.batch_alter_table("payouts", schema=None) as batch_op:
        batch_op.drop_index("ix_payouts_marked_paid_at")
        batch_op.drop_index("ix_payouts_accepted_at")
        batch_op.drop_constraint("fk_payouts_accepted_by_id_users", type_="foreignkey")
        batch_op.drop_constraint("fk_payouts_marked_paid_by_id_users", type_="foreignkey")
        batch_op.drop_column("disputed_at")
        batch_op.drop_column("dispute_message")
        batch_op.drop_column("accepted_by_id")
        batch_op.drop_column("accepted_at")
        batch_op.drop_column("marked_paid_by_id")
        batch_op.drop_column("marked_paid_at")
    op.execute("UPDATE payouts SET status='paid' WHERE status IN ('accepted','awaiting_acceptance','disputed')")