import json
from pathlib import Path
import pytest
from app.rule_engine.policy_compiler import compile_authoring_bytes
from app.rule_engine.policy_loader import parse_policy_yaml
from tests.decision_flow.conftest import data as handoff_data

ROOT=Path(__file__).resolve().parents[2]

@pytest.fixture
def policy():
    p=ROOT/'policies/examples'
    return compile_authoring_bytes((p/'tuition_automatic_authoring.yaml').read_bytes(),
        parse_policy_yaml((p/'tuition_automatic_bindings.yaml').read_bytes()))

@pytest.fixture
def data(policy):
    values=handoff_data.__wrapped__(policy)
    extraction=values[0]['extraction']
    for identity,text in [('auto-title','등록금 납부확인서'),('auto-course','대학교 학사 정규 과정')]:
        extraction['evidence'].append({'id':identity,'document_id':extraction['document_id'],
            'page':1,'bbox':[0,0,100,20],'text':text})
    return values
