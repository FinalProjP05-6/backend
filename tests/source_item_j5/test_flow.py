import copy
import json
from pathlib import Path
from app.worker.source_item_decisions import execute_source_item_decisions
from tests.decision_flow.test_real_pipeline import client, SDK


def projection(data):
    raw=json.loads((Path(__file__).parents[1]/'fixtures/source_item_request.json').read_text())
    bundle=copy.deepcopy(data[0]);identity=data[1].document.model_dump();x=raw['documents'][0]
    x.update(identity)
    for e in x['evidence']:e['document_id']=identity['document_id']
    bundle['extraction']=x
    bundle['review'].update(identity,source_sha256=x['source_sha256'],fields={})
    view=raw['context']['item_result'];view['document_id']=identity['document_id'];view['evidence']=copy.deepcopy(x['evidence'])
    return bundle,view


class Contexts:
    def __init__(self,reviewed=True):self.reviewed=reviewed
    def resolve(self,*args,**kwargs):
        return dict(external_text_reviewed=self.reviewed,text_origin='synthetic',approved_evidence_ids=['term','fee','value'])


def execute(policy,data,*,reviewed=True,mutation=None,legacy=()):
    bundle,view=projection(data)
    if mutation:mutation(view)
    sdk=SDK()
    out=execute_source_item_decisions(view=view,bundle=bundle,client=client(sdk),policy=policy,
        initial=data[2],checked=data[3],contexts=Contexts(reviewed),run_id='offline',result_id=1,
        attempt_count=1,max_attempts=1,legacy_responses=legacy)
    return out,sdk


def test_real_decision_fixed_sdk_does_not_add_calculation_rows(policy,data):
    out,sdk=execute(policy,data)
    assert len(sdk.calls)==1, (out.responses,out.errors)
    assert out.responses[0]['condition_status']=='classified'
    assert out.responses[0]['target']['kind']=='source_item'
    assert out.items==[] and out.conditions==[] and out.errors==[]
    assert 'item_result' not in out.requests[0]['context']
    assert out.requests[0]['context']['item_projection_sha256']
    assert out.execution[0]['calculation_eligible'] is False


def test_missing_approval_does_not_call(policy,data):
    out,sdk=execute(policy,data,reviewed=False)
    assert sdk.calls==[] and out.responses[0]['execution_status']=='skipped'
    assert out.responses[0]['reasons']==['SOURCE_TEXT_REVIEW_REQUIRED']


def test_bad_source_identity_does_not_call(policy,data):
    out,sdk=execute(policy,data,mutation=lambda v:v.update(source_sha256='b'*64))
    assert sdk.calls==[] and out.errors[0]['code']=='SOURCE_ITEM_PROJECTION_INVALID'


def test_review_candidate_stays_review_without_sdk(policy,data):
    def uncertain(v):v['items'][0].update(status='conflict',role_status='needs_review')
    out,sdk=execute(policy,data,mutation=uncertain)
    assert sdk.calls==[] and out.responses[0]['reasons']==['SOURCE_ITEM_REVIEW_REQUIRED']


def test_zero_cost_is_preserved_without_spending_a_model_call(policy,data):
    bundle,view=projection(data)
    next(e for e in bundle['extraction']['evidence'] if e['id']=='value')['text']='0'
    view['evidence']=copy.deepcopy(bundle['extraction']['evidence'])
    view['items'][0].update(normalized_amount=0,raw_amount='0',amount_state='zero')
    sdk=SDK()
    out=execute_source_item_decisions(view=view,bundle=bundle,client=client(sdk),policy=policy,
        initial=data[2],checked=data[3],contexts=Contexts(),run_id='zero',result_id=1,
        attempt_count=1,max_attempts=1)
    assert sdk.calls==[] and out.responses[0]['reasons']==['ZERO_COST_NOT_SENT']
    assert view['items'][0]['normalized_amount']==0


def test_retry_does_not_repeat_an_already_classified_source_item(policy,data,monkeypatch):
    bundle,view=projection(data)
    for ref in ('fee','value'):
        e=copy.deepcopy(next(e for e in bundle['extraction']['evidence'] if e['id']==ref))
        e['id']=ref+'-2';e['bbox'][1]+=60;e['bbox'][3]+=60
        bundle['extraction']['evidence'].append(e)
    view['evidence']=copy.deepcopy(bundle['extraction']['evidence'])
    second=copy.deepcopy(view['items'][0]);second.update(item_id='source-fee-2',row_id='value-2',
        evidence_refs=['fee-2','value-2'],label_evidence_refs=['fee-2'],value_evidence_refs=['value-2'])
    view['items'].append(second)
    class Both(Contexts):
        def resolve(self,*args,**kwargs):
            return super().resolve(*args,**kwargs)|{'approved_evidence_ids':['term','fee','value','fee-2','value-2']}
    consumer=client(SDK());original=consumer.decide;calls=[]
    def decide(request,**kwargs):
        item=request['target']['item_id'];calls.append(item)
        result=original(request,**kwargs)
        if item=='source-fee-2' and calls.count(item)==1:
            result.update(execution_status='failed',condition_status='error',model_result=None,
                judgment={'value':None,'treatment':None},document_evidence_refs=[],
                error={'code':'service_unavailable','retryable':True})
        return result
    consumer.decide=decide
    monkeypatch.setattr('app.worker.source_item_decisions.time.sleep',lambda _:None)
    out=execute_source_item_decisions(view=view,bundle=bundle,client=consumer,policy=policy,
        initial=data[2],checked=data[3],contexts=Both(),run_id='retry-items',result_id=1,
        attempt_count=2,max_attempts=3)
    assert calls==['source-fee','source-fee-2','source-fee-2']
    assert len(out.responses)==2 and out.errors==[]
    assert [len(e['attempts']) for e in out.execution]==[1,2]
