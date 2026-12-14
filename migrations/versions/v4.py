"""Independent price ceilings and immutable notification prices in nano units."""

import sqlalchemy as sa
from alembic import op

revision = "004"
down_revision = "003"


def upgrade():
    for name in ("max_ton", "max_stars"):
        op.add_column("user_settings", sa.Column(name, sa.BigInteger()))
    op.add_column("notifications", sa.Column("observed_price", sa.BigInteger()))


def downgrade():
    op.drop_column("notifications", "observed_price")
    for name in ("max_stars", "max_ton"):
        op.drop_column("user_settings", name)
