"""记录待提交截图的归属，为现有图片引用建立倒排索引。"""

import sqlalchemy as sa
from alembic import op

revision = "c42f784e19ad"
down_revision = "786e31ace6b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "feedback_uploads",
        sa.Column("sha", sa.Text(), primary_key=True),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("pending", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.Double(), nullable=False),
    )
    op.create_index("feedback_uploads_created", "feedback_uploads", ["created_at"])
    op.execute(
        "CREATE INDEX drafts_image_shas ON drafts USING gin"
        " ((jsonb_path_query_array(images::jsonb, '$[*].sha')))"
    )
    op.execute(
        "CREATE INDEX pdd_goods_image_shas ON pdd_goods USING gin"
        " ((jsonb_path_query_array(data::jsonb, '$.**.sha')))"
    )
    op.execute(
        "CREATE INDEX third_party_sources_image_shas ON third_party_sources USING gin"
        " ((jsonb_path_query_array(images::jsonb, '$[*].sha')))"
    )
    op.execute("CREATE INDEX feedback_image_shas ON feedback USING gin (((images::jsonb)))")


def downgrade() -> None:
    op.drop_index("drafts_image_shas", table_name="drafts")
    op.drop_index("pdd_goods_image_shas", table_name="pdd_goods")
    op.drop_index("third_party_sources_image_shas", table_name="third_party_sources")
    op.drop_index("feedback_image_shas", table_name="feedback")
    op.drop_table("feedback_uploads")
