"""add seo report dabl

Revision ID: b3c4d5e6f7a8
Revises: a1b2c3d4e5f8
Create Date: 2026-11-27 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b3c4d5e6f7a8"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("seo_report_dabl"):
        op.create_table(
            "seo_report_dabl",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("seo_report_projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("date", sa.Date(), nullable=False),
            sa.Column("domain_authority", sa.Integer(), nullable=True),
            sa.Column("backlinks", sa.String(length=50), nullable=True),
            sa.Column("backlinks_dofollow", sa.String(length=50), nullable=True),
            sa.Column("referring_domains", sa.String(length=50), nullable=True),
            sa.Column("referring_domains_dofollow", sa.String(length=50), nullable=True),
            sa.Column("domain_authority_nowww", sa.Integer(), nullable=True),
            sa.Column("backlinks_nowww", sa.String(length=50), nullable=True),
            sa.Column("backlinks_dofollow_nowww", sa.String(length=50), nullable=True),
            sa.Column("referring_domains_nowww", sa.String(length=50), nullable=True),
            sa.Column("referring_domains_dofollow_nowww", sa.String(length=50), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_seo_report_dabl_project_date", "seo_report_dabl", ["project_id", "date"], unique=True)
        op.create_index("ix_seo_report_dabl_date", "seo_report_dabl", ["date"])
        op.create_index("ix_seo_report_dabl_project_id", "seo_report_dabl", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_seo_report_dabl_project_id", table_name="seo_report_dabl")
    op.drop_index("ix_seo_report_dabl_date", table_name="seo_report_dabl")
    op.drop_index("ix_seo_report_dabl_project_date", table_name="seo_report_dabl")
    op.drop_table("seo_report_dabl")
