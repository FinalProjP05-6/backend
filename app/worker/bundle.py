"""The hash that ties a saved extraction result to the review job queued for it.

extract-worker puts this hash in the review job (jobs.input_sha256). review-worker recomputes it
from the saved row, so it reviews exactly the JSON that was queued and notices if the row changed.
"""

import hashlib
import json
from typing import Any


def canonical_sha256(obj: Any) -> str:
    canonical = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def bundle_sha256(extraction: dict[str, Any], review: dict[str, Any]) -> str:
    return canonical_sha256({"extraction": extraction, "review": review})
