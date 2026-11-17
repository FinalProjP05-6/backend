"""Synthetic tuition payment table PDF (가상 실납입액 표) for the review-worker E2E. Not an issued
document and no real person: school/student names are placeholders. Layout follows document-ai
examples/generate_sample.py, with the payment-table headers (등록금 총액 / 학비감면 / 직접지급액 /
실제 납입액) that document-ai reads as `tuition_payment_table` with one detail row.

Amounts match app/worker/review_fixtures/tuition_integration_demo.json: paid 4,000,000 (수업료),
학비감면 1,000,000. The integration policy uses requested_mode exact, so the fixture's requested
amount equals the paid tuition.

Needs PyMuPDF, which only the extract-worker image has:

    docker run --rm --platform linux/amd64 -v "$PWD/scripts:/scripts:ro" -v "$PWD/data:/out" \\
        backend-extract-worker python /scripts/make_synthetic_payment_table.py /out/synthetic_payment_table.pdf
"""

import sys
from pathlib import Path

import pymupdf

target = Path(sys.argv[1])
if target.exists():
    raise SystemExit(f"{target} already exists")
with pymupdf.open() as doc:
    page = doc.new_page()
    page.insert_text((25, 30), "SYNTHETIC TEST ONLY - NOT AN ISSUED DOCUMENT", fontsize=10)

    def write(x: float, y: float, text: str) -> None:
        page.insert_text((x, y), text, fontname="korea", fontsize=8)

    write(25, 60, "학교명: 가상대학교")
    write(25, 80, "학생명: 테스트학생")
    write(25, 100, "발급일: 2026/08/25")
    for x, label in [(240, "등록금 총액"), (320, "학비감면"), (400, "직접지급액"), (480, "실제 납입액")]:
        write(x, 180, label)
    write(25, 210, "2026/08")
    write(90, 210, "수업료(2026학년도 2학기)")
    write(25, 250, "계")
    for y in (210, 250):
        for x, amount in [(240, "5,000,000"), (320, "1,000,000"), (400, "0"), (480, "4,000,000")]:
            write(x, y, amount)
    doc.save(target)
print(target)
