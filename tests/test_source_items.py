"""Separate item projection must survive the actual extract save boundary."""
import copy
from sqlalchemy import select

from app.db import SessionLocal
from app.jobs.postgres import PostgresJobQueue
from app.models import ExtractionResult
from app.worker.extract import run_once
from app.worker.extract_mock import MockExtractor


def projection(ex):
    return {'schema_version':'document-items-v1-draft', 'document_id':ex['document_id'],
        'source_sha256':ex['source_sha256'], 'items':[], 'calculations':[],
        'evidence':copy.deepcopy(ex['evidence']), 'diagnostics':[], 'notice':'synthetic'}


class WithItems(MockExtractor):
    version='synthetic-items-v1'
    def __init__(self):
        super().__init__(sleep=lambda _:None)
    def extract(self, path, **ids):
        result=super().extract(path, **ids)
        result['item_result']=projection(result['extraction'])
        self.result=copy.deepcopy(result)
        return result


def test_item_projection_is_saved_without_changing_originals(client, upload):
    up=upload(); producer=WithItems()
    assert run_once(PostgresJobQueue(), producer)
    with SessionLocal() as s:
        row=s.scalar(select(ExtractionResult))
        assert row.item_result == producer.result['item_result']
        assert row.extraction == producer.result['extraction']
        assert row.review == producer.result['review']
    response=client.get(f"/claims/{up['claim_id']}/documents/{up['document_id']}/items")
    assert response.status_code==200
    assert response.json()['item_result']==producer.result['item_result']


def observed_bundle():
    """Synthetic evidence only; neutral label/amount test seam, no production guess."""
    ex={'document_id':'1','extraction_run_id':'run-1','source_sha256':'0'*64,
        'document_type':'tuition_receipt','pages':[{'page':1,'width':600,'height':800}],
        'evidence':[{'id':'label','page':1,'bbox':[20,50,90,70],'text':'수업료'},
                    {'id':'amount','page':1,'bbox':[120,50,190,70],'text':'0원'}],
        'tables':[]}
    item={'item_id':'item-1','page':1,'row_id':'amount','raw_label':'수업료',
        'raw_amount':'0원','normalized_amount':0,'unit':'KRW','amount_role':'cost',
        'kind':'detail','origin':'observed','status':'extracted','amount_status':'extracted',
        'role_status':'extracted','period':{'payment_month':None,'academic_year':None,'semester':None,'source':'unknown','evidence_refs':[]},
        'canonical_label':'수업료','category':'tuition','method':'same_row','reason':'',
        'amount_state':'zero','zone':None,'breakdown_status':'not_applicable','aggregation':'not_automatically_summed',
        'evidence_refs':['label','amount'],'label_evidence_refs':['label'],
        'value_evidence_refs':['amount']}
    view=projection(ex);view['items']=[item]
    return ex,view


def test_zero_and_review_candidates_are_preserved_and_never_new_j5_targets():
    from app.worker.source_items import validate_item_result,j5_alignment
    ex,view=observed_bundle();before=copy.deepcopy(view)
    assert validate_item_result(ex,view)
    assert j5_alignment(ex,view)['items'][0]['code']=='CONTRACT_PENDING'
    assert view==before and view['items'][0]['normalized_amount']==0
    view['items'][0].update(status='needs_review',role_status='needs_review')
    assert validate_item_result(ex,view)
    assert j5_alignment(ex,view)['items'][0]['code']=='SOURCE_REVIEW_REQUIRED'


import pytest


@pytest.mark.parametrize('change',[
    lambda ex,v:v.update(source_sha256='1'*64),
    lambda ex,v:v.update(document_id='other'),
    lambda ex,v:v['items'][0].update(value_evidence_refs=['absent']),
    lambda ex,v:v['items'][0].update(page=2),
    lambda ex,v:v['items'][0].update(normalized_amount=True),
    lambda ex,v:v['items'].append(copy.deepcopy(v['items'][0])),
    lambda ex,v:v['items'][0].update(origin='calculated'),
    lambda ex,v:v['items'][0].update(role_status='needs_review'),
    lambda ex,v:v['items'][0].update(normalized_amount=None),
    lambda ex,v:v['evidence'][0].update(bbox=[0,0,float('nan'),20]),
])
def test_invalid_sidecar_is_not_consumed(change):
    from app.worker.source_items import validate_item_result
    ex,view=observed_bundle();change(ex,view)
    assert not validate_item_result(ex,view)


@pytest.mark.parametrize('kind,role,status,value,code',[
    ('total','paid','extracted',0,'AGGREGATE_EXCLUDED'),
    ('subtotal','paid','extracted',0,'AGGREGATE_EXCLUDED'),
    ('detail','tax_burden','extracted',0,'NON_EXPENSE_ROLE'),
    ('detail','direct_grant','extracted',0,'NON_EXPENSE_ROLE'),
    ('detail','reduction','extracted',0,'NON_EXPENSE_ROLE'),
    ('detail','cost','not_found',None,'AMOUNT_UNAVAILABLE'),
    ('detail','cost','unreadable',None,'AMOUNT_UNREADABLE'),
    ('detail','cost','conflict',0,'SOURCE_REVIEW_REQUIRED'),
])
def test_aggregates_roles_and_missing_states_do_not_leak_to_j5(kind,role,status,value,code):
    from app.worker.source_items import j5_alignment
    ex,view=observed_bundle();i=view['items'][0]
    i.update(kind=kind,amount_role=role,status=status,normalized_amount=value)
    diag=j5_alignment(ex,view)['items'][0]
    assert diag['code']==code and not diag['new_j5_target'] and not diag['calculation_eligible']


def test_numeric_equality_does_not_prove_legacy_correspondence():
    from app.worker.source_items import j5_alignment
    ex,v=observed_bundle()
    row={'id':'legacy','kind':'detail','page':1,'raw_label':'수업료',
         'payment_month':'2026-08','evidence_refs':['label','amount'],
         'cells':{'item_amount':{'normalized_value':0,'evidence_refs':['amount']}}}
    ex['tables']=[row]
    assert j5_alignment(ex,v)['items'][0]['code']=='CONTRACT_PENDING'
    v['items'][0]['row_id']='legacy'
    ex['evidence'].append({'id':'month','page':1,'bbox':[20,20,110,40],'text':'2026/08'})
    row['evidence_refs'].append('month')
    v['evidence']=copy.deepcopy(ex['evidence'])
    v['items'][0]['period'].update(payment_month='2026-08',academic_year=2026,semester=2,source='derived_from_row_month',evidence_refs=['month'])
    assert j5_alignment(ex,v)['items'][0]['code']=='LEGACY_TARGET_CORRESPONDENCE'
    row['payment_month']='2026-02'
    assert j5_alignment(ex,v)['items'][0]['code']=='CONTRACT_PENDING'


def test_reuse_copies_the_original_projection_and_run_binding(client,upload):
    producer=WithItems();one=upload();run_once(PostgresJobQueue(),producer)
    second=upload()
    class ReuseOnly:
        version=producer.version
        def extract(self,*a,**kw):raise AssertionError('must reuse')
    run_once(PostgresJobQueue(),ReuseOnly())
    body=client.get(f"/claims/{second['claim_id']}/documents/{second['document_id']}/items").json()
    assert body['item_result']==producer.result['item_result']
    assert body['document_id']==str(one['document_id']) # producer identity is intentionally retained
    assert body['extraction_run_id']==producer.result['extraction']['extraction_run_id']


def test_old_rows_return_explicit_unavailability_and_employee_cannot_read(client,upload,monkeypatch):
    from app.config import settings
    up=upload();run_once(PostgresJobQueue(),MockExtractor(sleep=lambda _:None))
    url=f"/claims/{up['claim_id']}/documents/{up['document_id']}/items"
    data=client.get(url).json()
    assert data['item_result'] is None and data['reason']=='NO_SAVED_ITEM_PROJECTION'
    monkeypatch.setattr(settings,'demo_role_check',True)
    assert client.get(url,headers={'X-Demo-Role':'employee','X-Demo-User':'emp-1'}).status_code==403
    assert client.get(url,headers={'X-Demo-Role':'hr'}).status_code==200
    assert client.get(url.replace(f"/documents/{up['document_id']}",'/documents/999'),headers={'X-Demo-Role':'hr'}).status_code==404


def test_foreign_sidecar_fails_without_altering_or_logging_text(upload,caplog):
    from app.models import Job
    class Invalid(WithItems):
        def extract(self,path,**ids):
            result=super().extract(path,**ids)
            result['item_result']['source_sha256']='x'*64
            result['item_result']['notice']='PRIVATE-SOURCE-CONTENT'
            return result
    up=upload();run_once(PostgresJobQueue(),Invalid())
    with SessionLocal() as s:
        job=s.get(Job,up['job_id'])
        assert job.last_error_code=='UNEXPECTED_RESULT'
        assert s.scalar(select(ExtractionResult)) is None
    assert 'PRIVATE-SOURCE-CONTENT' not in caplog.text


def test_hr_sidecar_does_not_change_rule_inputs_or_bundle_hash():
    from app.worker.bundle import bundle_sha256
    from app.worker.review_inputs import build_inputs
    from pathlib import Path
    import json
    data=json.loads((Path(__file__).parents[1]/'app/worker/mock_data/integrated_receipt.json').read_text())
    ex,rv=data['extraction'],data['review'];frozen=copy.deepcopy(data)
    before=build_inputs(ex,rv,input_keys=(),fixture=None)
    digest=bundle_sha256(ex,rv)
    data['item_result']=projection(ex)
    after=build_inputs(ex,rv,input_keys=(),fixture=None)
    assert before==after and digest==bundle_sha256(ex,rv)
    assert ex==frozen['extraction'] and rv==frozen['review']
