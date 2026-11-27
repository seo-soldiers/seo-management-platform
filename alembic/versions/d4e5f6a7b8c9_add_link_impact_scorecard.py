"""add link impact scorecard tables

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-11-21 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, Sequence[str], None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "link_impact_scores",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("placement_id", sa.Integer(), nullable=False),
        sa.Column("anchor_type", sa.String(length=30), nullable=False),
        sa.Column("indexed_status", sa.String(length=20), nullable=False),
        sa.Column("indexed_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("indexed_method", sa.String(length=40), nullable=True),
        sa.Column("indexed_note", sa.Text(), nullable=True),
        sa.Column("gsc_links_status", sa.String(length=20), nullable=False),
        sa.Column("gsc_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("baseline_impressions", sa.Integer(), nullable=True),
        sa.Column("baseline_position", sa.Float(), nullable=True),
        sa.Column("baseline_sessions", sa.Integer(), nullable=True),
        sa.Column("baseline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("check1_impressions", sa.Integer(), nullable=True),
        sa.Column("check1_position", sa.Float(), nullable=True),
        sa.Column("check1_sessions", sa.Integer(), nullable=True),
        sa.Column("check1_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("check2_impressions", sa.Integer(), nullable=True),
        sa.Column("check2_position", sa.Float(), nullable=True),
        sa.Column("check2_sessions", sa.Integer(), nullable=True),
        sa.Column("check2_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cost", sa.Float(), nullable=True),
        sa.Column("payout_blocked", sa.Boolean(), nullable=False),
        sa.Column("blocked_reason", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["placement_id"], ["backlink_placements.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_link_impact_scores_placement_id",
        "link_impact_scores",
        ["placement_id"],
        unique=True,
    )
    op.create_index(
        "ix_link_impact_scores_anchor_type", "link_impact_scores", ["anchor_type"]
    )
    op.create_index(
        "ix_link_impact_scores_indexed_status",
        "link_impact_scores",
        ["indexed_status"],
    )
    op.create_index(
        "ix_link_impact_scores_gsc_links_status",
        "link_impact_scores",
        ["gsc_links_status"],
    )
    op.create_index(
        "ix_link_impact_scores_payout_blocked", "link_impact_scores", ["payout_blocked"]
    )
    op.create_index(
        "ix_link_impact_scores_created_at", "link_impact_scores", ["created_at"]
    )

    op.create_table(
        "link_impact_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("label", sa.String(length=300), nullable=True),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("checked_count", sa.Integer(), nullable=False),
        sa.Column("indexed_count", sa.Integer(), nullable=False),
        sa.Column("not_indexed_count", sa.Integer(), nullable=False),
        sa.Column("inconclusive_count", sa.Integer(), nullable=False),
        sa.Column("flagged_count", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.String(length=120), nullable=True),
        sa.Column("triggered_by", sa.String(length=80), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_link_impact_runs_project_id", "link_impact_runs", ["project_id"])
    op.create_index("ix_link_impact_runs_status", "link_impact_runs", ["status"])
    op.create_index("ix_link_impact_runs_job_id", "link_impact_runs", ["job_id"])
    op.create_index(
        "ix_impact_runs_project_created",
        "link_impact_runs",
        ["project_id", "created_at"],
    )
    op.create_index(
        "ix_link_impact_runs_created_at", "link_impact_runs", ["created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_link_impact_runs_created_at", table_name="link_impact_runs")
    op.drop_index("ix_impact_runs_project_created", table_name="link_impact_runs")
    op.drop_index("ix_link_impact_runs_job_id", table_name="link_impact_runs")
    op.drop_index("ix_link_impact_runs_status", table_name="link_impact_runs")
    op.drop_index("ix_link_impact_runs_project_id", table_name="link_impact_runs")
    op.drop_table("link_impact_runs")

    op.drop_index("ix_link_impact_scores_created_at", table_name="link_impact_scores")
    op.drop_index("ix_link_impact_scores_payout_blocked", table_name="link_impact_scores")
    op.drop_index("ix_link_impact_scores_gsc_links_status", table_name="link_impact_scores")
    op.drop_index("ix_link_impact_scores_indexed_status", table_name="link_impact_scores")
    op.drop_index("ix_link_impact_scores_anchor_type", table_name="link_impact_scores")
    op.drop_index("ix_link_impact_scores_placement_id", table_name="link_impact_scores")
    op.drop_table("link_impact_scores")
