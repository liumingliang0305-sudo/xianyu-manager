"""delivery materials

Revision ID: b3588491d94c
Revises: 7495ad31c6b2
Create Date: 2026-12-30 06:52:25.424454
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3588491d94c"
down_revision: str | Sequence[str] | None = "7495ad31c6b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "delivery_sends",
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("order_id", sa.Text(), nullable=False),
        sa.Column("material_id", sa.BigInteger(), nullable=False),
        sa.Column("code_slot", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.Double(), nullable=False),
        sa.Column("message_id", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint(
            "account_id", "order_id", "material_id", name=op.f("delivery_sends_pkey")
        ),
    )
    op.create_index(
        "delivery_code_once",
        "delivery_sends",
        ["material_id"],
        unique=True,
        postgresql_where=sa.text("code_slot IS NOT NULL"),
    )
    op.create_index(
        "delivery_order_slot",
        "delivery_sends",
        ["account_id", "order_id", "code_slot"],
        unique=True,
    )
    op.create_table(
        "delivery_materials",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("account_id", sa.Text(), nullable=False),
        sa.Column("item_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("preview", sa.Text(), nullable=False),
        sa.Column("secret", sa.Text(), nullable=True),
        sa.Column("fingerprint", sa.Text(), nullable=True),
        sa.Column("sha", sa.Text(), nullable=True),
        sa.Column("width", sa.Integer(), nullable=True),
        sa.Column("height", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("delivery_materials_user_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("delivery_materials_pkey")),
    )
    op.create_index(
        "delivery_code", "delivery_materials", ["account_id", "fingerprint"], unique=True
    )
    op.create_index(
        "delivery_item", "delivery_materials", ["user_id", "account_id", "item_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("delivery_item", table_name="delivery_materials")
    op.drop_index("delivery_code", table_name="delivery_materials")
    op.drop_table("delivery_materials")
    op.drop_index("delivery_order_slot", table_name="delivery_sends")
    op.drop_index(
        "delivery_code_once",
        table_name="delivery_sends",
        postgresql_where=sa.text("code_slot IS NOT NULL"),
    )
    op.drop_table("delivery_sends")
