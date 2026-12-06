"""Preview source-bound J8 crops and evaluate explicitly approved regions with Jev."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from PIL import Image

from app.rule_engine.policy_loader import load_policy_file
from app.rule_engine.schemas import CheckRequest, CheckResult
from app.worker.automatic_context import DocumentApproval, ImageApproval
from app.worker.bundle import bundle_sha256
from app.worker.decision import DecisionAiClient
from app.worker.decision_material import build_image_context, render_image_crop
from app.worker.observations import execute_observations
from app.worker.readability_regions import select_readability_region
from app.worker.upload_context import _private_evidence


class EvaluationContext:
    def __init__(self, context):
        self.context = context

    def resolve(self, condition_id, target, policy, bundle, submission_id):
        return self.context


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def evaluate(args):
    policy = load_policy_file(args.policy)
    sources = {sha256(path.read_bytes()).hexdigest(): path
               for path in sorted(args.source_dir.rglob("*.png"))}
    approvals = json.loads(args.approved_regions.read_text()) if args.approved_regions else None
    cases = sorted(args.reviewed_ocr_dir.glob("case-*.json"))
    if not cases or not sources:
        raise ValueError("Source PNGs and reviewed OCR cases are required.")
    args.output.mkdir(parents=True, exist_ok=True)
    proposals, results = {}, {}
    client = None
    try:
        for record in cases:
            bundle = json.loads(record.read_text())["bundle"]
            extraction, review = bundle["extraction"], bundle["review"]
            source_sha = extraction["source_sha256"]
            path = sources.get(source_sha)
            region, context = None, {}
            if path is not None and review.get("source_sha256") == source_sha:
                with Image.open(path) as image:
                    region = select_readability_region(bundle, image.size, _private_evidence(bundle))
            identity = {name: extraction[name] for name in ("document_id", "extraction_run_id")}
            case = record.stem
            if region:
                proposals[case] = region | {
                    "source_sha256": source_sha, "bundle_sha256": bundle_sha256(extraction, review),
                }
                reviewed = approvals is not None and approvals.get(case) == proposals[case]
                if approvals is None or reviewed:
                    spec = {name: region[name] for name in (
                        "page", "render_size", "region", "evidence_ids", "redactions",
                    )}
                    image_spec = ImageApproval(
                        **spec, image_origin="deidentified" if reviewed else None,
                        external_image_reviewed=reviewed, region_confirmed=reviewed,
                    )
                    if not reviewed:
                        crop = render_image_crop(image_spec, path, source_sha)
                        if crop:
                            (args.output / f"{case}.png").write_bytes(crop)
                        continue
                    approval = DocumentApproval.model_validate({
                        "target": identity, "policy": policy.ref.model_dump(mode="json"),
                        "bundle_sha256": proposals[case]["bundle_sha256"], "submission_id": case,
                        "images": {"readability": image_spec},
                    })
                    context = build_image_context("readability", bundle, approval, path)
            if approvals is None:
                continue
            if args.case and case not in args.case:
                continue
            if client is None:
                from dotenv import load_dotenv
                if args.env_file:
                    load_dotenv(args.env_file)
                client = DecisionAiClient()
            common = {"request_id": case, "submission_id": case, "policy": policy.ref}
            initial = CheckRequest(**common, documents=[identity], facts={})
            checked = CheckResult(**common, results=[], pending_condition_ids=[])
            output = execute_observations(
                condition_ids=("readability",), initial=initial, checked=checked, policy=policy,
                bundle=bundle, client=client, contexts=EvaluationContext(context), run_id=case,
                result_id=case, attempt_count=1, max_attempts=1,
            )
            response = output.responses[0]
            results[case] = {"region": region, "image_sha256": context.get("image_sha256"),
                             "seconds": round(output.seconds, 3), "response": response}
            write_json(args.output / "results.json", results)
            print(case, response["execution_status"], response["condition_status"], flush=True)
    finally:
        if client is not None:
            client.close()
    write_json(args.output / "proposals.json", proposals)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--reviewed-ocr-dir", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--approved-regions", type=Path,
                        help="JSON subset of proposals containing only reviewed, deidentified crops.")
    parser.add_argument("--case", action="append", help="Evaluate only this case (repeatable).")
    evaluate(parser.parse_args())


if __name__ == "__main__":
    main()
