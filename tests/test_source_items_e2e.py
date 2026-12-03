"""Actual generated PDFs → upload → real Document AI → PostgreSQL → real Decision / fixed SDK.

Optional extract dependency. No external API, real identities or source-document fixtures.
Run explicitly with the pinned local document_ai on PYTHONPATH (see docs/source-items-handoff.md).
"""
import copy
import json
import importlib.util
import sys
from types import SimpleNamespace

import pytest
pymupdf=pytest.importorskip('pymupdf')
pytestmark=pytest.mark.skipif(importlib.util.find_spec('document_ai') is None, reason='optional document-ai dependency')
decision_ai=pytest.importorskip('decision_ai')

from app.db import SessionLocal
from app.jobs.postgres import PostgresJobQueue
from app.models import ExtractionResult,ReviewResult
from app.worker import extract,review
from app.worker.decision import DecisionAiClient
from app.worker.review_inputs import build_inputs
from tests.test_review_worker import policy_path, DEMO_FIXTURE
from sqlalchemy import select


@pytest.fixture(autouse=True)
def isolate_optional_extract_imports():
    # Real extract deps are loaded only inside this test; other API tests assert that
    # default/mock startup does not import them. Preserve order independence.
    def selected(key):
        return key == 'document_ai' or key.startswith('document_ai.') or key == 'app.worker.extract_document_ai'
    previous={k:v for k,v in sys.modules.items() if selected(k)}
    yield
    for key in list(sys.modules):
        if selected(key) and key not in previous:
            sys.modules.pop(key,None)
    sys.modules.update(previous)


def pdf(month,gross,reduction):
    with pymupdf.open() as doc:
        p=doc.new_page()
        def text(x,y,t):p.insert_text((x,y),t,fontname='korea',fontsize=8)
        text(25,30,'SYNTHETIC ONLY - NOT AN ISSUED DOCUMENT')
        text(25,60,'학교명: 가상대학교');text(25,80,'학생명: 테스트학생')
        text(25,100,f'발급일: 2026/{month:02d}/25')
        for x,t in [(240,'등록금 총액'),(320,'학비감면'),(400,'직접지급액'),(480,'실제 납입액')]:text(x,180,t)
        text(25,210,f'2026/{month:02d}')
        semester=1 if month<=6 else 2
        text(90,210,f'수업료(2026학년도 {semester}학기)');text(25,250,'계')
        for y in (210,250):
            for x,value in [(240,gross),(320,reduction),(400,0),(480,gross-reduction)]:text(x,y,f'{value:,}')
        return doc.tobytes()


class SDK:
    def __init__(self):self.calls=[]
    def system_one(self,**kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        condition,question=next(iter(kwargs['questions'].items()))
        assert condition=='item_class' # no external model fallback
        selected='수업료'
        answer=SimpleNamespace(choice=selected,confidence=1.0,
            probabilities={key:float(key==selected) for key in question.criteria})
        return SimpleNamespace(model='offline-fixed-sdk',choices={condition:answer})


class NoOCR:
    calls=0
    def read(self,*a,**kw):
        self.calls+=1
        raise AssertionError('native PDF must not run OCR')


@pytest.mark.parametrize('month,gross,reduction',[(8,5000000,1000000),(2,2900000,0)])
def test_real_upload_save_and_j5_handoff(client,upload,policy_path,month,gross,reduction):
    from app.worker.extract_document_ai import DocumentAiExtractor
    class RecordingExtractor(DocumentAiExtractor):
        def extract(self,*a,**kw):
            output=super().extract(*a,**kw)
            self.result=copy.deepcopy(output)
            return output
    producer=RecordingExtractor(model_dir=None,mode='auto',version='ca067a8837536d49989e5316e991a18b657892ec',include_items=True)
    producer._reader=NoOCR()
    up=upload(pdf(month,gross,reduction))
    assert extract.run_once(PostgresJobQueue(),producer)
    with SessionLocal() as s:
        row=s.scalar(select(ExtractionResult))
        assert row is not None, 'real extractor result failed validation/save'
        assert row.item_result==producer.result['item_result']
        assert row.extraction==producer.result['extraction']
        assert row.review==producer.result['review']
        assert row.extraction['document_type']=='tuition_payment_table'
        assert [r['kind'] for r in row.extraction['tables']].count('detail')==1
        assert row.extraction['fields']['paid_amount']['normalized_value']==gross-reduction
        assert row.extraction['fields']['scholarship_direct']['normalized_value']==0
        saved=copy.deepcopy(row.item_result)
        assert len(saved['items'])>1 # all observed columns/aggregates preserved, not all sent to J5
    hr=client.get(f"/claims/{up['claim_id']}/documents/{up['document_id']}/items")
    assert hr.status_code==200 and hr.json()['item_result']==saved
    sdk=SDK();consumer=DecisionAiClient.__new__(DecisionAiClient)
    consumer._lib=decision_ai;consumer._client=decision_ai.JevClient(sdk);consumer.version='fixed-sdk-real-decision'
    setup=review.load_setup(policy_path,DEMO_FIXTURE) # explicit synthetic selector/HR inputs, not production proof
    assert review.run_once(PostgresJobQueue(),setup,consumer)
    with SessionLocal() as s:
        outcome=s.scalar(select(ReviewResult))
        requests=[r for r in outcome.decision_requests if r['condition_id']=='item_class']
        responses=[r for r in outcome.decision_responses if r['condition_id']=='item_class']
        assert len(requests)==len(responses)==len(sdk.calls)==1
        assert responses[0]['execution_status']=='completed'
        assert responses[0]['condition_status']=='classified'
        assert outcome.inputs['money']['paid_amount']['value']['value']==gross-reduction
        # J5 receives gross cost; calculation amount is paid. No relabeling or substitution.
        original=producer.result['extraction']
        target=requests[0]['target']['item_id']
        detail=next(r for r in original['tables'] if r['id']==target)
        assert detail['kind']=='detail' and detail['raw_label'].startswith('수업료')
        assert detail['cells']['gross_education_amount']['normalized_value']==gross
        assert detail['cells']['paid_amount']['normalized_value']==gross-reduction
        assert detail['evidence_refs']
        returned={r['evidence_id'] for r in responses[0]['document_evidence_refs']}
        assert set(detail['evidence_refs']) <= returned
        assert all(r['document_id']==original['document_id'] and
                   r['extraction_run_id']==original['extraction_run_id']
                   for r in responses[0]['document_evidence_refs'])
        before=build_inputs(original,producer.result['review'],input_keys=(),fixture=None)
        assert set(before.rows)=={target}
        reading=client.get(f"/claims/{up['claim_id']}").json()['documents'][0]['reading']
        assert reading['tables']==original['tables'] and 'item_result' not in reading
        assert producer._reader.calls==0
