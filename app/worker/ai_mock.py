"""Stand-in for the document-ai service. Not a contract: see docs/spike-fastapi.md."""

import random
import time
from collections.abc import Callable
from typing import Any


class MockAiClient:
    def __init__(self, sleep: Callable[[float], None] = time.sleep) -> None:
        self._sleep = sleep

    def extract(self, *, document_id: int, content: bytes) -> dict[str, Any]:
        self._sleep(random.uniform(1.0, 2.0))
        return {
            "schema_version": "0.1-mock",
            "document_type": "TUITION_PAYMENT_CERT",
            "document_id": document_id,
            "fields": [
                _field("tuition_amount", 3_500_000, "KRW", "READ", document_id),
                _field("scholarship_amount", 0, "KRW", "READ", document_id),
                _field("payment_date", None, None, "BLANK", None),
                _field("semester", None, None, "UNREADABLE", document_id),
                _field("enrollment_fee", None, "KRW", "MISSING", None),
            ],
            "error": None,
        }


def _field(name: str, value: Any, unit: str | None, read_status: str, document_id: int | None) -> dict[str, Any]:
    location = {"document_id": document_id, "page": 1, "bbox": [0, 0, 0, 0]} if document_id else None
    return {"name": name, "value": value, "unit": unit, "read_status": read_status, "location": location}
