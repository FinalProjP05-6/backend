"""Synthetic linkage regressions; no personal OCR or live model calls."""
import copy
import pytest

from app.worker.automatic_context import DocumentApproval, TextApproval, build_text_context
from app.corrections import apply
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


@pytest.mark.parametrize('value', [4_000_000, 0])
def test_hr_corrected_field_keeps_its_source_lines(value):
    """HR 정정(corrections.apply)은 값만 바꾸고 근거 줄은 그대로라, 그 줄을 발췌에 넣는다.
    Decision AI는 줄의 OCR 값 옆에 HR 값을 따로 받는다(decision-ai #102). 0원 정정도 넣어야
    Decision AI가 납부 완료를 막는 근거를 함께 본다."""
    bundle, approval = sample()
    bundle['review'] = apply(bundle['review'], {'paid_amount': value})
    assert set(f'line-{i}' for i in range(26)) <= set(ids(build_text_context('payment_status', bundle, approval)))


@pytest.mark.parametrize('change', ['unmarked', 'refs', 'type', 'unapproved'])
def test_hr_corrected_field_without_the_same_source_stays_out(change):
    bundle, approval = sample()
    bundle['review'] = apply(bundle['review'], {'paid_amount': 4_000_000})
    field = bundle['review']['fields']['paid_amount']
    if change == 'unmarked': field['corrected'] = False
    if change == 'refs': field['evidence_refs'] = ['line-1']
    if change == 'type': field['normalized_value'] = '4000000'
    if change == 'unapproved': approval.text.evidence_ids.remove('line-1')
    assert 'line-1' not in ids(build_text_context('payment_status', bundle, approval))


@pytest.mark.parametrize('condition_id,name', [('school_official', 'school_name'),
                                               ('school_official', 'course_type'),
                                               ('term_regular', 'course_type')])
def test_corrected_field_stays_out_where_decision_ai_drops_the_hr_value(condition_id, name):
    """decision-ai #102는 학교 유형 조건과 과정 구분에는 HR 값을 받지 않는다. 그 칸을 고쳤는데 OCR 줄만
    나가면 Jev가 고치기 전 값을 보므로, 필드 근거로는 넣지 않는다(키워드에도 맞지 않는 줄)."""
    bundle, approval = sample()
    bundle['extraction']['evidence'][1]['text'] = '한빛 캠퍼스'
    field = {'status': 'extracted', 'normalized_value': '한빛캠퍼스', 'unit': None, 'evidence_refs': ['line-1']}
    for part in ('extraction', 'review'):
        part = bundle[part]['fields']
        part[name] = copy.deepcopy(field)
    assert 'line-1' in ids(build_text_context(condition_id, bundle, approval))  # 확인만 한 값은 그대로 나간다
    bundle['review'] = apply(bundle['review'], {name: '새빛캠퍼스'})
    assert 'line-1' not in ids(build_text_context(condition_id, bundle, approval))


def test_corrected_group_that_does_not_fit_leaves_its_lines_to_keywords():
    """확인만 한 칸의 묶음이 다 안 들어가면 그 줄은 키워드로도 넣지 않는다(위 테스트). 정정 칸은 이 PR
    전처럼 키워드 경로에 남긴다. 고친 값이 묶음 한도 때문에 납부 확인 줄까지 막지 않게 한다."""
    bundle, approval = sample(49)
    bundle['review'] = apply(bundle['review'], {'paid_amount': 4_000_000})
    result = ids(build_text_context('payment_status', bundle, approval))
    assert 'line-0' in result and 'assertion' in result  # line-0 '실납부액'은 납부 키워드에 맞는다
    assert 'line-1' not in result  # 금액 숫자 줄은 키워드에 맞지 않는다


def test_correction_fields_match_the_pinned_decision_ai():
    """CORRECTION_FIELDS는 decision-ai가 HR 값을 받는 조건·필드를 옮긴 것이다. 고정 버전을 올릴 때 어긋나면 실패한다."""
    context = pytest.importorskip('decision_ai.context')
    from app.worker.evidence_selection import CORRECTION_FIELDS, FIELD_NAMES, SCOPE_FIELDS
    assert set(CORRECTION_FIELDS) == set(context.HR_CORRECTION_CONDITIONS)
    for condition_id, names in CORRECTION_FIELDS.items():
        selectable = set(FIELD_NAMES[condition_id]) | (
            set(SCOPE_FIELDS) if condition_id in {'document_kind', 'scholarship_class'} else set())
        assert names == selectable & set(context.FIELD_NAMES[condition_id]), condition_id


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
