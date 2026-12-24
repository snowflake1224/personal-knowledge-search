"""Refresh-token table and the keyset-pagination index on documents.

0001 builds the schema from the current models, so on a fresh database both already exist; every
step here is therefore idempotent.
"""
from alembic import op

from app.db import RefreshToken

revision = "0002_sessions_and_pagination"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    RefreshToken.__table__.create(bind=op.get_bind(), checkfirst=True)
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_documents_owner_created ON documents (owner_id, created_at, id)"
    )


def downgrade():
    op.execute("DROP INDEX IF EXISTS ix_documents_owner_created")
    RefreshToken.__table__.drop(bind=op.get_bind(), checkfirst=True)
