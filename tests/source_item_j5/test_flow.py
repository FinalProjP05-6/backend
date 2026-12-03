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
    def resolve(self,*args):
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
