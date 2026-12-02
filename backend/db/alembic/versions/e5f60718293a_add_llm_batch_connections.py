"""批次绑定提交连接，允许新旧 API 并行收尾。"""
from alembic import op
import sqlalchemy as sa

revision = "e5f60718293a"
down_revision = "d4e5f6071829"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("llm_batch_connections",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("remote_batch_id", sa.Text(), nullable=False),
        sa.Column("encrypted_connection", sa.Text(), nullable=False))


def downgrade():
    op.drop_table("llm_batch_connections")
