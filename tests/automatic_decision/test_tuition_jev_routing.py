"""J1·J4 Jev path chosen by the condition's method, not the policy version name (backend #117 review):
a policy republished under a new version (HR policy editing, #121) must keep its Jev path. The derived
authoring/bindings YAML compile back to the same policy, so HR editing can start from them."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app.rule_engine.policy_compiler import compile_authoring_bytes, compiled_policy_bytes
from app.rule_engine.policy_loader import parse_policy_yaml
from app.worker import decision as decision_module
from app.worker.automatic_context import DocumentApproval, build_text_context
from app.worker.bundle import bundle_sha256
from app.worker.compile_tuition_jev_policy import compile_policy, derive_policy
from app.worker.tuition_jev import POLICY_VERSION, j1_material, j4_material, reviewed_lines, uses_tuition_jev

ROOT = Path(__file__).resolve().parents[2]
RENAMED = "TUITION-HR-PUBLISHED-v7"


@pytest.mark.parametrize(("condition_id", "method", "expected"), [
    ("document_kind", "code+jev", True), ("term_regular", "code+jev", True),
    ("document_kind", "jev", False), ("term_regular", "code", False), ("school_official", "code+jev", False),
])
def test_jev_path_is_the_condition_method(condition_id, method, expected):
    assert uses_tuition_jev(condition_id, method) is expected


@pytest.mark.parametrize("condition_id", ["document_kind", "term_regular"])
def test_decide_keeps_the_jev_path_under_a_new_version_name(monkeypatch, condition_id):
    policy = compile_policy(ROOT / "policies/examples")
    renamed = SimpleNamespace(ref=SimpleNamespace(policy_version=RENAMED), definition=policy.definition)
    calls = []
    monkeypatch.setattr(decision_module, "classify_approved_document",
                        lambda request, client: calls.append(request["condition_id"]) or {"routed": "tuition_jev"})
    client = object.__new__(decision_module.DecisionAiClient)
    client._lib = SimpleNamespace(CommonDecisionRequest=SimpleNamespace(model_validate=lambda request: request))
    client._client = object()
    result = client.decide({"condition_id": condition_id, "policy_version": RENAMED}, policy=renamed)
    assert result == {"routed": "tuition_jev"} and calls == [condition_id]


def test_context_selection_follows_the_method_under_a_new_version_name():
    bundle = json.loads((ROOT / "app/worker/mock_data/integrated_receipt.json").read_text())
    extraction, review = bundle["extraction"], bundle["review"]
    identity = {key: extraction[key] for key in ("document_id", "extraction_run_id")}
    ids = [line["id"] for line in extraction["evidence"]]
    approval = DocumentApproval.model_validate({
        "target": identity, "bundle_sha256": bundle_sha256(extraction, review), "submission_id": "document-1",
        "policy": {"program_code": "TUITION", "policy_version": RENAMED, "policy_sha256": "a" * 64},
        "text": {"evidence_ids": ids, "text_origin": "synthetic", "external_text_reviewed": True,
                 "readability": "readable"}})
    safe = reviewed_lines(extraction, set(ids))
    expected = {"document_kind": j1_material(extraction, safe)[1], "term_regular": j4_material(review, safe)[1]}
    for condition_id, selected in expected.items():
        context = build_text_context(condition_id, bundle, approval, method="code+jev")
        assert [ref["evidence_id"] for ref in context["evidence_refs"]] == list(selected)


def test_derived_yaml_compiles_back_to_the_same_policy(tmp_path):
    authoring, bindings, compiled = derive_policy(ROOT / "policies/examples")
    out = {name: tmp_path / name for name in ("policy.json", "authoring.yaml", "bindings.yaml", "again.json")}
    subprocess.run([sys.executable, "-m", "app.worker.compile_tuition_jev_policy", "--examples",
                    str(ROOT / "policies/examples"), "--output", str(out["policy.json"]),
                    "--authoring-output", str(out["authoring.yaml"]), "--bindings-output", str(out["bindings.yaml"])],
                   check=True, cwd=ROOT, env={"DATABASE_URL": "postgresql+psycopg://x@localhost/x",
                                             "PATH": "/usr/bin:/bin"})
    assert out["authoring.yaml"].read_bytes() == authoring and out["bindings.yaml"].read_bytes() == bindings
    assert out["policy.json"].read_bytes() == compiled_policy_bytes(compiled)
    # The editable pair goes through the ordinary policy review compiler unchanged.
    subprocess.run([sys.executable, "-m", "app.rule_engine.policy_review", str(out["authoring.yaml"]),
                    "--bindings", str(out["bindings.yaml"]), "--runtime-output", str(out["again.json"]),
                    "--require-executable"], check=True, cwd=ROOT, capture_output=True,
                   env={"DATABASE_URL": "postgresql+psycopg://x@localhost/x", "PATH": "/usr/bin:/bin"})
    assert json.loads(out["again.json"].read_text()) == json.loads(out["policy.json"].read_text())
    assert compiled.ref.policy_version == POLICY_VERSION


def test_derived_yaml_flags_go_together(tmp_path):
    result = subprocess.run([sys.executable, "-m", "app.worker.compile_tuition_jev_policy", "--examples",
                             str(ROOT / "policies/examples"), "--output", str(tmp_path / "p.json"),
                             "--authoring-output", str(tmp_path / "a.yaml")], cwd=ROOT, capture_output=True,
                            env={"DATABASE_URL": "postgresql+psycopg://x@localhost/x", "PATH": "/usr/bin:/bin"})
    assert result.returncode == 2 and not (tmp_path / "p.json").exists()


def test_jev_policy_inherits_v3_scholarship_and_application_amount_rules():
    examples = ROOT / "policies/examples"
    v3 = compile_authoring_bytes((examples / "tuition_automatic_v3_authoring.yaml").read_bytes(),
                                 parse_policy_yaml((examples / "tuition_automatic_v3_bindings.yaml").read_bytes()))
    jev = compile_policy(examples)
    before = {c.id: c for c in v3.definition.conditions}
    after = {c.id: c for c in jev.definition.conditions}
    assert {key for key in before if before[key] != after[key]} == {"document_kind", "term_regular"}
    assert after["scholarship_class"].decision.scholarship_mode == "amount_only"
    assert jev.definition.calculation == v3.definition.calculation
    assert jev.definition.calculation_cases == v3.definition.calculation_cases
    assert jev.definition.calculation_cases[0].plan.requested_mode == "within_eligible"
