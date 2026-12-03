"""为邮件及抓取运行配置增加独立的版本记录。"""

from alembic import op
import sqlalchemy as sa

revision = "c3d4e5f60718"
down_revision = "b2c3d4e5f607"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("mail", "crawler"):
        op.execute(sa.text("INSERT INTO admin_runtime_settings (name, settings_json, revision) VALUES (:name, '{}', 0)").bindparams(name=name))


def downgrade():
    op.execute("DELETE FROM admin_runtime_settings WHERE name IN ('mail', 'crawler')")
