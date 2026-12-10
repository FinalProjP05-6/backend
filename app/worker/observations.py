"""Run version-bound technical observations without passing them into calculate()."""
import hashlib
import time
from pydantic import ValidationError
from app.rule_engine.decision_adapter import adapt_condition_decision, DecisionInputError
from app.worker.decision_flow import Decisions, DecisionRetry, stored_request
from app.worker.jev_confidence import confidence_record


def execute_observations(*, condition_ids, initial, checked, policy, bundle, client, contexts,
                         run_id,result_id,attempt_count,max_attempts):
    out=Decisions();rules=[r.to_decision_rule() for r in checked.results]
    for cid in condition_ids:
        if cid == 'doc_seal':
            continue  # Permanently retired; no material preparation or SDK call.
        if cid not in {'readability'}:raise ValueError('Unsupported technical observation')
        for document in initial.documents:
            target={'kind':'document',**document.model_dump()}
            ctx=contexts.resolve(cid,target,policy.ref,bundle,initial.submission_id) if contexts else {}
            rid='observation-'+hashlib.sha256(f'{run_id}:{cid}:{document.document_id}'.encode()).hexdigest()
            request={'schema_version':'decision-common-request-v2-draft','request_id':rid,'condition_id':cid,
                'target':target,'documents':[bundle],'policy_version':policy.ref.policy_version,'rule_results':rules,'context':ctx}
            fallback={'schema_version':'decision-common-result-v2-draft','request_id':rid,'condition_id':cid,
                'target':target,'policy_version':policy.ref.policy_version,'rule_results':rules,
                'execution_status':'skipped','condition_status':'needs_review','judgment':{'value':None,'treatment':None},
                'model_result':None,'origin':'be_input_gate','reasons':['TECHNICAL_IMAGE_INPUT_NOT_READY'],'error':None}
            if any(r.status=='fail' for r in checked.results):fallback['reasons']=['INITIAL_CHECK_FAILED']
            elif bundle['review'].get('followup',{}).get('action')=='reject_and_request_reupload':fallback['reasons']=['DOCUMENT_REUPLOAD_REQUIRED']
            response=fallback
            if (ctx.get('image_base64') and not any(r.status=='fail' for r in checked.results)
                    and bundle['review'].get('followup',{}).get('action')!='reject_and_request_reupload'):
                started=time.perf_counter()
                try:response=client.observe(request,policy=policy)
                except ValidationError:response=None
                finally:out.seconds+=time.perf_counter()-started
            try:
                value=adapt_condition_decision(response,request_id=rid,condition_id=cid,policy=policy.ref,
                    target=target,rule_results=rules,submission_id=initial.submission_id)
            except DecisionInputError:
                response={**fallback,'execution_status':'failed','condition_status':'error',
                    'error':{'code':'DECISION_RESPONSE_MISMATCH','retryable':False}}
                value=adapt_condition_decision(response,request_id=rid,condition_id=cid,policy=policy.ref,
                    target=target,rule_results=rules,submission_id=initial.submission_id)
            if response.get('execution_status')=='failed':
                if client.is_retryable(response) and attempt_count<max_attempts:raise DecisionRetry()
                out.errors.append({'condition_id':cid,'code':response.get('error',{}).get('code','DECISION_FAILED')})
            out.requests.append(stored_request(request,result_id))
            out.responses.append(response)
            out.execution.append({'condition_id':cid,'target':target,'execution_status':value.execution_status,
                'purpose':'technical_observation_not_calculation',
                **confidence_record(response,condition_id=cid,policy_version=policy.ref.policy_version,
                    execution_status=value.execution_status)})
    return out
