"""Decision reviewer regressions: period/label identity and the documented transport contract."""
import copy
import pytest

from app.worker.source_items import validate_item_result,j5_alignment
from tests.test_source_items import observed_bundle


def matched_bundle():
    ex,view=observed_bundle();item=view['items'][0]
    item.update(category='tuition',canonical_label='수업료',method='existing_public_table_cell',reason='',
        amount_state='zero',breakdown_status='not_applicable',aggregation='not_automatically_summed',zone=None)
    ex['evidence'] += [
        {'id':'term','page':1,'bbox':[20,20,180,40],'text':'2026학년도 2학기'},
        {'id':'grant-label','page':1,'bbox':[20,100,90,120],'text':'장학금'},
    ]
    ex['fields']={key:{'normalized_value':value,'status':'extracted','evidence_refs':['term']}
                  for key,value in [('academic_year',2026),('semester',2)]}
    item['period'].update(payment_month=None,academic_year=2026,semester=2,source='document_term',evidence_refs=['term'])
    ex['tables']=[{'id':item['row_id'],'kind':'detail','page':1,'raw_label':'수업료',
        'payment_month':None,'evidence_refs':['label','amount','term'],
        'cells':{'item_amount':{'normalized_value':0,'evidence_refs':['amount']}}}]
    view['evidence']=copy.deepcopy(ex['evidence'])
    return ex,view


def test_changed_semester_cannot_be_a_legacy_correspondence():
    ex,v=matched_bundle();assert validate_item_result(ex,v)
    assert j5_alignment(ex,v)['items'][0]['code']=='LEGACY_TARGET_CORRESPONDENCE'
    v['items'][0]['period']['semester']=1
    assert validate_item_result(ex,v) # shape is legal; correspondence is not
    assert j5_alignment(ex,v)['items'][0]['code']=='CONTRACT_PENDING'


def test_foreign_label_refs_cannot_be_a_legacy_correspondence():
    ex,v=matched_bundle();assert validate_item_result(ex,v)
    v['items'][0]['label_evidence_refs']=['grant-label']
    v['items'][0]['evidence_refs']+=['grant-label']
    assert validate_item_result(ex,v)
    assert j5_alignment(ex,v)['items'][0]['code']=='CONTRACT_PENDING'


@pytest.mark.parametrize('key',['amount_state','category','canonical_label','method','reason',
    'raw_amount','zone','breakdown_status','aggregation'])
def test_documented_required_keys_cannot_be_missing(key):
    ex,v=matched_bundle();del v['items'][0][key]
    assert not validate_item_result(ex,v)


def test_foreign_period_refs_do_not_prove_document_term():
    ex,v=matched_bundle();item=v['items'][0]
    item['period']['evidence_refs']=['amount']
    assert validate_item_result(ex,v)
    assert j5_alignment(ex,v)['items'][0]['code']=='CONTRACT_PENDING'


@pytest.mark.parametrize('key,value',[
    ('category',[]),('category','unsupported'),('canonical_label',123),('raw_amount',0),
    ('reason',None),('method',''),('amount_state','unknown'),('zone',{}),
    ('breakdown_status','complete'),('aggregation','sum'),
])
def test_required_types_and_enums_are_enforced(key,value):
    ex,v=matched_bundle();v['items'][0][key]=value
    assert not validate_item_result(ex,v)


@pytest.mark.parametrize('key,value',[('academic_year',True),('semester',3),('payment_month','2026-13'),
    ('source','made_up'),('evidence_refs',['absent'])])
def test_period_shape_is_enforced(key,value):
    ex,v=matched_bundle();v['items'][0]['period'][key]=value
    assert not validate_item_result(ex,v)


@pytest.mark.parametrize('key',['schema_version','document_id','source_sha256','items','calculations','evidence','diagnostics','notice'])
def test_required_envelope_key_cannot_be_missing(key):
    ex,v=matched_bundle();del v[key]
    assert not validate_item_result(ex,v)


@pytest.mark.parametrize('key,value',[('academic_year',2025),('semester',None),('payment_month','2026-02')])
def test_observed_document_period_must_match_all_available_components(key,value):
    ex,v=matched_bundle();v['items'][0]['period'][key]=value
    assert validate_item_result(ex,v)
    assert j5_alignment(ex,v)['items'][0]['code']=='CONTRACT_PENDING'


def split_period_bundle():
    ex,v=matched_bundle()
    refs=[]
    for key,value,text in [('academic_year',2026,'2026학년도'),
                           ('semester',2,'2학기'),('payment_month','2026-08','2026/08')]:
        ref='period-'+key;refs.append(ref)
        ex['evidence'].append({'id':ref,'page':1,'bbox':[20,150,180,170],'text':text})
        ex['fields'][key]={'normalized_value':value,'status':'extracted','evidence_refs':[ref]}
        v['items'][0]['period'][key]=value
    v['evidence']=copy.deepcopy(ex['evidence'])
    v['items'][0]['period']['evidence_refs']=refs
    return ex,v


@pytest.mark.parametrize('missing',['academic_year','semester','payment_month'])
def test_each_document_period_component_needs_its_complete_evidence(missing):
    ex,v=split_period_bundle()
    assert validate_item_result(ex,v)
    assert j5_alignment(ex,v)['items'][0]['code']=='LEGACY_TARGET_CORRESPONDENCE'
    v['items'][0]['period']['evidence_refs'].remove('period-'+missing)
    assert validate_item_result(ex,v)  # legal transport; incomplete correspondence proof
    assert j5_alignment(ex,v)['items'][0]['code']=='CONTRACT_PENDING'


def test_missing_original_semester_proof_cannot_be_borrowed_from_year():
    ex,v=split_period_bundle()
    ex['fields']['semester']['evidence_refs']=[]
    v['items'][0]['period']['evidence_refs'].remove('period-semester')
    assert validate_item_result(ex,v)
    assert j5_alignment(ex,v)['items'][0]['code']=='CONTRACT_PENDING'
