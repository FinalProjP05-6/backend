"""Time document-ai in one fresh process: N documents in a row, no DB or queue.

Run as a module from the repo root (`python -m`, so `app` is importable; `python scripts/...`
would put only scripts/ on sys.path). It needs the `extract` group, i.e. the extract-worker image,
which does not contain scripts/, so mount it (DATABASE_URL only satisfies settings; no DB is used):

    docker run --rm --platform linux/amd64 -e DATABASE_URL=postgresql+psycopg://u@h/d \
      -v "$PWD/scripts:/srv/scripts:ro" -v "<dir with samples>:/w:ro" \
      --entrypoint python backend-extract-worker -m scripts.measure_document_ai --mode auto /w/sample.pdf

One process per mode:
    python -m scripts.measure_document_ai --mode auto   FILE [--repeat 3]
    python -m scripts.measure_document_ai --mode paddle FILE
    python -m scripts.measure_document_ai --mode accurate FILE
    python -m scripts.measure_document_ai --reader-init      # PaddleReader() alone, N times

Like the extract-worker, the OCR models are loaded once (warm_up_seconds) and reused by every
call (see DocumentAiExtractor._reader_options), so call times are per-document work only.
Prints one JSON object. Only timings and statuses, no field values.
"""

import argparse
import json
import platform
import resource
import time
from pathlib import Path

started = time.perf_counter()

from app.config import settings  # noqa: E402
from app.worker.extract_document_ai import DocumentAiExtractor  # noqa: E402

import_seconds = time.perf_counter() - started


def _rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)  # Linux: KiB


def measure_extract(path: Path, mode: str, repeat: int) -> dict:
    extractor = DocumentAiExtractor(model_dir=settings.document_ai_model_dir, mode=mode)
    # Same as the extract-worker: load the OCR models once, then reuse them for every call.
    warm_up_seconds = round(extractor.warm_up(), 3)
    calls = []
    for i in range(1, repeat + 1):
        t = time.perf_counter()
        result = extractor.extract(path, document_id="MEASURE", extraction_run_id=f"MEASURE-{i}")
        calls.append({
            "call": i,
            "wall_seconds": round(time.perf_counter() - t, 3),
            "timing": result["timing"],
            "page_methods": [p.get("method") for p in result["extraction"]["pages"]],
            "followup_action": result["review"]["followup"]["action"],
            "max_rss_mb": _rss_mb(),
        })
    return {"mode": mode, "file_suffix": path.suffix, "document_ai_version": extractor.version,
            "warm_up_seconds": warm_up_seconds, "calls": calls}


def measure_reader_init(repeat: int) -> dict:
    from document_ai.ocr import PaddleReader

    calls = []
    for i in range(1, repeat + 1):
        t = time.perf_counter()
        PaddleReader(settings.document_ai_model_dir)
        calls.append({"call": i, "seconds": round(time.perf_counter() - t, 3), "max_rss_mb": _rss_mb()})
    return {"reader_init": calls}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("file", nargs="?", type=Path)
    parser.add_argument("--mode", choices=["auto", "paddle", "accurate"], default="auto")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--reader-init", action="store_true")
    args = parser.parse_args()
    out = measure_reader_init(args.repeat) if args.reader_init else measure_extract(args.file, args.mode, args.repeat)
    out.update(machine=platform.machine(), import_seconds=round(import_seconds, 3))
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
