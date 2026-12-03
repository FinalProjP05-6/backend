import copy,json,hashlib,io
from types import SimpleNamespace
import pytest
from PIL import Image
from app.worker.decision_context import DecisionContexts,DecisionContextError
from app.worker.bundle import bundle_sha256
from app.worker.decision_flow import execute_decisions,stored_request
from app.worker.observations import execute_observations
from tests.decision_flow.test_dispatch import execute,finish
def client(sdk):
    pytest.importorskip('decision_ai')
    from tests.decision_flow.test_real_pipeline import client as build
    return build(sdk)


def approval(policy,data):
    bundle,inputs,*_=data
    return {'target':inputs.document.model_dump(),'policy':policy.ref.model_dump(mode='json'),
        'bundle_sha256':bundle_sha256(bundle['extraction'],bundle['review']),'submission_id':'submission-test',
        'text':{'evidence_ids':[e['id'] for e in bundle['extraction']['evidence']],
            'readability':'readable','text_origin':'synthetic','external_text_reviewed':True},'images':{}}


def contexts(policy,data,tmp_path,change=None):
    a=approval(policy,data)
    if change:change(a)
    p=tmp_path/'approved.json';p.write_text(json.dumps({'schema_version':'be-decision-context-v2',
        'records':[],'document_approvals':[a]},ensure_ascii=False));return DecisionContexts(p)


class SDK:
    def __init__(self):self.calls=[]
    def system_one(self,**kw):
        self.calls.append(kw);cid,q=next(iter(kw['questions'].items()))
        selected={'item_class':'수업료','document_kind':'tuition_receipt','school_official':'university',
            'term_regular':'regular','payment_status':'paid','doc_seal':'no_seal_like_mark'}[cid]
        a=SimpleNamespace(choice=selected,confidence=1.,probabilities={k:float(k==selected) for k in q.criteria})
        return SimpleNamespace(model='fixed-sdk',choices={cid:a})


def test_single_document_approval_builds_each_context_and_reaches_calculation(policy,data,tmp_path):
    ctx=contexts(policy,data,tmp_path);sdk=SDK();result=execute(policy,data,client(sdk),contexts=ctx)
    assert {next(iter(k['questions'])) for k in sdk.calls}=={'document_kind','school_official','term_regular','item_class','payment_status'}
    final=finish(policy,data,result)
    assert final.status=='calculated' and final.amount==3_000_000
    assert all(r['policy_version']==policy.ref.policy_version for r in result.responses)
    assert all(r['condition_id'] not in {'beneficiary_match','resubmit_fit'} for r in result.requests)
    assert next(r for r in result.responses if r['condition_id']=='scholarship_class')['decision_method']=='structured_fields'


def test_multiline_payment_reaches_sdk_with_verified_value_under_be_policy(policy,data,tmp_path):
    b=data[0];x=b['extraction'];refs=[]
    for i in range(26):
        eid=f'linked-amount-{i}';refs.append(eid)
        x['evidence'].append({'id':eid,'document_id':x['document_id'],'page':1,
                              'text':'3,000,000' if i==0 else '금액 근거'})
    for layer in ('extraction','review'):
        b[layer]['fields']['paid_amount']['evidence_refs']=list(refs)
    ctx=contexts(policy,data,tmp_path);sdk=SDK()
    result=execute(policy,data,client(sdk),contexts=ctx)
    payment=next(c for c in sdk.calls if 'payment_status' in c['questions'])
    value=next(f for f in payment['state']['verified_fields'] if f['field']=='paid_amount')
    assert value['value']==3_000_000 and len(value['excerpt_positions'])==26
    assert len(payment['state']['excerpts'])>12
    assert next(r for r in result.responses if r['condition_id']=='payment_status')['execution_status']=='completed'


@pytest.mark.parametrize('change',['unreviewed','wrong-submission','wrong-bundle','wrong-policy','missing-ids'])
def test_approval_cannot_be_reused_for_another_source_or_invented(policy,data,tmp_path,change):
    def mutate(a):
        if change=='unreviewed':a['text']['external_text_reviewed']=False
        if change=='wrong-submission':a['submission_id']='other'
        if change=='wrong-bundle':a['bundle_sha256']='0'*64
        if change=='wrong-policy':a['policy']['policy_sha256']='0'*64
        if change=='missing-ids':a['text']['evidence_ids']=[]
    ctx=contexts(policy,data,tmp_path,mutate);sdk=SDK();result=execute(policy,data,client(sdk),contexts=ctx)
    assert all(next(iter(k['questions']))=='item_class' for k in sdk.calls)
    assert finish(policy,data,result).amount is None


def test_sensitive_unselected_text_and_ocr_spacing(policy,data,tmp_path):
    b=data[0];b['extraction']['evidence'].append({'id':'sensitive','document_id':data[1].document.document_id,
        'page':1,'text':'주민등록번호 1234567890123 납부 완료'})
    e=next(e for e in b['extraction']['evidence'] if e['id']=='auto-title');e['text']='등 록 금 납 부 확 인 서'
    ctx=contexts(policy,data,tmp_path)
    raw=ctx.resolve('document_kind',{'kind':'document',**data[1].document.model_dump()},policy.ref,b,'submission-test')
    assert 'auto-title' in [r['evidence_id'] for r in raw['evidence_refs']]
    assert 'sensitive' not in [r['evidence_id'] for r in raw['evidence_refs']]


def test_image_material_is_prepared_only_from_bound_reviewed_original(policy,data,tmp_path):
    b=data[0];f=tmp_path/'original.png';Image.new('RGB',(800,320),'white').save(f)
    b['extraction']['source_sha256']=hashlib.sha256(f.read_bytes()).hexdigest()
    b['review']['source_sha256']=b['extraction']['source_sha256']
    def modify(a):a['images']={'readability':{'page':1,'render_size':[800,320],'region':[0,0,800,320],
        'evidence_ids':['auto-title'],'image_origin':'synthetic','external_image_reviewed':True,'region_confirmed':True}}
    ctx=contexts(policy,data,tmp_path,modify);target={'kind':'document',**data[1].document.model_dump()}
    raw=ctx.resolve('readability',target,policy.ref,b,'submission-test',source_path=f)
    assert raw['text_region_confirmed'] and raw['image_base64']
    stored=stored_request({'context':raw,'documents':[b]},1)
    assert 'image_base64' not in stored['context'] and stored['context']['image_sha256']==raw['image_sha256']
    f.write_bytes(b'changed')
    assert ctx.resolve('readability',target,policy.ref,b,'submission-test',source_path=f)=={}


def test_observation_results_are_stored_separately_from_calculation(policy,data,tmp_path):
    ctx=contexts(policy,data,tmp_path);sdk=SDK();base=execute(policy,data,client(sdk),contexts=ctx)
    b,inputs,initial,checked,_=data
    obs=execute_observations(condition_ids=('doc_seal','readability'),initial=initial,checked=checked,
        policy=policy,bundle=b,client=client(sdk),contexts=ctx,run_id='run',result_id=1,attempt_count=1,max_attempts=2)
    assert len(obs.responses)==1 and all(r['execution_status']=='skipped' for r in obs.responses)
    assert not obs.conditions
    assert finish(policy,data,base).amount==3_000_000


def test_malformed_or_duplicate_document_approvals_rejected(policy,data,tmp_path):
    a=approval(policy,data);p=tmp_path/'bad.json';p.write_text(json.dumps({'schema_version':'be-decision-context-v2',
        'records':[],'document_approvals':[a,a]}))
    with pytest.raises(DecisionContextError):DecisionContexts(p)


def test_worker_uses_storage_images_and_keeps_observations_out_of_money(policy,data,tmp_path,monkeypatch):
    from app.config import settings
    from app.worker.review import ReviewSetup,_review
    from app.rule_engine.policy_loader import PolicyResolver
    from app.worker.review_inputs import policy_input_keys
    from app.worker.school_review import SchoolReview
    b,inputs,initial,checked,fixture=data
    key='1/synthetic-image';f=settings.upload_dir/key;f.parent.mkdir(parents=True,exist_ok=True)
    Image.new('RGB',(800,320),'white').save(f,format='PNG')
    b['extraction']['source_sha256']=hashlib.sha256(f.read_bytes()).hexdigest()
    b['review']['source_sha256']=b['extraction']['source_sha256']
    a=approval(policy,data);a['submission_id']='document-1'
    for cid in ['doc_seal','readability']:
        a['images'][cid]={'page':1,'render_size':[800,320],'region':[0,0,800,320],
            'evidence_ids':['auto-title'],'image_origin':'synthetic','external_image_reviewed':True,'region_confirmed':True}
    p=tmp_path/'worker-contexts.json';p.write_text(json.dumps({'schema_version':'be-decision-context-v2',
        'records':[],'document_approvals':[a]}));ctx=DecisionContexts(p)
    class ImageSDK(SDK):
        def system_one(self,**kw):
            cid,q=next(iter(kw['questions'].items()))
            if cid=='readability':
                self.calls.append(kw)
                return SimpleNamespace(model='fixed-score',scores={cid:SimpleNamespace(score=3.9,confidence=.9,
                    legend=dict(enumerate(q.criteria)),probabilities={0:0.,1:0.,2:0.,3:.1,4:.9})})
            return super().system_one(**kw)
    sdk=ImageSDK();consumer=client(sdk)
    setup=ReviewSetup(policy,PolicyResolver([policy]),policy_input_keys(policy.definition),fixture,
        school_registry=SchoolReview(),contexts=ctx,observation_ids=('doc_seal','readability'))
    outcome=_review(SimpleNamespace(document_id=1,run_id='automatic-worker',attempt_count=1,max_attempts=2),
        SimpleNamespace(**b,result_id=1,application=None,storage_key=key),setup,consumer)
    assert outcome.calculation_result['status']=='calculated', [(r['condition_id'],r['status'],r['reason']) for r in outcome.calculation_result['condition_results']]
    assert outcome.calculation_result['amount']==3_000_000
    assert 'readability' in {next(iter(k['questions'])) for k in sdk.calls}
    assert 'doc_seal' not in {next(iter(k['questions'])) for k in sdk.calls}
    assert all(d['condition_id'] not in {'doc_seal','readability'} for d in outcome.calculation_request['decisions'])
    assert len(outcome.decision_responses)==7
    assert all('image_base64' not in r['context'] for r in outcome.decision_requests)
    assert sum(r.get('purpose')=='technical_observation_not_calculation' for r in outcome.inputs.record['decision_execution'])==1


def test_real_client_version_fits_database_and_retains_full_provenance(monkeypatch):
    decision_ai=pytest.importorskip("decision_ai")
    from unittest.mock import Mock
    import app.worker.decision as module
    monkeypatch.setattr(module,'_installed_version',lambda:'a'*40)
    monkeypatch.setattr(decision_ai.JevClient,'from_env',lambda:Mock())
    consumer=module.DecisionAiClient()
    assert len(consumer.version)<=64
    assert consumer.provenance['library']=='a'*40
    assert consumer.version.startswith('jev-')


def test_retired_seal_does_not_prepare_even_legacy_reviewed_image(policy,data,tmp_path):
    from unittest.mock import Mock
    from app.worker.decision_material import build_image_context
    ctx=contexts(policy,data,tmp_path)
    target={'kind':'document',**data[1].document.model_dump()}
    assert ctx.resolve('doc_seal',target,policy.ref,data[0],'submission-test')=={}
    path=Mock()
    assert build_image_context('doc_seal',data[0],Mock(),path)=={}
    assert path.mock_calls==[]
