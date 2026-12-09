"""#152 리뷰: 이름 칸을 판독하지 못해도 이름 줄이 auto_masked 발췌로 나가지 않는다. 가상 자료, 외부 호출 없음."""
import copy

from app.worker.automatic_context import DocumentApproval, TextApproval, build_text_context
from app.worker.bundle import bundle_sha256
from app.worker.upload_context import _private_evidence


def line(i, text, box):
    return {'id': i, 'document_id': 'synthetic', 'page': 1, 'text': text, 'bbox': box}


def bundle_with_name_row():
    evidence = [
        line('title', '등록금 납부확인서', [100, 10, 300, 30]),
        line('name-label', '학생성명', [10, 50, 80, 70]),
        line('name-value', '가상인', [100, 50, 160, 70]),
        line('major', '경영학과', [300, 50, 380, 70]),
        line('row-name', '가상인', [10, 120, 60, 140]),
        line('row-month', '2026.08', [80, 120, 140, 140]),
        line('row-amount', '2,800,000', [160, 120, 240, 140]),
        line('assertion', '위와 같이 등록금을 납부하였음을 확인합니다.', [10, 200, 400, 220]),
    ]
    fields = {'student_name': {'status': 'not_found', 'normalized_value': None, 'raw_value': None,
                               'evidence_refs': ['name-label']}}
    cell = {'status': 'extracted', 'normalized_value': 2_800_000, 'evidence_refs': ['row-amount']}
    tables = [{'kind': 'detail', 'payment_month': '2026-08', 'evidence_refs': ['row-name', 'row-month', 'row-amount'],
               'cells': {'paid_amount': cell}}]
    return {'extraction': {'document_id': 'synthetic', 'extraction_run_id': 'run', 'evidence': evidence,
                           'fields': fields, 'tables': tables},
            'review': {'fields': copy.deepcopy(fields)}}


def approval(bundle, origin, ids):
    return DocumentApproval(
        target={'document_id': 'synthetic', 'extraction_run_id': 'run'},
        policy={'program_code': 'TUITION', 'policy_version': 'TUITION-AUTOMATIC-v2-draft', 'policy_sha256': '0' * 64},
        bundle_sha256=bundle_sha256(bundle['extraction'], bundle['review']), submission_id='s',
        text=TextApproval(evidence_ids=ids, readability='readable', text_origin=origin,
                          external_text_reviewed=origin != 'auto_masked'))


def selected(context):
    return [ref['evidence_id'] for ref in context['evidence_refs']]


def test_unread_name_field_still_drops_label_neighbours():
    private = _private_evidence(bundle_with_name_row())
    assert {'name-label', 'name-value'} <= private
    assert 'major' not in private and 'title' not in private


def test_auto_masked_payment_row_sends_value_lines_only():
    bundle = bundle_with_name_row()
    ids = [e['id'] for e in bundle['extraction']['evidence']]
    masked = build_text_context('payment_status', bundle, approval(bundle, 'auto_masked', ids))
    assert 'row-name' not in selected(masked)
    assert {'row-month', 'row-amount'} <= set(selected(masked))
    reviewed = build_text_context('payment_status', bundle, approval(bundle, 'synthetic', ids))
    assert 'row-name' in selected(reviewed)
