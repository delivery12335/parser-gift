"""Collection-wide upgrade events do not identify individual gifts."""

import sqlalchemy as sa
from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    op.add_column("events", sa.Column("collection_id", sa.Integer(), nullable=True))
    op.execute(
        "CREATE UNIQUE INDEX upgrade_counter ON events(source,collection_id,version) WHERE kind='UPGRADE'"
    )


def downgrade():
    op.drop_index("upgrade_counter", table_name="events")
    op.drop_column("events", "collection_id")
