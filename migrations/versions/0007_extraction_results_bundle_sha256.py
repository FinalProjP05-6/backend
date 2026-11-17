"""extraction_results.bundle_sha256: hash of the saved {extraction, review}

The review job queued for a result carries the same hash (jobs.input_sha256, review_results.input_sha256),
so GET /claims/{id} can tell which review belongs to the latest extraction without comparing job ids.
Existing rows are filled in from their saved JSON.

Revision ID: 0007
Revises: 0006
"""

import hashlib
import json
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


# Frozen copy of app/worker/bundle.py (as of this revision), so this migration keeps producing the
# same values even if the app's hash function changes later. tests/test_bundle_hash.py checks that
# it still matches the app's bundle_sha256.
def _without_negative_zero(obj: Any) -> Any:
    if isinstance(obj, float) and obj == 0.0:
        return 0.0
    if isinstance(obj, dict):
        return {k: _without_negative_zero(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_without_negative_zero(v) for v in obj]
    return obj


def bundle_sha256(extraction: dict[str, Any], review: dict[str, Any]) -> str:
    canonical = json.dumps(_without_negative_zero({"extraction": extraction, "review": review}),
                           sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def upgrade() -> None:
    op.add_column("extraction_results", sa.Column("bundle_sha256", sa.String(64)))
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, extraction, review FROM extraction_results")).all()
    for row_id, extraction, review in rows:
        conn.execute(sa.text("UPDATE extraction_results SET bundle_sha256 = :h WHERE id = :id"),
                     {"h": bundle_sha256(extraction, review), "id": row_id})
    op.alter_column("extraction_results", "bundle_sha256", nullable=False)
    op.create_index("ix_extraction_results_bundle", "extraction_results", ["document_id", "bundle_sha256"])


def downgrade() -> None:
    op.drop_index("ix_extraction_results_bundle", table_name="extraction_results")
    op.drop_column("extraction_results", "bundle_sha256")
