"""Prevent duplicate alerts for one saved-search document match."""

from alembic import op


revision = "0002_alert_idempotency"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "DELETE FROM alerts a USING alerts b "
        "WHERE a.saved_search_id = b.saved_search_id "
        "AND a.document_id = b.document_id AND a.id > b.id"
    )
    op.execute(
        "DO $$ BEGIN "
        "IF NOT EXISTS (SELECT 1 FROM pg_constraint "
        "WHERE conname = 'uq_alert_search_document') THEN "
        "ALTER TABLE alerts ADD CONSTRAINT uq_alert_search_document "
        "UNIQUE (saved_search_id, document_id); "
        "END IF; END $$"
    )


def downgrade():
    op.execute(
        "ALTER TABLE alerts DROP CONSTRAINT IF EXISTS uq_alert_search_document"
    )
