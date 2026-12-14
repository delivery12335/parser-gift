"""Keep shuffled scan progress and successful delivery times across restarts."""

import sqlalchemy as sa
from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.add_column("scan_state", sa.Column("sweep", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("notifications", sa.Column("sent_at", sa.Integer()))
    op.create_index("delivered_by_user", "notifications", ["uid", "sent_at"])


def downgrade():
    op.drop_index("delivered_by_user", table_name="notifications")
    op.drop_column("notifications", "sent_at")
    op.drop_column("scan_state", "sweep")
