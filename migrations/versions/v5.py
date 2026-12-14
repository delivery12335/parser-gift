"""Per-chat price alert mode and priority delivery."""

import sqlalchemy as sa
from alembic import op

revision = "005"
down_revision = "004"


def upgrade():
    op.add_column(
        "user_settings", sa.Column("price_mode", sa.Text(), nullable=False, server_default="all")
    )
    op.add_column(
        "notifications", sa.Column("priority", sa.Integer(), nullable=False, server_default="0")
    )


def downgrade():
    op.drop_column("notifications", "priority")
    op.drop_column("user_settings", "price_mode")
