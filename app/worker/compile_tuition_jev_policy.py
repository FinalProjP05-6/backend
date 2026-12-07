"""Compile the opt-in tuition Jev policy from the verified v3 rule policy."""

import argparse
from hashlib import sha256
from pathlib import Path

import yaml

from app.rule_engine.policy_compiler import compile_authoring_bytes, compiled_policy_bytes
from app.rule_engine.policy_loader import parse_policy_yaml
from app.worker.tuition_jev import JEV_METHOD, POLICY_VERSION


def derive_policy(examples: Path):
    """The derived authoring YAML bytes, bindings YAML bytes and compiled policy.

    The authoring and bindings files are the editable source of the compiled policy: compiling them
    again (app.rule_engine.policy_review) gives the same policy, so HR policy editing can start from them."""
    base = examples / "tuition_automatic_v3_authoring.yaml"
    binding = examples / "tuition_automatic_v3_bindings.yaml"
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
        conditions[condition]["method"] = JEV_METHOD
        conditions[condition]["decision"] = {"scope": "all_documents", "pass_values": accepted, "fail_values": []}
    bindings_content = yaml.safe_dump(bindings, allow_unicode=True, sort_keys=False).encode()
    compiled = compile_authoring_bytes(content, parse_policy_yaml(bindings_content))
    return content, bindings_content, compiled


def compile_policy(examples: Path):
    return derive_policy(examples)[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--examples", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--authoring-output", type=Path,
                        help="Also write the derived authoring YAML (POLICY_AUTHORING_PATH).")
    parser.add_argument("--bindings-output", type=Path,
                        help="Also write the derived bindings YAML (POLICY_BINDINGS_PATH).")
    args = parser.parse_args()
    if (args.authoring_output is None) != (args.bindings_output is None):
        parser.error("--authoring-output and --bindings-output go together")
    authoring, bindings, compiled = derive_policy(args.examples)
    args.output.write_bytes(compiled_policy_bytes(compiled))
    if args.authoring_output is not None:
        args.authoring_output.write_bytes(authoring)
        args.bindings_output.write_bytes(bindings)


if __name__ == "__main__":
    main()
