"""Compile the opt-in tuition Jev policy from the verified v2 rule policy."""

import argparse
from hashlib import sha256
from pathlib import Path

import yaml

from app.rule_engine.policy_compiler import compile_authoring_bytes, compiled_policy_bytes
from app.rule_engine.policy_loader import parse_policy_yaml
from app.worker.tuition_jev import POLICY_VERSION


def compile_policy(examples: Path):
    base = examples / "tuition_automatic_v2_authoring.yaml"
    binding = examples / "tuition_automatic_v2_bindings.yaml"
    authoring = parse_policy_yaml(base.read_bytes())
    bindings = parse_policy_yaml(binding.read_bytes())
    # Validate the source pair before deriving the explicitly selected variant.
    compile_authoring_bytes(base.read_bytes(), bindings)
    authoring["name"] = "학자금 문서·학기 Jev 연동 검증 예제"
    authoring["policy_version"] = POLICY_VERSION
    content = yaml.safe_dump(authoring, allow_unicode=True, sort_keys=False).encode()
    bindings["policy_version"] = POLICY_VERSION
    bindings["authoring_sha256"] = sha256(content).hexdigest()
    for clause in bindings["clauses"]:
        clause["policy_version"] = POLICY_VERSION
    conditions = {condition["id"]: condition for condition in bindings["conditions"]}
    for condition, accepted in {
        "document_kind": ["tuition_payment_certificate", "alternative_payment_confirmation", "receipt"],
        "term_regular": ["semester_1", "semester_2"],
    }.items():
        conditions[condition]["method"] = "code+jev"
        conditions[condition]["decision"] = {"scope": "all_documents", "pass_values": accepted, "fail_values": []}
    return compile_authoring_bytes(content, bindings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--examples", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_bytes(compiled_policy_bytes(compile_policy(args.examples)))


if __name__ == "__main__":
    main()
