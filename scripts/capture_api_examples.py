"""Save real GET /claims/{id} responses as docs/api-examples/*.json (no hand-written examples).

Needs a running api and extract-worker. Each case uploads one file to a new claim and polls
until the claim leaves `processing`; the first poll of the normal case is the processing example.

    uv run python scripts/capture_api_examples.py --normal a.pdf --reupload b.pdf --failed c.pdf

With EXTRACTOR=mock, the case is chosen by a marker in the file (app/worker/extract_mock.py).

--policy-check (needs review-worker too) saves only claim-policy-check-completed.json, the finished
policy check of one file, and leaves the other examples untouched:

    uv run python scripts/capture_api_examples.py --policy-check payment_table.pdf
"""

import argparse
import json
import mimetypes
import time
import urllib.request
import uuid
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "api-examples"
# 시연용 역할 헤더(app/api/demo_actor.py, #60). 가상 신청자로 올리고 조회한다. DEMO_ROLE_CHECK=false여도 그대로 동작한다.
DEMO_APPLICANT = {"X-Demo-Role": "applicant", "X-Demo-User": "capture-script"}


def _call(base: str, method: str, path: str, body: bytes | None = None, headers: dict | None = None) -> dict:
    req = urllib.request.Request(base + path, data=body, method=method, headers=DEMO_APPLICANT | (headers or {}))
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
    """Poll until the claim leaves `processing`. Raises on timeout, so a still-processing response
    is never saved as a finished example."""
    first = last = _call(base, "GET", f"/claims/{claim_id}")
    deadline = time.monotonic() + timeout
    while last["screen_status"] == "processing":
        if time.monotonic() >= deadline:
            raise SystemExit(f"claim {claim_id} still processing after {timeout:.0f}s; nothing saved for it")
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
    p.add_argument("--normal", type=Path)
    p.add_argument("--reupload", type=Path)
    p.add_argument("--failed", type=Path)
    p.add_argument("--policy-check", type=Path)
    p.add_argument("--timeout", type=float, default=600)
    a = p.parse_args()

    if a.policy_check:
        body = _settle(a.base, _upload(a.base, a.policy_check), a.timeout)[1]
        statuses = [body["policy_check"]["status"]] + [d["policy_check"]["status"] for d in body["documents"]]
        if set(statuses) != {"completed"}:
            raise SystemExit(f"policy_check not completed ({statuses}); nothing saved")
        _save("claim-policy-check-completed.json", body)
        return
    if not (a.normal and a.failed):
        p.error("--normal and --failed are required (or use --policy-check alone)")

    # Settle every case and check that each shows the screen its example is for before writing
    # anything, so a wrong case (e.g. the normal file came back system_failed) overwrites no file.
    first, done = _settle(a.base, _upload(a.base, a.normal), a.timeout)
    cases = [("claim-processing.json", first, "processing"), ("claim-hr-review.json", done, "hr_review")]
    if a.reupload:
        cases.append(("claim-reupload-candidate.json",
                      _settle(a.base, _upload(a.base, a.reupload), a.timeout)[1], "reupload_candidate"))
    cases.append(("claim-system-failed.json", _settle(a.base, _upload(a.base, a.failed), a.timeout)[1], "system_failed"))
    for name, body, expected in cases:
        if body["screen_status"] != expected:
            raise SystemExit(f"{name}: expected screen_status={expected}, got {body['screen_status']}; nothing saved")
    for name, body, _ in cases:
        _save(name, body)


if __name__ == "__main__":
    main()
