"""首次安装标记与任务运行记录。"""

from alembic import op
import sqlalchemy as sa

revision = "d4e5f6071829"
down_revision = "c3d4e5f60718"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("admin_installation",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("installation_id", sa.Text()),
        sa.Column("root_fingerprint", sa.Text()),
        sa.Column("initialized_at", sa.DateTime(timezone=True)))
    # 老部署已有管理员时直接锁定安装入口，不改变现有账号和业务数据。
    op.execute("""INSERT INTO admin_installation (id, initialized_at)
        SELECT 1, CASE WHEN EXISTS (SELECT 1 FROM users WHERE role = 3)
        THEN CURRENT_TIMESTAMP ELSE NULL END""")
    op.create_table("admin_job_runs",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("metrics_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("message", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True)))
    op.create_index("ix_admin_job_runs_started", "admin_job_runs", ["started_at"])
    op.create_index("ix_admin_job_runs_kind_started", "admin_job_runs", ["kind", "started_at"])


def downgrade():
    op.drop_table("admin_job_runs")
    op.drop_table("admin_installation")
