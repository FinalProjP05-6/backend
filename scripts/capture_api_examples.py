"""Save real GET /claims/{id} responses as docs/api-examples/*.json (no hand-written examples).

Needs a running api and extract-worker. Each case uploads one file to a new claim and polls
until the claim leaves `processing`; the first poll of the normal case is the processing example.

    uv run python scripts/capture_api_examples.py --normal a.pdf --reupload b.pdf --failed c.pdf

With EXTRACTOR=mock, the case is chosen by a marker in the file (app/worker/extract_mock.py).
"""

import argparse
import json
import mimetypes
import time
import urllib.request
import uuid
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "api-examples"


def _call(base: str, method: str, path: str, body: bytes | None = None, headers: dict | None = None) -> dict:
    req = urllib.request.Request(base + path, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _upload(base: str, file: Path) -> int:
    claim_id = _call(base, "POST", "/claims")["id"]
    boundary = uuid.uuid4().hex
    ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file.name}"\r\n'
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode() + file.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    _call(base, "POST", f"/claims/{claim_id}/documents", body,
          {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    return claim_id


def _settle(base: str, claim_id: int, timeout: float) -> tuple[dict, dict]:
    first = last = _call(base, "GET", f"/claims/{claim_id}")
    deadline = time.monotonic() + timeout
    while last["screen_status"] == "processing" and time.monotonic() < deadline:
        time.sleep(0.5)
        last = _call(base, "GET", f"/claims/{claim_id}")
    return first, last


def _save(name: str, body: dict) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{name}: screen_status={body['screen_status']}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base", default="http://localhost:8000")
    p.add_argument("--normal", type=Path, required=True)
    p.add_argument("--reupload", type=Path)
    p.add_argument("--failed", type=Path, required=True)
    p.add_argument("--timeout", type=float, default=600)
    a = p.parse_args()

    first, done = _settle(a.base, _upload(a.base, a.normal), a.timeout)
    assert first["screen_status"] == "processing", "worker finished before the first poll"
    _save("claim-processing.json", first)
    _save("claim-hr-review.json", done)
    if a.reupload:
        _save("claim-reupload-candidate.json", _settle(a.base, _upload(a.base, a.reupload), a.timeout)[1])
    _save("claim-system-failed.json", _settle(a.base, _upload(a.base, a.failed), a.timeout)[1])


if __name__ == "__main__":
    main()
