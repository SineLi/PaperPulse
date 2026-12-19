"""管理员抓取开关、操作记录和手动抓取运行记录。"""

from alembic import op
import sqlalchemy as sa

revision = "a1b2c3d4e506"
down_revision = "f6a8c0d2e415"
branch_labels = None
depends_on = None


def upgrade():
    # NULL 表示按原来的订阅规则决定；TRUE/FALSE 表示管理员强制设置。
    op.add_column("journals", sa.Column("crawler_override", sa.Boolean(), nullable=True))
    op.create_table(
        "admin_audit_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("details", sa.Text(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    # 操作记录保留身份快照，即使以后删除用户也不丢失历史。
    op.create_table(
        "admin_fetch_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("actor_name", sa.Text(), nullable=False),
        sa.Column("journal_ids", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("started_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("finished_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint("state IN ('queued', 'running', 'finished', 'failed', 'interrupted')", name="ck_admin_fetch_state"),
    )
    op.create_index("ix_admin_fetch_created", "admin_fetch_runs", ["created_at", "id"])


def downgrade():
    op.drop_index("ix_admin_fetch_created", table_name="admin_fetch_runs")
    op.drop_table("admin_fetch_runs")
    op.drop_table("admin_audit_log")
    op.drop_column("journals", "crawler_override")
