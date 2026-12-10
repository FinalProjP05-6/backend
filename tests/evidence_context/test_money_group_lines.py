"""J7 금액 근거 묶음(가상 자료): 인식 점수 미달 주변 줄 한 줄 때문에 실납입액 묶음 전체가 빠지지 않게 한다.

- 확정 금액 칸 근거 묶음의 짧은 숫자·비용명 꼴 줄은 점수 0.7~0.85여도 자동 범위에 넣는다(개인정보 단계는 그대로).
- 묶음 줄이 하나라도 범위 밖이면 묶음을 잘라 보내지 않는 기존 설계는 유지한다.
"""
import copy

from app.config import settings
from app.worker.automatic_context import DocumentApproval, TextApproval, build_text_context
from app.worker.bundle import bundle_sha256
from app.worker.upload_context import UploadContexts, _money_group_line


def line(i, text, score=.99):
    return {'id': i, 'document_id': 'synthetic', 'page': 1, 'text': text, 'recognition_score': score}


def bundle(peer_text='수업료', peer_score=.81, value_refs=None, label_refs=None):
    group = [f'g{i}' for i in range(12)]
    evidence = [line('title', '등록금 납입 영수증'), line('assertion', '위 금액을 납부하였음을 확인합니다.')]
    evidence += [line(g, f'{i},000') for i, g in enumerate(group)]
    evidence[2]['text'], evidence[2]['recognition_score'] = peer_text, peer_score
    field = {'status': 'extracted', 'normalized_value': 3_000_000, 'unit': 'KRW', 'reason': '가상',
             'evidence_refs': group, 'value_evidence_refs': value_refs or [], 'label_evidence_refs': label_refs or []}
    fields = {'paid_amount': field}
    return {'extraction': {'document_id': 'synthetic', 'extraction_run_id': 'run', 'source_sha256': 'a' * 64,
                           'extraction_status': 'completed', 'document_type': 'tuition_receipt',
                           'evidence': evidence, 'fields': fields, 'tables': []},
            'review': {'document_id': 'synthetic', 'extraction_run_id': 'run', 'source_sha256': 'a' * 64,
                       'fields': copy.deepcopy(fields)}}


def approval(b, ids):
    return DocumentApproval(
        target={'document_id': 'synthetic', 'extraction_run_id': 'run'},
        policy={'program_code': 'TUITION', 'policy_version': 'v', 'policy_sha256': '0' * 64},
        bundle_sha256=bundle_sha256(b['extraction'], b['review']), submission_id='s',
        text=TextApproval(evidence_ids=ids, readability='readable', text_origin='auto_masked',
                          external_text_reviewed=False))


def selected(ctx):
    return {r['evidence_id'] for r in ctx['evidence_refs']}


def test_low_score_money_group_line_shapes():
    ids = {'g0'}
    assert _money_group_line({'id': 'g0', 'text': '수업료', 'recognition_score': .81}, ids)
    assert _money_group_line({'id': 'g0', 'text': '1', 'recognition_score': .81}, ids)
    assert not _money_group_line({'id': 'g0', 'text': '수업료', 'recognition_score': .6}, ids)
    assert not _money_group_line({'id': 'g0', 'text': '가상 학생 이름', 'recognition_score': .81}, ids)
    assert not _money_group_line({'id': 'x', 'text': '수업료', 'recognition_score': .81}, ids)


def test_upload_scope_keeps_the_amount_group_whole(monkeypatch):
    monkeypatch.setattr(settings, 'review_auto_masked_text', True)
    b = bundle()
    target = {'kind': 'document', 'document_id': 'synthetic', 'extraction_run_id': 'run'}
    policy = type('P', (), {'model_dump': lambda self, **_: {'program_code': 'TUITION', 'policy_version': 'v',
                                                            'policy_sha256': '0' * 64}})()
    ctx = UploadContexts().bind_source(None).resolve('payment_status', target, policy, b, 's')
    assert {f'g{i}' for i in range(12)} <= selected(ctx)


def test_a_line_outside_the_scope_still_keeps_the_whole_group_out():
    """기존 설계 유지: 묶음 줄이 하나라도 범위 밖이면(값 줄일 수 있음) 묶음을 잘라 보내지 않는다."""
    b = bundle()
    ids = [e['id'] for e in b['extraction']['evidence'] if e['id'] != 'g0']
    ctx = build_text_context('payment_status', b, approval(b, ids))
    assert not ({f'g{i}' for i in range(1, 12)} & selected(ctx))



def test_person_names_are_not_fee_names():
    """#186: '…대'·'…금'으로 끝나는 미등록 이름은 비용명 꼴이어도 저점수 예외로 들어가지 않는다."""
    ids = {'g0'}
    for name in ('김영대', '이정금', '박지료', '최선비', '가상계'):
        assert not _money_group_line({'id': 'g0', 'text': name, 'recognition_score': .81}, ids), name
    for fee in ('수업료', '학생회비', '건강공제회비', '고연전필승기금', '합계', '장학금'):
        assert _money_group_line({'id': 'g0', 'text': fee, 'recognition_score': .81}, ids), fee


def test_unregistered_name_in_the_amount_group_keeps_the_group_out(monkeypatch):
    """#186: 금액 묶음에 미등록 이름 줄(저점수)이 섞이면 그 줄은 범위 밖이고, 묶음을 잘라 보내지 않으므로
    이름이 Jev 입력에 들어가지 않는다."""
    monkeypatch.setattr(settings, 'review_auto_masked_text', True)
    b = bundle(peer_text='김영대', peer_score=.81)
    target = {'kind': 'document', 'document_id': 'synthetic', 'extraction_run_id': 'run'}
    policy = type('P', (), {'model_dump': lambda self, **_: {'program_code': 'TUITION', 'policy_version': 'v',
                                                            'policy_sha256': '0' * 64}})()
    ctx = UploadContexts().bind_source(None).resolve('payment_status', target, policy, b, 's')
    assert 'g0' not in selected(ctx)
    assert not any('김영대' in r.get('text', '') for r in ctx.get('evidence_refs', []))
