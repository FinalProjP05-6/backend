import sys
from types import ModuleType, SimpleNamespace

import pytest

from app.worker.jev_questions import runtime_questions
from app.worker.tuition_jev import (
    choice_result, confirmation_title_matches, reviewed_lines, term_guard, verified_semester_field,
)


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


def test_verified_split_term_label_and_value_support_the_model_choice():
    fields = {"semester": {"status": "extracted", "normalized_value": 2, "evidence_refs": ["header", "cell"]}}
    evidence = {"header": "학 기", "cell": "2"}
    semester = verified_semester_field(fields, evidence)
    assert semester == 2
    assert term_guard(list(evidence.values()), "semester_2", semester)
    assert not term_guard(["학기", "2", "2026학년도 1학기"], "semester_2", semester)


@pytest.mark.parametrize("evidence", [
    {"header": "납부일", "cell": "2026-08-25"},
    {"cell": "2"},
    {"header": "1학기", "cell": "2"},
])
def test_term_input_requires_approved_refs_and_explicit_scope(evidence):
    fields = {"semester": {"status": "extracted", "normalized_value": 2, "evidence_refs": ["header", "cell"]}}
    assert verified_semester_field(fields, evidence) is None


def test_high_confidence_unsupported_choice_is_held(monkeypatch):
    library = ModuleType("decision_ai")
    library.JevError = type("JevError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "decision_ai", library)

    class Answer:
        def classify(self, **kwargs):
            assert kwargs["question_id"] == "term_regular"
            return SimpleNamespace(choice="semester_2", confidence=.99,
                                   model_dump=lambda **kw: {"choice": "semester_2", "confidence": .99})

    result = choice_result(Answer(), "term_regular", question="학기 구분", choices=runtime_questions().term_regular.options,
                           state={"excerpts": ["2026-08-25"]}, evidence_refs=["date"], threshold=.9,
                           guard=lambda choice: term_guard(["2026-08-25"], choice))
    assert result["status"] == "review"
    assert result["judgment"] is None


def test_confirmation_title_only_corroborates_the_matching_choice():
    assert confirmation_title_matches("등 록 금 납 부 확 인 증", "alternative_payment_confirmation")
    assert not confirmation_title_matches("등록금 납부 확인증", "receipt")
    assert not confirmation_title_matches("수납 대상 안내, 등록금 납부 확인서", "alternative_payment_confirmation")


@pytest.mark.parametrize(("choice", "supported", "expected"), [
    ("semester_2", True, "semester_2"),
    ("semester_2", False, None),
    ("unknown", True, None),
])
def test_low_confidence_is_resolved_only_with_matching_verified_evidence(monkeypatch, choice, supported, expected):
    library = ModuleType("decision_ai")
    library.JevError = type("JevError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "decision_ai", library)
    client = SimpleNamespace(classify=lambda **kw: SimpleNamespace(
        choice=choice, confidence=.7, model_dump=lambda **kw: {"choice": choice, "confidence": .7},
    ))
    result = choice_result(client, "term_regular", question="학기 구분", choices=runtime_questions().term_regular.options,
                           state={"excerpts": ["2학기"]}, evidence_refs=["term"], threshold=.9,
                           guard=lambda value: value == "semester_2",
                           corroborates=lambda value: supported and value == "semester_2")
    assert result["judgment"] == expected
    assert result["model"] == {"choice": choice, "confidence": .7}
    if expected:
        assert result["decision_basis"] == "model_agrees_with_verified_ocr"
