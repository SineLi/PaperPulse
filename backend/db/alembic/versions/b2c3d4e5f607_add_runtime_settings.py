"""管理面板运行配置；秘密值由应用加密后写入 JSON。"""

from alembic import op
import sqlalchemy as sa

revision = "b2c3d4e5f607"
down_revision = "a1b2c3d4e506"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "admin_runtime_settings",
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("settings_json", sa.Text(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.execute("INSERT INTO admin_runtime_settings (name, settings_json, revision) VALUES ('llm', '{}', 0)")


def downgrade():
    op.drop_table("admin_runtime_settings")
