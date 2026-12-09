import copy,hashlib,json
from types import SimpleNamespace
from PIL import Image
from app.config import settings
from app.worker.upload_context import UploadContexts
from app.worker.review import load_setup
from app.rule_engine.policy_loader import load_policy_bytes
from tests.automatic_decision.test_automatic import client,SDK
from tests.decision_flow.test_dispatch import execute,finish


def prepare(data):
    b=data[0]
    for e in b['extraction']['evidence']:e['recognition_score']=.99
    return b,{'kind':'document',**data[1].document.model_dump()}


def test_automatic_preparation_never_grants_outbound_review_by_default(policy,data):
    """REVIEW_AUTO_MASKED_TEXT가 꺼져 있으면 지금처럼 출처 없음·전송 없음(#151)."""
    b,target=prepare(data);sdk=SDK();ctx=UploadContexts().bind_source(None)
    out=execute(policy,data,client(sdk),contexts=ctx)
    assert all(next(iter(k['questions'])) == 'item_class' for k in sdk.calls)
    for request in out.requests:
        if request['condition_id'] in {'document_kind','school_official','term_regular','payment_status'}:
            assert request['context']['external_text_reviewed'] is False
            assert request['context']['text_origin'] is None
    assert ctx.version.endswith('-unreviewed')


def test_automatic_preparation_is_auto_masked_not_human_review(policy,data,monkeypatch):
    """#151: 켜면 자동 발췌를 auto_masked로 표시해 Jev를 부르지만 사람 검토로 표시하지 않는다."""
    monkeypatch.setattr(settings,'review_auto_masked_text',True)
    b,target=prepare(data);sdk=SDK();ctx=UploadContexts().bind_source(None)
    assert ctx.version.endswith('-auto-masked') and UploadContexts().version==ctx.version
    out=execute(policy,data,client(sdk),contexts=ctx)
    text={'document_kind','school_official','term_regular','payment_status'}
    called={next(iter(k['questions'])) for k in sdk.calls}
    assert called & text
    for request in out.requests:
        if request['condition_id'] in text:
            assert request['context']['external_text_reviewed'] is False
            assert request['context']['text_origin']=='auto_masked'
    assert ctx.audit['preparation']=='automatic_preflight_not_human_review'


def test_identity_values_and_rows_are_never_selected(policy,data):
    b,target=prepare(data);x=b['extraction']
    x['fields']['student_name'].update(normalized_value='가상개인',raw_value='가상개인',evidence_refs=['private'])
    x['evidence'].append({'id':'private','document_id':x['document_id'],'page':1,
        'text':'가상개인 등록금 납부확인서','recognition_score':.99})
    ctx=UploadContexts().bind_source(None)
    r=ctx.resolve('document_kind',target,policy.ref,b,'new-submission')
    assert 'private' not in [e['evidence_id'] for e in r['evidence_refs']]
    changed=copy.deepcopy(b);changed['review']['source_sha256']='0'*64
    assert ctx.resolve('document_kind',target,policy.ref,changed,'new-submission')=={}
    assert ctx.resolve('beneficiary_match',target,policy.ref,b,'new-submission')=={}
    assert ctx.resolve('resubmit_fit',target,policy.ref,b,'new-submission')=={}


def test_uncertain_text_does_not_become_readable_input(policy,data):
    b,target=prepare(data)
    for e in b['extraction']['evidence']:e['recognition_score']=.1
    r=UploadContexts().bind_source(None).resolve('document_kind',target,policy.ref,b,'submission')
    assert r['evidence_refs']==[] and r['title']==''


def test_source_crop_masks_identity_rows_without_modifying_upload(policy,data,tmp_path):
    b,target=prepare(data);key='1/auto.png';path=settings.upload_dir/key;path.parent.mkdir(parents=True,exist_ok=True)
    Image.new('RGB',(800,500),'red').save(path)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    for part in ('extraction','review'):b[part]['source_sha256']=digest
    x=b['extraction'];name_refs=set(b['review']['fields']['student_name'].get('evidence_refs',[]))
    for e in x['evidence']:
        e.update(image_width=800,image_height=500,bbox=[100,300,500,340],
                 coordinate_space="rendered_image_px")
        if e['id'] in name_refs:e['bbox']=[100,310,300,325]
    ctx=UploadContexts().bind_source(key)
    r=ctx.resolve('readability',target,policy.ref,b,'submission')
    assert r == {}  # Candidate region is local-only until explicitly reviewed.
    spec = ctx.audit['images']['readability']
    assert spec['redactions']
    assert spec['external_image_reviewed'] is False
    assert spec['region_confirmed'] is False
    assert spec['image_origin'] is None
    assert hashlib.sha256(path.read_bytes()).hexdigest()==digest
    # Missing coordinates on a sensitive row makes image input unavailable.
    for e in x['evidence']:
        if e['id'] in name_refs:e.pop('bbox',None)
    assert ctx.resolve('readability',target,policy.ref,b,'submission')=={}


def test_setup_requires_explicit_opt_in(policy,tmp_path,monkeypatch):
    p=tmp_path/'runtime.json';p.write_text(json.dumps(policy.definition.model_dump(mode='json')))
    monkeypatch.setattr(settings, 'review_automatic_context', False)
    assert load_setup(p, None).contexts is None
    monkeypatch.setattr(settings, 'review_automatic_context', True)
    setup=load_setup(p,None)
    assert isinstance(setup.contexts,UploadContexts)
    assert set(setup.observation_ids)=={'readability'}


def test_reviewed_file_takes_precedence_over_automatic_flag(policy,data,tmp_path,monkeypatch):
    from tests.automatic_decision.test_automatic import approval
    from app.worker.decision_context import DecisionContexts
    p=tmp_path/'runtime.json'
    p.write_text(json.dumps(policy.definition.model_dump(mode='json')))
    context=tmp_path/'reviewed.json'
    context.write_text(json.dumps({'schema_version':'be-decision-context-v2',
        'records':[], 'document_approvals':[approval(policy,data)]}))
    monkeypatch.setattr(settings, 'review_automatic_context', True)
    assert isinstance(load_setup(p,None,context).contexts, DecisionContexts)


def test_source_item_scope_is_auto_masked(policy,data,monkeypatch):
    """#151: J5 원문 비용명도 같은 자동 범위(개인정보 줄 제외)를 auto_masked로 받는다."""
    monkeypatch.setattr(settings,'review_auto_masked_text',True)
    b,target=prepare(data);x=b['extraction']
    x['fields']['student_name'].update(normalized_value='가상개인',raw_value='가상개인',evidence_refs=['private'])
    x['evidence'].append({'id':'private','document_id':x['document_id'],'page':1,
        'text':'가상개인 수업료','recognition_score':.99})
    ctx=UploadContexts().bind_source(None)
    r=ctx.resolve('item_class',target|{'kind':'source_item','item_id':'i1'},policy.ref,b,'new-submission')
    assert r['text_origin']=='auto_masked' and r['external_text_reviewed'] is False
    assert r['approved_evidence_ids'] and 'private' not in r['approved_evidence_ids']
    assert ctx.resolve('item_class',target|{'kind':'row','item_id':'i1'},policy.ref,b,'new-submission')=={}


def test_person_name_fields_and_owner_lists_are_private():
    """#151: 소유자·공동소유자·환자·배우자 등 사람 이름 칸과 그 값이 든 줄은 자동 범위에서 뺀다."""
    from app.worker.upload_context import _is_private_field,_private_evidence
    for name in ('owner_name','vehicle_owner_name','patient_name','spouse_name','guardian_name','payer_name'):
        assert _is_private_field(name),name
    for name in ('school_name','provider_name','raw_name','normalized_name','document_type'):
        assert not _is_private_field(name),name
    ev=lambda i,t:{'id':i,'document_id':'d','page':1,'text':t}
    bundle={'extraction':{'fields':{'owner_name':{'evidence_refs':['label'],'value_evidence_refs':['o1'],
                'raw_value':'가상하나','observed_owners':[{'raw_name':'가상하나','evidence_refs':['o1']},
                                                          {'raw_name':'가상둘','evidence_refs':['o2']}]}},
            'evidence':[ev('label','소유자'),ev('o1','가상하나'),ev('o2','가상둘 외 1명'),
                        ev('again','공동명의 가상둘'),ev('kind','자동차등록증')]},
        'review':{'fields':{}}}
    assert _private_evidence(bundle)=={'label','o1','o2','again'}

