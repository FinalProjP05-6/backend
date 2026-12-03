"""Check the locked review SDKs without loading OCR or making model calls."""
import importlib.metadata
import json
from pathlib import Path
import sys
import tomllib


def main():
    from decision_ai import CommonDecisionRequest
    from document_ai.j5_item_links import verify_j5_items
    assert CommonDecisionRequest is not None and callable(verify_j5_items)
    forbidden = {"paddle", "paddleocr", "cv2", "numpy"}
    assert not forbidden.intersection(k.split(".")[0] for k in sys.modules), "OCR imported"
    installed = {d.metadata["Name"].lower() for d in importlib.metadata.distributions()}
    assert not installed.intersection({"paddleocr", "paddlepaddle", "opencv-python", "opencv-contrib-python"})
    lock = tomllib.loads((Path(__file__).parents[1] / "uv.lock").read_text())
    for name in ("skala-decision-ai", "skala-document-ai"):
        package = next(p for p in lock["package"] if p["name"] == name)
        expected = package["source"]["git"].rpartition("#")[2]
        direct = json.loads(importlib.metadata.distribution(name).read_text("direct_url.json"))
        assert direct["vcs_info"]["commit_id"] == expected, f"{name} revision mismatch"
        print(f"{name}: {expected}; OCR not loaded")


if __name__ == "__main__":
    main()
