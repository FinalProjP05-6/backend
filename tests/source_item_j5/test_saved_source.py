"""Synthetic native-PDF -> saved projection -> real Decision/fixed SDK -> HR query."""
import copy
import json
import pytest
pymupdf=pytest.importorskip('pymupdf')
from sqlalchemy import select
from app.db import SessionLocal
from app.models import ExtractionResult,ReviewResult
from app.jobs.postgres import PostgresJobQueue
from app.worker import extract,review
from app.worker.bundle import bundle_sha256
from app.config import settings
from tests.test_review_worker import policy_path,DEMO_FIXTURE
from tests.test_source_items_e2e import pdf,NoOCR,SDK
from tests.decision_flow.test_real_pipeline import client as decision_client


def native_source_pdf():
    """Real producer input whose source cost has no legacy detail row."""
    with pymupdf.open() as document:
        page=document.new_page()
        lines=['SYNTHETIC ONLY - NOT AN ISSUED DOCUMENT','등록금 납부확인서',
            '학교명: 가상대학교','학생명: 테스트학생','2026학년도 2학기','발급일: 2026/08/25']
        for index,text in enumerate(lines):
            page.insert_text((25,30+index*25),text,fontname='korea',fontsize=9)
        page.insert_text((25,220),'수업료',fontname='korea',fontsize=9)
        page.insert_text((240,220),'1,200,000원',fontname='korea',fontsize=9)
        page.insert_text((25,270),'위 금액을 전액 납부하였음을 증명합니다.',fontname='korea',fontsize=9)
        return document.tobytes()


@pytest.mark.parametrize('failure_mode', ['none', 'transient', 'exhausted'])
@pytest.mark.parametrize('producer_mode', ['consumer_fixture', 'native_source'])
def test_saved_projection_with_no_legacy_rows_reaches_sdk_and_hr(client,upload,policy_path,tmp_path,monkeypatch,failure_mode,producer_mode):
    from app.worker.extract_document_ai import DocumentAiExtractor
    class SourceOnlyExtractor(DocumentAiExtractor):
        def extract(self,*args,**kwargs):
            result=super().extract(*args,**kwargs)
            # Consumer fixture: a source-only output, not a production parser change.
            result['extraction']['tables']=[]
            return result
    extractor=DocumentAiExtractor if producer_mode=='native_source' else SourceOnlyExtractor
    producer=extractor(model_dir=None,mode='auto',include_items=True)
    producer._reader=NoOCR()
    up=upload(native_source_pdf() if producer_mode=='native_source' else pdf(8,5000000,1000000))
    assert extract.run_once(PostgresJobQueue(),producer)
    with SessionLocal() as session:
        saved=session.scalar(select(ExtractionResult))
        assert saved is not None
        ex,rev=copy.deepcopy(saved.extraction),copy.deepcopy(saved.review)
        assert ex['tables']==[] and saved.item_result['items']
    approval=dict(target={k:ex[k] for k in ('document_id','extraction_run_id')},
        policy=review.load_setup(policy_path,DEMO_FIXTURE).policy.ref.model_dump(mode='json'),
        bundle_sha256=bundle_sha256(ex,rev),submission_id=f'document-{up["document_id"]}',
        text=dict(evidence_ids=[e['id'] for e in ex['evidence']],text_origin='synthetic',
                  external_text_reviewed=True,readability='readable'),images={})
    context_path=tmp_path/'source-context.json'
    context_path.write_text(json.dumps(dict(schema_version='be-decision-context-v2',records=[],document_approvals=[approval])))
    setup=review.load_setup(policy_path,DEMO_FIXTURE,context_path)
    sdk=SDK();consumer=decision_client(sdk)
    original_decide=consumer.decide
    calls=[]
    def decide(request, **kwargs):
        calls.append(request['request_id'])
        response=original_decide(request, **kwargs)
        if failure_mode=='exhausted' or (failure_mode=='transient' and len(calls)==1):
            response.update(execution_status='failed',condition_status='error',model_result=None,
                judgment={'value':None,'treatment':None},document_evidence_refs=[],
                error={'code':'service_unavailable','retryable':True})
        return response
    consumer.decide=decide
    monkeypatch.setattr('app.worker.source_item_decisions.time.sleep',lambda _:None)
    monkeypatch.setattr(settings,'review_source_item_classification',True)
    assert review.run_once(PostgresJobQueue(),setup,consumer)
    with SessionLocal() as session:
        result=session.scalar(select(ReviewResult))
        source=[r for r in result.decision_responses if r['target']['kind']=='source_item']
        expected='error' if failure_mode=='exhausted' else 'classified'
        assert len(source)==1 and source[0]['condition_status']==expected,source
        if expected=='classified':
            assert source[0]['model_result']['model']=='offline-fixed-sdk'
        assert result.calculation_request['items']==[]
        assert result.calculation_result['amount'] is None
        expected_calls={'none':1,'transient':2,'exhausted':3}[failure_mode]
        assert len(sdk.calls)==len(calls)==expected_calls and producer._reader.calls==0
        assert len(set(calls))==1  # same item/request, no whole-job retry
        execution=next(e for e in result.inputs['decision_execution'] if e.get('purpose')=='classification_only' and e.get('target'))
        assert len(execution['attempts'])==expected_calls
        assert session.scalar(select(ExtractionResult)).extraction==ex
    assert not review.run_once(PostgresJobQueue(),setup,consumer)
    api=client.get(f'/claims/{up["claim_id"]}')
    assert api.status_code==200
    assert api.json()['documents'][0]['policy_check']['items']==[]
    assert api.json()['decisions']==[]  # HR decisions are not model decisions
    source_api=client.get(f'/claims/{up["claim_id"]}/documents/{up["document_id"]}/items')
    assert source_api.status_code==200
    results=source_api.json()['source_item_decisions']
    assert results['status']=='available' and results['calculation_eligible'] is False
    assert results['results']==source
