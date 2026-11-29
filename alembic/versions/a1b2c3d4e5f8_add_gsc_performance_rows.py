"""add gsc performance rows

Revision ID: a1b2c3d4e5f8
Revises: f9a0b1c2d3e4
Create Date: 2026-11-27 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a1b2c3d4e5f8"
down_revision: Union[str, Sequence[str], None] = "f9a0b1c2d3e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if not insp.has_table("gsc_performance_rows"):
        op.create_table(
            "gsc_performance_rows",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("property_url", sa.String(length=500), nullable=False),
            sa.Column("date", sa.Date(), nullable=False),
            sa.Column("query", sa.String(length=1000), nullable=False, server_default=""),
            sa.Column("page", sa.Text(), nullable=False, server_default=""),
            sa.Column("country", sa.String(length=10), nullable=False, server_default=""),
            sa.Column("device", sa.String(length=20), nullable=False, server_default=""),
            sa.Column("clicks", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("impressions", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("ctr", sa.Float(), nullable=False, server_default="0"),
            sa.Column("position", sa.Float(), nullable=False, server_default="0"),
            sa.Column("data_state", sa.String(length=20), nullable=False, server_default="final"),
            sa.Column("pulled_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("project_id", "property_url", "date", "query", "page", "country", "device", name="uq_gsc_perf_row"),
        )
        op.create_index("ix_gsc_perf_project_date", "gsc_performance_rows", ["project_id", "date"])
        op.create_index("ix_gsc_perf_property_date", "gsc_performance_rows", ["property_url", "date"])
        op.create_index(op.f("ix_gsc_performance_rows_project_id"), "gsc_performance_rows", ["project_id"])
        op.create_index(op.f("ix_gsc_performance_rows_date"), "gsc_performance_rows", ["date"])
    cols = {c["name"] for c in insp.get_columns("projects")} if insp.has_table("projects") else set()
    if "gsc_property" not in cols and insp.has_table("projects"):
        with op.batch_alter_table("projects") as batch:
            batch.add_column(sa.Column("gsc_property", sa.String(length=500), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if insp.has_table("gsc_performance_rows"):
        op.drop_index(op.f("ix_gsc_performance_rows_date"), table_name="gsc_performance_rows")
        op.drop_index(op.f("ix_gsc_performance_rows_project_id"), table_name="gsc_performance_rows")
        op.drop_index("ix_gsc_perf_property_date", table_name="gsc_performance_rows")
        op.drop_index("ix_gsc_perf_project_date", table_name="gsc_performance_rows")
        op.drop_table("gsc_performance_rows")
    if insp.has_table("projects"):
        cols = {c["name"] for c in insp.get_columns("projects")}
        if "gsc_property" in cols:
            with op.batch_alter_table("projects") as batch:
                batch.drop_column("gsc_property")

