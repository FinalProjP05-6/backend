import sys
from types import ModuleType, SimpleNamespace

import pytest

from scripts.evaluate_tuition_jev import J4_CHOICES, choice_result, reviewed_lines, term_guard


@pytest.mark.parametrize(("text", "choice", "allowed"), [
    (["2026-2"], "semester_2", True),
    (["Fall semester"], "semester_2", True),
    (["2026학년도 1학기", "2026학년도 2학기"], "semester_2", False),
    (["2026-08-25"], "semester_2", False),
    (["2학기", "하계 계절학기"], "semester_2", False),
    (["하계 계절학기"], "summer_session", True),
    (["대학본부"], "graduate_term", False),
])
def test_term_choice_requires_compatible_ocr_evidence(text, choice, allowed):
    assert term_guard(text, choice) is allowed


def test_source_mismatch_and_sensitive_lines_are_excluded():
    extraction = {"document_id": "doc", "evidence": [
        {"id": "good", "document_id": "doc", "text": "2026학년도 2학기"},
        {"id": "other", "document_id": "old", "text": "2026학년도 1학기"},
        {"id": "sensitive", "document_id": "doc", "text": "학번 000123456"},
    ]}
    assert reviewed_lines(extraction) == {"good": "2026학년도 2학기"}


def test_high_confidence_unsupported_choice_is_held(monkeypatch):
    library = ModuleType("decision_ai")
    library.JevError = type("JevError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "decision_ai", library)

    class Answer:
        def classify(self, **kwargs):
            assert kwargs["question_id"] == "term_regular"
            return SimpleNamespace(choice="semester_2", confidence=.99,
                                   model_dump=lambda **kw: {"choice": "semester_2", "confidence": .99})

    result = choice_result(Answer(), "term_regular", question="학기 구분", choices=J4_CHOICES,
                           state={"excerpts": ["2026-08-25"]}, evidence_refs=["date"], threshold=.9,
                           guard=lambda choice: term_guard(["2026-08-25"], choice))
    assert result["status"] == "review"
    assert result["judgment"] is None
