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
    # 旧程序无法领取这些批次。先完成领取或受控恢复，不允许直接删除有效连接记录。
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM articles a
                WHERE a.llm_summary IS NULL
                  AND (a.llm_status LIKE 'local-%' OR EXISTS (
                    SELECT 1 FROM llm_batch_connections b WHERE b.id = a.llm_status
                  ))
            ) THEN
                RAISE EXCEPTION 'Resolve in-flight LLM batches before downgrading';
            END IF;
        END $$;
    """)
    op.drop_table("llm_batch_connections")
