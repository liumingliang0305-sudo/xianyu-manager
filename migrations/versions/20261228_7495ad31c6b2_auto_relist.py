"""按账号设置售出后自动上架，等待时间随商品保存。"""

import sqlalchemy as sa
from alembic import op

revision = "7495ad31c6b2"
down_revision = "f53b98d2a104"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sync_jobs", sa.Column("relist_mode", sa.Text(), nullable=False, server_default="off")
    )
    op.add_column("items", sa.Column("relist_at", sa.Double()))


def downgrade() -> None:
    op.drop_column("items", "relist_at")
    op.drop_column("sync_jobs", "relist_mode")
