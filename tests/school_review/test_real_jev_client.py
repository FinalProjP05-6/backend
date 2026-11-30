from types import SimpleNamespace

import pytest

decision_ai = pytest.importorskip("decision_ai")

from app.rule_engine.schemas import EvidenceRef, Value
from app.worker.decision import DecisionAiClient


@pytest.mark.parametrize("confidence,expected", [(1.0, "classified"), (0.5, "needs_review")])
def test_j3_uses_actual_jev_client_and_rag_options(schools, loaded, confidence, expected):
    calls = []
    class FixedSDK:
        def system_one(self, **kwargs):
            calls.append(kwargs)
            options = kwargs["questions"]["school_official"].criteria
            return SimpleNamespace(model="offline-fixed-sdk", choices={"school_official": SimpleNamespace(
                choice="부설기관(평생교육원 등)", confidence=confidence,
                probabilities={key: float(key == "부설기관(평생교육원 등)") for key in options})})
    value = Value(state="available", value="서울대학교 평생교육원", reason="합성 원문", method="synthetic",
                  evidence_refs=[EvidenceRef(document_id="demo", extraction_run_id="run", evidence_id="school")])
    _, record = schools.prepare({"document.school_name": value}, conditions=loaded.definition.conditions)
    request = {**record["j3_request"], "request_id": "demo-school", "target": {"kind": "document"},
               "policy": loaded.ref.model_dump()}
    client = DecisionAiClient.__new__(DecisionAiClient)
    client._lib = decision_ai
    client._client = decision_ai.JevClient(FixedSDK())
    response = client.classify_school(request)
    assert response["condition_status"] == expected
    assert len(calls) == 1
    assert set(calls[0]["questions"]["school_official"].criteria) == set(schools.question["options"])
    assert response["model_result"]["confidence"] == confidence
