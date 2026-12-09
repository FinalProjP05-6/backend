"""Synthetic linkage regressions; no personal OCR or live model calls."""
import copy
import pytest

from app.worker.automatic_context import DocumentApproval, TextApproval, build_text_context
from app.worker.bundle import bundle_sha256


def sample(count=26):
    evidence = [{'id': f'line-{i}', 'document_id': 'synthetic', 'page': 1,
                 'text': '금액 근거' if i else '실납부액'} for i in range(count)]
    evidence[1]['text'] = '4,657,000'
    evidence.extend([{'id': 'title', 'document_id': 'synthetic', 'page': 1, 'text': '등록금 납부확인서'},
                     {'id': 'assertion', 'document_id': 'synthetic', 'page': 1,
                      'text': '위와 같이 등록금을 납부하였음을 확인합니다.'}])
    field = {'normalized_value': 4_657_000, 'status': 'extracted', 'unit': 'KRW',
             'evidence_refs': [f'line-{i}' for i in range(count)]}
    fields = {'paid_amount': field}
    bundle = {'extraction': {'document_id': 'synthetic', 'extraction_run_id': 'run',
                            'evidence': evidence, 'fields': fields, 'tables': []},
              'review': {'fields': copy.deepcopy(fields)}}
    approval = DocumentApproval(
        target={"document_id": "synthetic", "extraction_run_id": "run"},
        policy={"program_code": "TUITION", "policy_version": "TUITION-AUTOMATIC-v2-draft",
                "policy_sha256": "0" * 64},
        bundle_sha256=bundle_sha256(bundle["extraction"], bundle["review"]),
        submission_id="synthetic-submission",
        text=TextApproval(evidence_ids=[e["id"] for e in evidence], readability="readable",
                          text_origin="synthetic", external_text_reviewed=True),
    )
    return bundle, approval


def ids(context):
    return [ref['evidence_id'] for ref in context['evidence_refs']]


def test_payment_preserves_complete_field_and_completion_assertion():
    bundle, approval = sample()
    before = copy.deepcopy(bundle)
    result = build_text_context('payment_status', bundle, approval)
    assert set(f'line-{i}' for i in range(26)) <= set(ids(result))
    assert 'assertion' in ids(result)
    assert bundle == before


@pytest.mark.parametrize('reason', ['unapproved', 'sensitive', 'oversize-count', 'oversize-text'])
def test_incomplete_field_group_is_not_truncated_or_recovered_as_keywords(reason):
    bundle, approval = sample(49 if reason == 'oversize-count' else 26)
    if reason == 'unapproved':
        approval.text.evidence_ids.remove('line-1')
    if reason == 'sensitive':
        bundle['extraction']['evidence'][1]['text'] = '학번 123456789'
    if reason == 'oversize-text':
        for entry in bundle['extraction']['evidence'][:26]:
            entry['text'] = '납부액' * 90
    result = build_text_context('payment_status', bundle, approval)
    assert not any(ref.startswith('line-') for ref in ids(result))
    assert 'assertion' in ids(result)


@pytest.mark.parametrize('change', ['status', 'value', 'refs', 'unit'])
def test_uncertain_or_conflicting_field_cannot_supply_bare_value(change):
    bundle, approval = sample()
    field = bundle['review']['fields']['paid_amount']
    if change == 'status': field['status'] = 'needs_review'
    if change == 'value': field['normalized_value'] = 10
    if change == 'refs': field['evidence_refs'] = ['line-1']
    if change == 'unit': field['unit'] = 'USD'
    result = build_text_context('payment_status', bundle, approval)
    assert 'line-1' not in ids(result)


def test_scholarship_links_two_columns_and_zero_without_using_payment_total():
    bundle, approval = sample()
    x = bundle['extraction']
    for ref, text in [('reduction-header', '학비 감면'), ('reduction-value', '1,000,000'),
                      ('direct-header', '직접 지급'), ('direct-value', '0')]:
        x['evidence'].append({'id': ref, 'document_id': 'synthetic', 'page': 1, 'text': text})
        approval.text.evidence_ids.append(ref)
    for name, prefix, value in [('scholarship_reduction', 'reduction', 1_000_000),
                                ('scholarship_direct', 'direct', 0)]:
        field = {'status': 'extracted', 'normalized_value': value, 'unit': 'KRW',
                 'evidence_refs': [f'{prefix}-header', f'{prefix}-value']}
        x['fields'][name] = field
        bundle['review']['fields'][name] = copy.deepcopy(field)
    result = build_text_context('scholarship_class', bundle, approval)
    assert {'reduction-value', 'direct-value'} <= set(ids(result))
    assert 'line-1' not in ids(result)


def test_document_title_and_assertion_are_both_selected_and_no_approval_is_inferred():
    bundle, approval = sample()
    approval.text.external_text_reviewed = False
    approval.text.text_origin = None
    result = build_text_context('document_kind', bundle, approval)
    assert result['title'] == '등록금 납부확인서'
    assert {'title', 'assertion'} <= set(ids(result))
    assert result['external_text_reviewed'] is False and result['text_origin'] is None


def test_school_field_can_link_spaced_name_without_inventing_course_type():
    bundle, approval = sample()
    bundle['extraction']['evidence'][1]['text'] = '가 상 대 학 교'
    field = {'status': 'extracted', 'normalized_value': '가상대학교', 'unit': None,
             'evidence_refs': ['line-1']}
    bundle['extraction']['fields']['school_name'] = field
    bundle['review']['fields']['school_name'] = copy.deepcopy(field)
    result = build_text_context('school_official', bundle, approval)
    assert ids(result) == ['line-1']
    assert 'course_type' not in str(result)


@pytest.mark.parametrize("text", ["상기 학생은 등록하였음을 확인합니다", "교육비를 지출하였음을 증명합니다",
                                  "다음과 같이 등록한 사실을 확인함",
                                  "위와 같이 본 대학교 등록금을 남입하였음을 확인합니다",
                                  "위와 같이 납부하였음을 확인함."])
def test_payment_selects_reviewed_attestation(text):
    bundle, approval = sample()
    bundle["extraction"]["evidence"][-1]["text"] = text
    assert "assertion" in ids(build_text_context("payment_status", bundle, approval))
    approval.text.evidence_ids.remove("assertion")
    assert "assertion" not in ids(build_text_context("payment_status", bundle, approval))


def test_j7_date_caption_requires_resolved_source():
    bundle, approval = sample()
    bundle["extraction"]["evidence"].append(
        {"id": "date", "text": "등록일자: 2026.03.02", "page": 1}
    )
    approval.text.evidence_ids.append("date")
    assert "date" in ids(build_text_context("payment_status", bundle, approval))
    bundle["review"]["fields"]["payment_date"] = {
        "status": "needs_review", "evidence_refs": ["date"],
    }
    assert "date" not in ids(build_text_context("payment_status", bundle, approval))


def test_j7_monthly_rows_keep_both_periods_and_only_confirmed_detail_cells():
    bundle, approval = sample()
    for index, (month, kind, status) in enumerate([
        ("2025-03", "detail", "extracted"), ("2026-09", "detail", "extracted"),
        ("2026-09", "detail", "needs_review"), ("2026-09", "total", "extracted"),
    ]):
        label, amount = f"row-{index}", f"amount-{index}"
        bundle["extraction"]["evidence"].extend(
            [{"id": label, "text": month, "page": 1}, {"id": amount, "text": "12,000", "page": 1}]
        )
        approval.text.evidence_ids.extend([label, amount])
        bundle["extraction"]["tables"].append({
            "kind": kind, "payment_month": month, "evidence_refs": [label],
            "cells": {"paid_amount": {"status": status, "evidence_refs": [amount]}},
        })
    selected = set(ids(build_text_context("payment_status", bundle, approval)))
    assert {"row-0", "amount-0", "row-1", "amount-1"} <= selected
    assert not selected & {"row-2", "amount-2", "row-3", "amount-3"}


def hr_corrected(bundle, value=2_900_000, **change):
    """backend #139 정정: 검토 값만 바꾸고 원문 근거·상태는 그대로 둔다."""
    field = bundle['review']['fields']['paid_amount']
    field.update(normalized_value=value, method='hr_correction', corrected=True, **change)
    return bundle


def test_hr_corrected_field_keeps_its_ocr_evidence_for_payment_status():
    # decision-ai #102는 정정 필드의 근거 줄이 모두 발췌에 있어야 HR 값을 `hr_value`로 문맥에 넣는다.
    # 라벨('실납부액')과 숫자('4,657,000')가 다른 줄이라 필드 근거로만 고를 수 있다.
    bundle, approval = sample()
    result = build_text_context('payment_status', hr_corrected(bundle), approval)
    assert {'line-0', 'line-1'} <= set(ids(result))


def test_hr_zero_correction_also_keeps_the_amount_lines():
    # 0원 정정도 같은 근거를 고른다. 납부 완료 차단은 Decision AI가 검토 필드에서 직접 한다(#102).
    bundle, approval = sample()
    result = build_text_context('payment_status', hr_corrected(bundle, 0), approval)
    assert {'line-0', 'line-1'} <= set(ids(result))


@pytest.mark.parametrize('change', ['not-flagged', 'method', 'refs', 'status', 'type', 'unapproved'])
def test_only_a_complete_approved_hr_correction_is_selected(change):
    bundle, approval = sample()
    hr_corrected(bundle)
    field = bundle['review']['fields']['paid_amount']
    if change == 'not-flagged': field['corrected'] = False
    if change == 'method': field['method'] = 'ocr'
    if change == 'refs': field['evidence_refs'] = ['line-1']
    if change == 'status': field['status'] = 'needs_review'
    if change == 'type': field['normalized_value'] = '2900000'
    if change == 'unapproved': approval.text.evidence_ids.remove('line-1')
    result = build_text_context('payment_status', bundle, approval)
    if change == 'unapproved':  # 승인 범위를 넓히지 않고, 묶음 전체를 버린다
        assert not any(ref.startswith('line-') for ref in ids(result))
    else:  # 숫자만 있는 줄은 필드 근거로만 고를 수 있다
        assert 'line-1' not in ids(result)


def test_hr_corrected_school_name_is_not_selected_for_school_type():
    # 학교 유형(school_official)은 정정값을 받지 않는다(decision-ai #102 HR_CORRECTION_CONDITIONS).
    bundle, approval = sample()
    evidence = bundle['extraction']['evidence']
    evidence.append({'id': 'school', 'document_id': 'synthetic', 'page': 1, 'text': '학교명 가상'})
    original = {'normalized_value': '가상대학', 'status': 'extracted', 'evidence_refs': ['school']}
    bundle['extraction']['fields']['school_name'] = original
    bundle['review']['fields']['school_name'] = dict(original, normalized_value='가상고등학교',
                                                      method='hr_correction', corrected=True)
    approval.text.evidence_ids.append('school')
    assert 'school' not in ids(build_text_context('school_official', bundle, approval))


def test_selection_matches_decision_ai_correction_conditions():
    decision_context = pytest.importorskip('decision_ai.context')
    from app.worker.evidence_selection import HR_CORRECTION_CONDITIONS
    assert HR_CORRECTION_CONDITIONS == decision_context.HR_CORRECTION_CONDITIONS
