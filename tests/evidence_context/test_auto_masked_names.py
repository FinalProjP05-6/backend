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


def test_known_name_in_sentence_is_dropped_without_label():
    """형민님 재현: 이름 칸 not_found + 라벨 없는 문장 속 이름. 신청·인사 이름으로 뺀다."""
    from app.worker.upload_context import UploadContexts
    from app.config import settings
    bundle = bundle_with_name_row()
    x = bundle['extraction']
    x['evidence'].append(line('sentence', '김가상 2026학년도 2학기 등록금 납부', [10, 250, 400, 270]))
    x.update(document_id='synthetic', extraction_run_id='run', source_sha256='a' * 64, extraction_status='completed')
    bundle['review'].update(document_id='synthetic', extraction_run_id='run', source_sha256='a' * 64)
    for e in x['evidence']:
        e['recognition_score'] = .99
    assert 'sentence' not in _private_evidence(bundle)
    assert 'sentence' in _private_evidence(bundle, ('김가상',))
    assert 'sentence' in _private_evidence(bundle, ('김 가상',))
    from types import SimpleNamespace
    policy = SimpleNamespace(model_dump=lambda **_: {'program_code': 'TUITION', 'policy_version': 'v',
                                                     'policy_sha256': '0' * 64})
    target = {'kind': 'document', 'document_id': 'synthetic', 'extraction_run_id': 'run'}
    old = settings.review_auto_masked_text
    settings.review_auto_masked_text = True
    try:
        for condition in ('term_regular', 'payment_status'):
            without = UploadContexts().bind_source(None).resolve(condition, target, policy, bundle, 's')
            assert 'sentence' in selected(without), condition
            known = UploadContexts().bind_source(None, known_names=('김가상',)).resolve(
                condition, target, policy, bundle, 's')
            assert known['text_origin'] == 'auto_masked'
            assert 'sentence' not in selected(known), condition
    finally:
        settings.review_auto_masked_text = old


def test_auto_masked_scholarship_row_keeps_label_and_values_only():
    bundle = bundle_with_name_row()
    x = bundle['extraction']
    x['evidence'] += [line('sch-name', '가상인', [10, 300, 60, 320]),
                      line('sch-label', '국가장학금', [80, 300, 160, 320]),
                      line('sch-amount', '1,000,000', [180, 300, 260, 320])]
    cell = {'status': 'extracted', 'normalized_value': 1_000_000, 'evidence_refs': ['sch-amount']}
    x['tables'].append({'kind': 'detail', 'raw_label': '국가장학금',
                        'evidence_refs': ['sch-name', 'sch-label', 'sch-amount'], 'cells': {'amount': cell}})
    ids = [e['id'] for e in x['evidence']]
    masked = selected(build_text_context('scholarship_class', bundle, approval(bundle, 'auto_masked', ids)))
    assert 'sch-name' not in masked and {'sch-label', 'sch-amount'} <= set(masked)
    reviewed = selected(build_text_context('scholarship_class', bundle, approval(bundle, 'synthetic', ids)))
    assert 'sch-name' in reviewed


def test_school_name_label_is_not_a_person_label():
    from app.worker.upload_context import NAME_LABEL
    assert not NAME_LABEL.search('학교이름')
    assert NAME_LABEL.search('학생이름') and NAME_LABEL.search('성명')


def test_known_names_come_from_application_and_hr(monkeypatch):
    from types import SimpleNamespace
    from app.config import settings
    from app.worker import review
    from app.worker.upload_context import UploadContexts
    employees = {1: SimpleNamespace(name='가상직원', spouse_employee_id=2), 2: SimpleNamespace(name='가상배우자',
                                                                                     spouse_employee_id=None)}
    session = SimpleNamespace(get=lambda model, key: employees.get(key),
                              scalars=lambda query: ['가상자녀', '가상부모'])
    setup = SimpleNamespace(contexts=UploadContexts(), hr_profiles=None)
    monkeypatch.setattr(settings, 'review_auto_masked_text', False)
    assert review._known_names(session, setup, {'student_name': '가상학생'}, None, 1) == ()
    monkeypatch.setattr(settings, 'review_auto_masked_text', True)
    names = review._known_names(session, setup, {'student_name': '가상학생'}, None, 1)
    assert set(names) == {'가상학생', '가상직원', '가상배우자', '가상자녀', '가상부모'}


def test_inline_name_keeps_the_line_below():
    """'학생명: 김하늘'처럼 이름이 라벨 줄에 같이 있으면 그 줄만 빼고 아래 학기 줄은 남긴다."""
    evidence = [line('name', '학생명: 가상인', [96, 334, 304, 365]),
                line('term', '2026학년도 2학기', [96, 402, 382, 433]),
                line('label', '성명', [96, 500, 150, 530]),
                line('value', '가상둘', [96, 560, 160, 590])]
    bundle = {'extraction': {'fields': {}, 'evidence': evidence}, 'review': {'fields': {}}}
    private = _private_evidence(bundle)
    assert 'name' in private and 'term' not in private
    assert {'label', 'value'} <= private



def test_combined_header_row_drops_the_name_below():
    """#191: '성명 학과 학번'처럼 이름 라벨과 다른 열 머리글이 한 줄로 읽히면 값이 붙은 줄이 아니라 머리글이다.
    아래의 미등록 이름+학기 줄은 빠지고, '학생명: 이름' 아래 학기 줄은 그대로 남는다."""
    evidence = [line('header', '성명 학과 학번', [10, 50, 300, 70]),
                line('row', '가상인 2026학년도 2학기', [10, 80, 300, 100]),
                line('inline', '학생명: 가상둘', [10, 300, 200, 320]),
                line('term', '2026학년도 2학기', [10, 340, 200, 360])]
    bundle = {'extraction': {'fields': {}, 'evidence': evidence}, 'review': {'fields': {}}}
    private = _private_evidence(bundle)  # 미등록 이름: known_names 없음
    assert {'header', 'row'} <= private
    assert 'inline' in private and 'term' not in private


def test_header_words_do_not_hide_an_inline_name():
    """다른 열 머리글이 섞여도 이름 글자가 남으면 값이 붙은 줄이다(그 줄은 빠진다)."""
    evidence = [line('mixed', '성명 가상인 학번 20261234', [10, 50, 300, 70]),
                line('term', '2026학년도 2학기', [10, 80, 300, 100])]
    bundle = {'extraction': {'fields': {}, 'evidence': evidence}, 'review': {'fields': {}}}
    private = _private_evidence(bundle)
    assert 'mixed' in private and 'term' not in private
