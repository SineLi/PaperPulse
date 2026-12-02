"""持久保存管理员的调度暂停状态。"""
from alembic import op
import sqlalchemy as sa

revision = "f60718293a4b"
down_revision = "e5f60718293a"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("admin_scheduler_control",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("paused", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"))
    op.execute("INSERT INTO admin_scheduler_control (id, paused, revision) VALUES (1, FALSE, 0)")


def downgrade():
    op.drop_table("admin_scheduler_control")
