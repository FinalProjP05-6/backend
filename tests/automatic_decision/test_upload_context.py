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


def test_new_document_needs_no_context_file_and_preserves_amount(policy,data):
    b,target=prepare(data);sdk=SDK();ctx=UploadContexts().bind_source(None)
    out=execute(policy,data,client(sdk),contexts=ctx)
    assert {'document_kind','school_official','term_regular','payment_status'}<={next(iter(k['questions'])) for k in sdk.calls}
    assert finish(policy,data,out).amount==3_000_000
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
        e.update(image_width=800,image_height=500,bbox=[100,300,500,340])
        if e['id'] in name_refs:e['bbox']=[100,310,300,325]
    ctx=UploadContexts().bind_source(key)
    r=ctx.resolve('readability',target,policy.ref,b,'submission')
    assert r['image_base64'] and ctx.audit['images']['readability']['redactions']
    import base64,io
    image=Image.open(io.BytesIO(base64.b64decode(r['image_base64'])))
    assert image.getpixel((image.width//2,image.height//2))==(255,255,255)
    assert hashlib.sha256(path.read_bytes()).hexdigest()==digest
    # Missing coordinates on a sensitive row makes image input unavailable.
    for e in x['evidence']:
        if e['id'] in name_refs:e.pop('bbox',None)
    assert ctx.resolve('readability',target,policy.ref,b,'submission')=={}


def test_setup_selects_upload_preparer_when_no_json_is_supplied(policy,tmp_path):
    p=tmp_path/'runtime.json';p.write_text(json.dumps(policy.definition.model_dump(mode='json')))
    setup=load_setup(p,None)
    assert isinstance(setup.contexts,UploadContexts)
    assert set(setup.observation_ids)=={'doc_seal','readability'}
