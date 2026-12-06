"""Run J1/J3/J4 Choice on reviewed tuition OCR bundles without changing policy results."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path

from app.rule_engine.policy_loader import load_policy_file
from app.rule_engine.schemas import EvidenceRef, Value
from app.worker.school_review import SchoolReview
from app.worker.tuition_jev import choice_result, evaluate_j1, evaluate_j4, reviewed_lines


def evaluate_bundle(bundle, policy, schools, client):
    extraction, review = bundle["extraction"], bundle["review"]
    safe = reviewed_lines(extraction)
    unsupported = extraction.get("extraction_status") == "failed" or (
        review.get("followup", {}).get("action") == "reject_and_request_reupload"
    )
    if unsupported:
        return {key: {"status": "skipped", "reason": "document_unavailable", "api_calls": 0}
                for key in ("J1", "J3", "J4")}
    j1 = evaluate_j1(client, extraction, safe)

    school = review.get("fields", {}).get("school_name") or {}
    identity = {key: extraction[key] for key in ("document_id", "extraction_run_id")}
    school_refs = [EvidenceRef(**identity, evidence_id=key)
                   for key in school.get("evidence_refs", []) if key in safe]
    facts = {}
    if school.get("status") == "extracted" and school_refs and len(school_refs) == len(school["evidence_refs"]):
        facts["document.school_name"] = Value(state="available", value=school["normalized_value"],
                                               reason="검토된 학교명", method="document_ai",
                                               evidence_refs=school_refs)
    value, record = schools.prepare(facts, conditions=policy.definition.conditions,
                                    school_field=school, evidence_ids=set(safe))
    planned = record["j3_request"]
    if planned is None:
        j3 = {"status": "registry" if value.state == "available" else "review",
              "judgment": value.value, "reason": value.reason, "api_calls": 0}
    else:
        # Use the registry candidates and its current Choice criteria. Only the
        # reviewed OCR name may be sent, so drop any unreviewed raw spelling.
        state = planned["state"] | {"raw_school_name": None}
        labels = dict.fromkeys(planned["options"])
        j3 = choice_result(client, "school_official", question=planned["instructions"],
                           choices=labels, state=state, evidence_refs=[ref.evidence_id for ref in school_refs],
                           threshold=planned["confidence_threshold"])

    j4 = evaluate_j4(client, review, safe)
    return {"J1": j1, "J3": j3, "J4": j4}


def main():
    from decision_ai import JevClient, JevError
    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewed-ocr-dir", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    policy = load_policy_file(args.policy)
    schools = SchoolReview()
    paths = sorted(args.reviewed_ocr_dir.glob("case-*.json"))
    if not paths:
        parser.error("검토된 OCR 묶음이 없습니다.")
    load_dotenv(args.env_file, override=False)
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.umask(0o077)
    counts = Counter()
    client = JevClient.from_env()
    try:
        for path in paths:
            target = args.output / path.name
            if target.exists():
                raise FileExistsError(target)
            bundle = json.loads(path.read_text())["bundle"]
            record = evaluate_bundle(bundle, policy, schools, client)
            target.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
            counts.update((key, result["status"]) for key, result in record.items())
            print(path.stem, {key: result["status"] for key, result in record.items()}, flush=True)
    except JevError as error:
        parser.exit(2, f"Jev 연결을 완료할 수 없습니다. ({error.code})\n")
    finally:
        client.close()
    print(dict(counts))


if __name__ == "__main__":
    main()
