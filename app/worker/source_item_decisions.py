"""Classify stored source costs without adding them to net-paid calculation."""
import copy
import hashlib
import time
from app.rule_engine.runtime import select_plan
from app.worker.source_items import validate_item_result
from app.worker.decision_flow import Decisions, stored_request
from app.config import settings


def execute_source_item_decisions(*, view, bundle, client, policy, initial, checked,
                                 contexts, run_id, result_id, attempt_count, max_attempts,
                                 legacy_responses=()):
    out = Decisions()
    if view is None:
        out.execution.append({'condition_id':'item_class','execution_status':'skipped',
                              'reason':'NO_SAVED_ITEM_PROJECTION','purpose':'classification_only'})
        return out
    if not validate_item_result(bundle['extraction'], view):
        out.errors.append({'condition_id':'item_class','code':'SOURCE_ITEM_PROJECTION_INVALID'})
        return out
    try:
        from document_ai.j5_item_links import verify_j5_items
        projection = verify_j5_items(bundle['extraction'], view)
        view = projection['item_result']
    except (ImportError, ValueError, KeyError, TypeError):
        out.errors.append({'condition_id':'item_class','code':'SOURCE_ITEM_VERIFIER_UNAVAILABLE'})
        return out
    if not validate_item_result(bundle['extraction'], view):
        out.errors.append({'condition_id':'item_class','code':'SOURCE_ITEM_PROJECTION_INVALID'})
        return out
    plan, _ = select_plan(policy.definition, initial.facts)
    if plan is None or plan.classification_condition_id != 'item_class':
        out.execution.append({'condition_id':'item_class','execution_status':'skipped','reason':'CLASSIFICATION_PLAN_UNRESOLVED'})
        return out
    x = bundle['extraction']; rules = [r.to_decision_rule() for r in checked.results]
    rows = {r['id']:r for r in x.get('tables', [])}
    called_refs = set()
    for result in legacy_responses:
        if (isinstance(result, dict) and result.get('condition_id') == 'item_class'
                and result.get('execution_status') == 'completed'):
            row = rows.get(result.get('target', {}).get('item_id'), {})
            for cell in row.get('cells', {}).values():
                called_refs.update(cell.get('evidence_refs', []))
    for item in view['items']:
        if item['kind'] != 'detail' or item['amount_role'] != 'cost':
            continue
        target = {'kind':'source_item','document_id':x['document_id'],
                  'extraction_run_id':x['extraction_run_id'],'item_id':item['item_id']}
        rid = 'source-item-' + hashlib.sha256(f'{run_id}:{item["item_id"]}'.encode()).hexdigest()
        approval = contexts.resolve('item_class',target,policy.ref,bundle,initial.submission_id) if contexts else {}
        refs = set(item['evidence_refs'] + item['period']['evidence_refs'])
        reviewed = ((approval.get('external_text_reviewed') is True or approval.get('text_origin') == 'auto_masked')
                    and refs <= set(approval.get('approved_evidence_ids', [])))
        context = {'item_result':view,'external_text_reviewed':reviewed and approval.get('external_text_reviewed') is True,
                   'text_origin':approval.get('text_origin') if reviewed else None}
        request = {'schema_version':'decision-common-request-v3-draft','request_id':rid,'condition_id':'item_class',
                   'target':target,'documents':[bundle],'policy_version':policy.ref.policy_version,
                   'rule_results':rules,'context':context}
        response = {'schema_version':'decision-common-result-v3-draft','request_id':rid,'condition_id':'item_class',
                    'target':target,'policy_version':policy.ref.policy_version,'rule_results':rules,
                    'execution_status':'skipped','condition_status':'needs_review','judgment':{'value':None,'treatment':None},
                    'model_result':None,'error':None,'reasons':[],'document_evidence_refs':[]}
        attempts = []
        reason = None
        if any(r.status == 'fail' for r in checked.results): reason = 'INITIAL_CHECK_FAILED'
        elif bundle['review'].get('followup',{}).get('action') == 'reject_and_request_reupload': reason = 'DOCUMENT_REUPLOAD_REQUIRED'
        elif set(item['value_evidence_refs']) & called_refs: reason = 'LEGACY_ITEM_ALREADY_CALLED'
        elif any(item.get(k) != 'extracted' for k in ('status','amount_status','role_status')): reason = 'SOURCE_ITEM_REVIEW_REQUIRED'
        elif item.get('normalized_amount') == 0: reason = 'ZERO_COST_NOT_SENT'
        elif not reviewed: reason = 'SOURCE_TEXT_REVIEW_REQUIRED'
        if reason:
            response['reasons'] = [reason]
        else:
            for retry_index in range(max(1, max_attempts - attempt_count + 1)):
                started = time.perf_counter()
                try:
                    response = client.decide(copy.deepcopy(request),policy=policy,plan=plan)
                    from decision_ai import CommonDecisionResult
                    parsed = CommonDecisionResult.model_validate(response)
                    if (parsed.request_id != rid or parsed.condition_id != 'item_class'
                            or parsed.target.model_dump() != target or parsed.policy_version != policy.ref.policy_version
                            or parsed.rule_results != checked_rule_models(rules)):
                        raise ValueError('response_binding')
                    if any(ref.document_id != x['document_id'] or ref.extraction_run_id != x['extraction_run_id']
                           or ref.evidence_id not in refs for ref in parsed.document_evidence_refs):
                        raise ValueError('response_evidence')
                    if parsed.condition_status == 'classified' and not parsed.document_evidence_refs:
                        raise ValueError('response_evidence_missing')
                except (ValueError, TypeError, KeyError, ImportError):
                    response = {**request,'schema_version':'decision-common-result-v3-draft',
                        'execution_status':'failed','condition_status':'error','judgment':{'value':None,'treatment':None},
                        'model_result':None,'error':{'code':'SOURCE_ITEM_RESPONSE_INVALID','retryable':False},
                        'reasons':['SOURCE_ITEM_RESPONSE_INVALID']}
                    response.pop('documents',None);response.pop('context',None)
                finally:
                    out.seconds += time.perf_counter() - started
                attempts.append({'attempt': attempt_count + retry_index,
                    'execution_status': response.get('execution_status'),
                    'error_code': (response.get('error') or {}).get('code')})
                if response.get('execution_status') != 'failed' or not client.is_retryable(response):
                    break
                if attempt_count + retry_index >= max_attempts:
                    break
                time.sleep(min(settings.job_retry_cap_seconds,
                    settings.job_retry_base_seconds * 2 ** (attempt_count + retry_index - 1)))
        if response.get('execution_status') == 'failed':
            out.errors.append({'condition_id':'item_class','target':target,
                               'code':(response.get('error') or {}).get('code','DECISION_FAILED')})
        out.requests.append(stored_request(request,result_id))
        out.responses.append(response)
        out.execution.append({'condition_id':'item_class','target':target,'execution_status':response['execution_status'],
                              'projection_version':projection['j5_projection_version'],
                              'purpose':'classification_only','calculation_eligible':False,'attempts':attempts})
    return out


def checked_rule_models(rules):
    from decision_ai.models import RuleResult
    return [RuleResult.model_validate(r) for r in rules]
