"""后台用户的验证器与一次性恢复码。原有用户保持未绑定。"""

import sqlalchemy as sa
from alembic import op

revision = "f53b98d2a104"
down_revision = "c42f784e19ad"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("totp_secret", sa.Text()))
    op.add_column("users", sa.Column("totp_last_step", sa.BigInteger()))
    op.add_column("users", sa.Column("totp_recovery_hash", sa.Text()))


def downgrade() -> None:
    op.drop_column("users", "totp_recovery_hash")
    op.drop_column("users", "totp_last_step")
    op.drop_column("users", "totp_secret")
