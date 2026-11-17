"""The hash that ties a saved extraction result to the review job queued for it.

extract-worker puts this hash in the review job (jobs.input_sha256). review-worker recomputes it
from the saved row, so it reviews exactly the JSON that was queued and notices if the row changed.
"""

import hashlib
import json
from typing import Any


def _without_negative_zero(obj: Any) -> Any:
    """-0.0 -> 0.0. JSONB stores numbers as numeric, which has no negative zero, so a -0.0 in
    document-ai's output (e.g. a bbox) reads back as 0.0. Without this, the hash queued with the review
    job (computed before saving) would never match the row review-worker reads back."""
    if isinstance(obj, float) and obj == 0.0:
        return 0.0
    if isinstance(obj, dict):
        return {k: _without_negative_zero(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_without_negative_zero(v) for v in obj]
    return obj


def canonical_sha256(obj: Any) -> str:
    canonical = json.dumps(_without_negative_zero(obj), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def bundle_sha256(extraction: dict[str, Any], review: dict[str, Any]) -> str:
    return canonical_sha256({"extraction": extraction, "review": review})
