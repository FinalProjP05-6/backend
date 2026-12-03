"""Synthetic native-PDF -> saved projection -> real Decision/fixed SDK -> HR query."""
import copy
import json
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


def test_saved_projection_with_no_legacy_rows_reaches_sdk_and_hr(client,upload,policy_path,tmp_path,monkeypatch):
    from app.worker.extract_document_ai import DocumentAiExtractor
    class SourceOnlyExtractor(DocumentAiExtractor):
        def extract(self,*args,**kwargs):
            result=super().extract(*args,**kwargs)
            # Consumer fixture: a source-only output, not a production parser change.
            result['extraction']['tables']=[]
            return result
    producer=SourceOnlyExtractor(model_dir=None,mode='auto',version='synthetic-source-only',include_items=True)
    producer._reader=NoOCR()
    up=upload(pdf(8,5000000,1000000))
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
    monkeypatch.setattr(settings,'review_source_item_classification',True)
    assert review.run_once(PostgresJobQueue(),setup,consumer)
    with SessionLocal() as session:
        result=session.scalar(select(ReviewResult))
        source=[r for r in result.decision_responses if r['target']['kind']=='source_item']
        assert len(source)==1 and source[0]['condition_status']=='classified',source
        assert source[0]['model_result']['model']=='offline-fixed-sdk'
        assert result.calculation_request['items']==[]
        assert result.calculation_result['amount'] is None
        assert len(sdk.calls)==1 and producer._reader.calls==0
        assert session.scalar(select(ExtractionResult)).extraction==ex
    api=client.get(f'/claims/{up["claim_id"]}')
    assert api.status_code==200
    assert 'source_item' in json.dumps(api.json(),ensure_ascii=False)
