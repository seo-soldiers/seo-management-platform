"""add import batch kind

Revision ID: b7c9e2f4a1d3
Revises: e4d082d57b91
Create Date: 2026-10-30 23:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7c9e2f4a1d3'
down_revision: Union[str, Sequence[str], None] = 'e4d082d57b91'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('import_batches', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                'kind',
                sa.String(length=20),
                nullable=False,
                server_default='backlinks',
            )
        )
        batch_op.create_index(
            batch_op.f('ix_import_batches_kind'), ['kind'], unique=False
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('import_batches', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_import_batches_kind'))
        batch_op.drop_column('kind')
