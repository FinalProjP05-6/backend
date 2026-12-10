"""review-worker: takes kind=review jobs, runs the Rule Engine and Decision AI on the saved extraction
result, saves review_results.

Order (docs/rule-engine/execution.md "공개 함수와 BE 호출 순서"):
  school registry -> check() -> policy-scoped conditions/rows -> response adapters -> calculate(). Money and policy decisions are the Rule Engine's; this module only wires inputs.
Like extract-worker: short transaction to claim, short read, the work outside any transaction,
then one transaction (complete, lease checked) to save.
"""

import logging
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import corrections, error_codes, policy_store
from app.config import settings
from app.db import SessionLocal
from app.deps import get_job_queue
from app.jobs import kinds
from app.jobs.base import ClaimedJob, JobQueue
from app.application import application_sha256, rule_facts
from app.logging_config import configure_logging
from app.models import Claim, Document, Employee, ExtractionResult, FamilyMember, ReadingCorrection, ReviewResult
from app.rule_engine import calculate, check
from app.rule_engine.be_adapter import to_be_failure
from app.rule_engine.errors import RuleEngineError, describe_policy_error
from app.rule_engine.execution_schemas import CalculationRequestV2
from app.rule_engine.policy_loader import LoadedPolicy, PolicyResolver, load_policy_bytes, load_policy_file
from app.rule_engine.runtime import select_plan
from app.rule_engine.schemas import CheckRequest
from app.worker import job_log
from app.worker.bundle import bundle_sha256, canonical_sha256
from app.worker.upload_context import UploadContexts
from app.worker.decision import DecisionClient, DecisionClientError, make_decision_client
from app.worker.tuition_jev import uses_tuition_jev
from app.worker.loop import JobCrashed, run_forever
from app.worker.review_inputs import (
    INPUT_RULES_VERSION, Fixture, FixtureError, ReviewInputs, build_inputs, load_fixture, policy_input_keys,
)
from app.worker.school_review import SCHOOL_FACT, SchoolReview, SchoolRegistryError
from app.worker.decision_flow import DecisionRetry, execute_decisions
from app.worker.observations import execute_observations
from app.storage import StorageUnavailable, StorageError
from app.worker.decision_context import DecisionContexts, DecisionContextError
from app.worker.hr_profiles import FixtureHrProfiles, HrProfileError, HrProfileSource
from app.worker import medical_context, vehicle_context
from app.worker.review_inputs import AGE_PREFIX

# 문서 제출일(발급일 기한 등, #127·#135)은 회사 기준 날짜로 센다.
_KST = ZoneInfo("Asia/Seoul")

log = logging.getLogger("review-worker")


class ReviewConfigError(Exception):
    """Start-up problem (policy or fixture). The worker exits before claiming any job."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class PermanentError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class RetryLater(Exception):
    """Decision AI returned an error it marks retryable; the whole job is retried."""


@dataclass(frozen=True)
class ReviewSetup:
    policy: LoadedPolicy
    resolver: PolicyResolver
    input_keys: tuple[str, ...]
    fixture: Fixture | None
    school_registry: SchoolReview | None = None
    contexts: DecisionContexts | None = None
    observation_ids: tuple[str, ...] = ()
    # Set when the policy is a version published in the service (#120): added to the result's
    # policy_ref so a result shows it ran an HR edit, not the developer-reviewed image policy.
    published: dict[str, str] | None = None
    # HR reference by applicant (#127, vehicle owner checks). None: no HR source configured.
    hr_profiles: HrProfileSource | None = None


def load_hr_profiles(path: Path | None) -> HrProfileSource | None:
    if path is None:
        return None
    try:
        return FixtureHrProfiles(path)
    except HrProfileError as e:
        raise ReviewConfigError(error_codes.REVIEW_FIXTURE_INVALID, str(e)) from None


def load_setup(policy_path: Path | None, fixture_path: Path | None, context_path: Path | None = None) -> ReviewSetup:
    """Load the one configured policy (never a default) and the optional fixture, or fail."""
    if policy_path is None:
        raise ReviewConfigError(error_codes.POLICY_NOT_CONFIGURED, "REVIEW_POLICY_PATH is not set")
    try:
        loaded = load_policy_file(policy_path)
        resolver = PolicyResolver([loaded])
        # for_execution: a reference-only draft (execution_enabled false) is refused here, at start.
        resolver.resolve(loaded.ref.program_code, loaded.ref.policy_version, for_execution=True)
    except Exception as e:  # file and policy errors; describe_policy_error keeps paths/contents out
        info = describe_policy_error(e)
        raise ReviewConfigError(info.code, info.message) from None
    keys = policy_input_keys(loaded.definition)
    fixture = None
    if fixture_path is not None:
        try:
            fixture = load_fixture(fixture_path, input_keys=keys)
        except FixtureError as e:
            raise ReviewConfigError(error_codes.REVIEW_FIXTURE_INVALID, str(e)) from None
    school_registry = None
    if SCHOOL_FACT in keys:
        try:
            school_registry = SchoolReview()
        except SchoolRegistryError as e:
            raise ReviewConfigError(error_codes.SCHOOL_REGISTRY_INVALID, str(e)) from None
    contexts = None
    if context_path is not None:
        try:
            contexts = DecisionContexts(context_path)
        except DecisionContextError as e:
            raise ReviewConfigError(error_codes.REVIEW_CONTEXT_INVALID, str(e)) from None
    if contexts is None and settings.review_automatic_context and any(c.decision is not None and c.id in {
            "document_kind","school_official","term_regular","scholarship_class","payment_status"}
            for c in loaded.definition.conditions):
        contexts=UploadContexts()
    # The technical readability observation runs only when the policy does not judge readability itself
    # (vehicle C6 is a policy condition, #127), so one document never gets two readability requests.
    observes = contexts is not None and not any(c.id == "readability" for c in loaded.definition.conditions)
    return ReviewSetup(loaded, resolver, keys, fixture, school_registry, contexts, ("readability",) if observes else ())


# Published versions (#120) already turned into a setup, by (base setup, policy_sha256). A version is immutable
# once published, so an entry never goes stale; a few versions per worker life at most.
_PUBLISHED: dict[tuple[int, str], ReviewSetup] = {}


def _wiring(policy: LoadedPolicy) -> list[tuple[Any, ...]]:
    """How each condition is judged (stage, code/Jev, decision rule): fixed by the image, not by HR."""
    return sorted((c.id, c.stage, c.method, c.decision.model_dump(mode="json") if c.decision else None)
                  for c in policy.definition.conditions)


def load_setups(policy_path: Path | None, fixture_path: Path | None, context_path: Path | None = None,
                extra_policy_paths: Sequence[Path] = ()) -> dict[str, ReviewSetup]:
    """One setup per program (#122): REVIEW_POLICY_PATH with its fixture and contexts, then each extra
    policy alone. Two policies of one program are refused: a job must never have a choice."""
    first = load_setup(policy_path, fixture_path, context_path)
    setups = {first.policy.ref.program_code: first}
    for path in extra_policy_paths:
        # Contexts are keyed by each policy's PolicyRef, so one file serves every program (#127).
        setup = load_setup(path, None, context_path)
        program = setup.policy.ref.program_code
        if program in setups:
            raise ReviewConfigError(error_codes.POLICY_NOT_CONFIGURED, f"two policies for program {program}")
        setups[program] = setup
    return setups


def _job_program(session_factory: Callable[[], Session], job: ClaimedJob) -> str:
    """The program of the claim the job's document belongs to. A claim without one (before #50) is
    tuition, like everywhere else (app/application.py)."""
    with session_factory() as session:
        program = session.scalar(select(Claim.program_code).join(Document, Document.claim_id == Claim.id)
                                 .where(Document.id == job.document_id))
    return program or "TUITION"


def with_active_policy(setup: ReviewSetup, session_factory: Callable[[], Session]) -> ReviewSetup:
    """The setup this job runs with: the program's active published policy (#120), or the image's.

    Looked up per job in its own short session (hashes only; the policy body only when this worker
    has not loaded that version yet), so a version HR publishes applies from the next job without a
    redeploy. Only the policy changes; fixture, school registry and contexts stay. A published version
    is skipped with a warning, and the image policy runs, when it was edited from another image policy
    (a deployment brought a newer one), or cannot run here (other inputs, or conditions judged another
    way: code vs Jev, decision rule). The result's policy_ref says which one ran."""
    image_sha = setup.policy.ref.policy_sha256
    program = setup.policy.ref.program_code
    with session_factory() as session:
        active = policy_store.active_ref(session, program)
        if active is None or active.policy_sha256 == image_sha:
            return setup
        if active.image_policy_sha256 != image_sha:
            log.warning("published policy skipped program=%s sha256=%s code=POLICY_BASE_CHANGED",
                        program, active.policy_sha256)
            return setup
        cached = _PUBLISHED.get((id(setup), active.policy_sha256))
        if cached is not None:
            return cached
        content = policy_store.runtime_policy(session, program, active.policy_sha256)
    sha = active.policy_sha256
    if content is None:  # deactivated between the two reads: the next job looks again
        return setup
    try:
        loaded = load_policy_bytes(content)
        resolver = PolicyResolver([loaded])
        resolver.resolve(loaded.ref.program_code, loaded.ref.policy_version, for_execution=True)
    except Exception as e:  # describe_policy_error keeps contents out of the log
        log.warning("published policy skipped program=%s sha256=%s code=%s", program, sha,
                    describe_policy_error(e).code)
        return setup
    keys = policy_input_keys(loaded.definition)
    # A policy whose version is a Decision AI scenario profile (vehicle, #127) cannot be renamed: a published
    # version would no longer select that profile's questions and clauses.
    from app.worker.decision import packaged_scenario_profile
    if packaged_scenario_profile(setup.policy.ref.policy_version) and loaded.ref.policy_version != setup.policy.ref.policy_version:
        log.warning("published policy skipped program=%s sha256=%s code=POLICY_VERSION_PINNED", program, sha)
        return setup
    if loaded.ref.program_code != program or set(keys) != set(setup.input_keys):
        log.warning("published policy skipped program=%s sha256=%s code=POLICY_INPUTS_CHANGED", program, sha)
        return setup
    # Same inputs is not enough: an edit based on another image policy (e.g. v2 where the image runs
    # a code+jev variant) would silently switch Jev judgements off. Only numbers and wording change.
    if _wiring(loaded) != _wiring(setup.policy):
        log.warning("published policy skipped program=%s sha256=%s code=POLICY_WIRING_CHANGED", program, sha)
        return setup
    swapped = replace(setup, policy=loaded, resolver=resolver, input_keys=keys, published={
        "source": policy_store.RESULT_SOURCE, "image_policy_sha256": image_sha})
    _PUBLISHED[(id(setup), sha)] = swapped
    return swapped


@dataclass
class _Loaded:
    result_id: int
    extraction_run_id: uuid.UUID
    extraction: dict[str, Any]
    review: dict[str, Any]
    timing: dict[str, Any]
    # The claim's application as submitted (never edited), or None for a claim without one.
    application: dict[str, Any] | None
    reuse_key: str
    prior: ReviewResult | None
    storage_key: str | None = None
    item_result: dict | None = None
    # The claim's applicant (HR lookup, #127) and this document's upload date (KST, #135).
    applicant_id: str | None = None
    submitted_on: date | None = None
    # The HR correction laid over `review` (#138), None for the reading as extracted.
    correction_id: int | None = None
    # With a correction, the corrected reading's own bundle hash: outbound approvals and reviewed contexts
    # were made for it, and a correction changes review values only, never the evidence they approve (#101).
    approval_sha256: str | None = None
    # Names this claim may contain (application student, HR employee/family), for the automatic upload
    # preparation's private filter only (#151). Never logged or saved.
    known_names: tuple[str, ...] = ()
    # The applicant's HR household names (employee, spouse employee, registered family) for the medical
    # patient check (M2, #153). Empty for other programs. Never logged or saved.
    household: tuple[str, ...] = ()


def _known_names(session: Session, setup: ReviewSetup, application: dict[str, Any] | None,
                 applicant_id: str | None, employee_id: int | None) -> tuple[str, ...]:
    """Names the automatic upload preparation keeps out of auto_masked excerpts (#151, #152 review)."""
    if not (settings.review_auto_masked_text and isinstance(setup.contexts, UploadContexts)):
        return ()
    names = []
    if isinstance(application, dict):
        names.append(application.get("student_name"))
    names.extend(_household_names(session, employee_id))
    profile = _hr_profile(setup, applicant_id)
    if profile is not None:
        names.extend([profile.name, profile.spouse_name])
    return tuple(sorted({n.strip() for n in names if isinstance(n, str) and len(n.strip()) >= 2}))


def _tuition_term_enrich(condition_id: str, context: dict, *, term: dict, prior: dict) -> dict:
    context = {**context, **prior}
    if condition_id == "term_regular" and context:
        context["application_term"] = dict(term)
    return context


def _household_names(session: Session, employee_id: int | None) -> tuple[str, ...]:
    """The applicant employee, a spouse who is an employee, and registered family members (#140)."""
    if employee_id is None:
        return ()
    names = []
    employee = session.get(Employee, employee_id)
    if employee is not None:
        names.append(employee.name)
        if employee.spouse_employee_id is not None:
            spouse = session.get(Employee, employee.spouse_employee_id)
            names.append(spouse.name if spouse is not None else None)
    names.extend(session.scalars(select(FamilyMember.name).where(FamilyMember.employee_id == employee_id)))
    return tuple(sorted({n.strip() for n in names if isinstance(n, str) and len(n.strip()) >= 2}))


def _hr_profile(setup: ReviewSetup, applicant_id: str | None):
    source = getattr(setup, "hr_profiles", None)
    return source.lookup(applicant_id) if source is not None else None


def _reuse_key(job: ClaimedJob, setup: ReviewSetup, client: DecisionClient,
               application: dict[str, Any] | None, item_result=None, *, extraction: dict | None = None,
               applicant_id: str | None = None, submitted_on: date | None = None,
               known_names: Sequence[str] = (), household: Sequence[str] = ()) -> str:
    # The application is an input too (requested_amount): the same file under another claim with a
    # different application must not reuse this result.
    payload = {
        "input_sha256": job.input_sha256,
        "policy": setup.policy.ref.model_dump(),
        "fixture_sha256": setup.fixture.sha256 if setup.fixture else None,
        "application_sha256": application_sha256(application),
        "input_rules": INPUT_RULES_VERSION,
        "decision_client_version": client.version,
        "school_registry_version": setup.school_registry.version if setup.school_registry else None,
        "decision_context_version": setup.contexts.version if setup.contexts else None,
        "observation_ids": setup.observation_ids,
    }
    # Added only when they change the inputs (#127), so other programs keep their reuse keys.
    if any(key.startswith(AGE_PREFIX) for key in getattr(setup, "input_keys", ())):
        payload["submitted_on"] = submitted_on.isoformat() if submitted_on else None
    if extraction is not None and vehicle_context.is_vehicle({"extraction": extraction}):
        profile = _hr_profile(setup, applicant_id)
        source = getattr(setup, "hr_profiles", None)
        payload["hr_profile"] = {"source": source.version if source else None,
                                 "sha256": profile.digest() if profile else None}
    if extraction is not None and medical_context.is_medical({"extraction": extraction}):
        # The household decides the patient check (M2, #153); only a digest is kept.
        payload["household_sha256"] = canonical_sha256(sorted(set(household)))
    if settings.review_auto_masked_text and isinstance(setup.contexts, UploadContexts):
        # The names change which lines the automatic preparation keeps (#151); only a digest is kept.
        payload["known_names_sha256"] = canonical_sha256(sorted(set(known_names)))
    if settings.review_source_item_classification:
        payload["source_item_classification"] = {"enabled":True,
            "version":"source-item-j5-v2-draft", "sha256":canonical_sha256(item_result)}
    return canonical_sha256(payload)


def _load(job: ClaimedJob, setup: ReviewSetup, client: DecisionClient,
          session_factory: Callable[[], Session]) -> _Loaded:
    """Short read-only session: the extraction result this job was queued for, the claim's
    application, and a reusable result."""
    with session_factory() as session:
        candidates = session.scalars(
            select(ExtractionResult)
            .where(ExtractionResult.document_id == job.document_id,
                   ExtractionResult.bundle_sha256 == job.input_sha256)
            .order_by(ExtractionResult.id.desc())
        )
        # Recomputed, not only the stored column: proves the JSON is still what was queued.
        row = next((r for r in candidates if bundle_sha256(r.extraction, r.review) == job.input_sha256), None)
        review_json, correction_id, approval_sha256 = (row.review if row is not None else None), None, None
        if row is None:
            # A job queued with an HR correction (#138): the reading it corrects, with the values laid over.
            correction = session.scalars(select(ReadingCorrection).where(
                ReadingCorrection.review_job_id == job.id, ReadingCorrection.document_id == job.document_id)).first()
            row = session.get(ExtractionResult, correction.extraction_result_id) if correction is not None else None
            if (row is None or bundle_sha256(row.extraction, row.review) != row.bundle_sha256
                    or corrections.input_sha256(row.bundle_sha256, correction.fields) != job.input_sha256):
                raise PermanentError(error_codes.EXTRACTION_RESULT_NOT_FOUND)
            review_json, correction_id = corrections.apply(row.review, correction.fields), correction.id
            approval_sha256 = row.bundle_sha256
        claim = session.execute(
            select(Claim.application, Claim.applicant_id, Document.created_at, Claim.employee_id)
            .join(Document, Document.claim_id == Claim.id)
            .where(Document.id == job.document_id)).one_or_none()
        application, applicant_id, uploaded_at, employee_id = claim if claim is not None else (None, None, None, None)
        known_names = _known_names(session, setup, application, applicant_id, employee_id)
        household = (_household_names(session, employee_id)
                     if medical_context.is_medical({"extraction": row.extraction}) else ())
        # The document's own upload date, not the claim's (#135): a certificate re-uploaded after a
        # supplement request is counted from when it was submitted, not from the first application.
        submitted_on = uploaded_at.astimezone(_KST).date() if uploaded_at is not None else None
        reuse_key = _reuse_key(job, setup, client, application, row.item_result, extraction=row.extraction,
                               applicant_id=applicant_id, submitted_on=submitted_on, known_names=known_names,
                               household=household)
        prior = session.scalars(
            select(ReviewResult).where(ReviewResult.reuse_key == reuse_key, ReviewResult.error.is_(None))
            .order_by(ReviewResult.id.desc()).limit(1)
        ).first()
        return _Loaded(row.id, row.extraction_run_id, row.extraction, review_json, row.timing,
                       application, reuse_key, prior, session.scalar(select(Document.storage_path).where(Document.id==job.document_id)), row.item_result,
                       applicant_id, submitted_on, correction_id, approval_sha256, known_names, household)


@dataclass
class _Outcome:
    inputs: ReviewInputs
    check_request: dict[str, Any]
    check_result: dict[str, Any]
    decision_requests: list[dict[str, Any]]
    decision_responses: list[dict[str, Any]]
    calculation_request: dict[str, Any]
    calculation_result: dict[str, Any]
    errors: list[dict[str, Any]]
    rule_seconds: float
    decision_seconds: float


def _review(job: ClaimedJob, data: _Loaded, setup: ReviewSetup, client: DecisionClient) -> _Outcome:
    """check -> Decision AI -> calculate. Raises RuleEngineError/ValidationError on an input contract
    problem, RetryLater on a retryable Decision AI error before the last attempt."""
    t0 = time.perf_counter()
    ref = setup.policy.ref
    inputs = build_inputs(data.extraction, data.review, input_keys=setup.input_keys, fixture=setup.fixture,
                          application=data.application, submitted_on=getattr(data, "submitted_on", None))
    school_record = None
    school_requests, school_responses = [], []
    if SCHOOL_FACT in setup.input_keys:
        if setup.school_registry is None:
            raise PermanentError(error_codes.SCHOOL_REGISTRY_INVALID)
        school_initial = CheckRequest.model_validate({
            "request_id": f"school-input-{job.run_id}", "submission_id": f"document-{job.document_id}",
            "policy": ref.model_dump(), "documents": [inputs.document.model_dump()], "facts": inputs.facts,
        })
        _, applicable = select_plan(setup.policy.definition, school_initial.facts)
        value, school_record = setup.school_registry.prepare(
            school_initial.facts,
            conditions=applicable, school_field=data.review.get("fields", {}).get("school_name"),
            evidence_ids={e["id"] for e in data.extraction.get("evidence", [])},
        )
        inputs.facts[SCHOOL_FACT] = value.model_dump(mode="json")
        inputs.record["facts"][SCHOOL_FACT] = {"source": "rag_school_registry", "value": inputs.facts[SCHOOL_FACT]}
        inputs.record["school_review"] = school_record
    submission_id = f"document-{job.document_id}"
    initial = CheckRequest.model_validate({
        "request_id": f"check-{job.run_id}", "submission_id": submission_id, "policy": ref.model_dump(),
        "documents": [inputs.document.model_dump()], "facts": inputs.facts,
    })
    checked = check(initial, resolver=setup.resolver)
    plan, _ = select_plan(setup.policy.definition, initial.facts)
    rule_results = [row.to_decision_rule() for row in checked.results]
    rule_seconds = time.perf_counter() - t0

    # J3는 조회 불확실성을 보충하는 별도 기관 유형 후보다. 값·정책 위반을 덮어쓰지 않는다.
    school_decision_seconds = 0.0
    if school_record and school_record["j3_request"] is not None and plan is not None:
        school_request = {
            **school_record["j3_request"], "request_id": f"school-{job.run_id}",
            "target": {"kind": "document", **inputs.document.model_dump()},
            "policy": ref.model_dump(), "rule_results": rule_results,
        }
        followup = data.review.get("followup", {}).get("action")
        if any(row.status == "fail" for row in checked.results) or followup == "reject_and_request_reupload":
            school_response = {"execution_status": "skipped", "condition_status": "needs_review",
                               "model_result": None, "reason": "기존 규칙 위반 또는 문서 보완 권고를 유지합니다."}
        else:
            started = time.perf_counter()
            school_response = client.classify_school(school_request)
            school_decision_seconds = time.perf_counter() - started
            if school_response.get("execution_status") == "failed" and client.is_retryable(school_response):
                if job.attempt_count < job.max_attempts:
                    raise RetryLater()
        school_record["j3_request"] = school_request
        school_record["j3_response"] = school_response
        school_requests.append(school_request)
        school_responses.append(school_response)

    bundle = {"extraction": data.extraction, "review": data.review, "timing": data.timing}
    contexts=setup.contexts.bind_source(getattr(data,"storage_key",None),
                                        getattr(data,"approval_sha256",None),
                                        known_names=getattr(data,"known_names",())) if setup.contexts else None
    enrich = None
    if vehicle_context.is_vehicle(bundle):
        # HR 표현·생년월일 대조(확인 여부만)·앞선 조건 결과(#127). 기록에는 이름·생년월일 값을 남기지 않는다.
        profile = _hr_profile(setup, getattr(data, "applicant_id", None))
        enrich = partial(vehicle_context.enrich, bundle=bundle, hr=profile)
        inputs.record["identity"] = vehicle_context.identity_summary(bundle, profile)
    elif medical_context.is_medical(bundle):
        # 환자명과 HR 가구 대조(M2, #153). 기록에는 이름 없이 대조 결과만 남긴다.
        household = tuple(getattr(data, "household", ()))
        enrich = partial(medical_context.enrich, bundle=bundle, household=household)
        inputs.record["identity"] = medical_context.identity_summary(bundle, household)
    elif any(c.id == "term_regular" and uses_tuition_jev(c.id, c.method) for c in setup.policy.definition.conditions):
        # 학자금 J4 Jev(#157): 신청 학년도·학기를 함께 넘겨 Jev 통과가 신청과 다른 학기를 덮지 않게 한다.
        enrich = partial(_tuition_term_enrich, term=rule_facts(data.application))
    try:
        decisions = execute_decisions(
            initial=initial, checked=checked, policy=setup.policy, inputs=inputs, bundle=bundle,
            client=client, run_id=job.run_id, result_id=data.result_id,
            attempt_count=job.attempt_count, max_attempts=job.max_attempts, contexts=contexts, enrich=enrich,
            request_bundle=vehicle_context.provider_bundle(bundle),
        )
        observations=execute_observations(condition_ids=setup.observation_ids,initial=initial,checked=checked,
            policy=setup.policy,bundle=bundle,client=client,contexts=contexts,run_id=job.run_id,
            result_id=data.result_id,attempt_count=job.attempt_count,max_attempts=job.max_attempts)
    except (DecisionRetry, StorageUnavailable):
        raise RetryLater() from None
    except StorageError as error:
        raise PermanentError(error.code) from None
    if settings.review_source_item_classification:
        from app.worker.source_item_decisions import execute_source_item_decisions
        try:
            extra = execute_source_item_decisions(
                view=data.item_result, bundle=bundle, client=client, policy=setup.policy,
                legacy_responses=decisions.responses,
                initial=initial, checked=checked, contexts=contexts, run_id=job.run_id,
                result_id=data.result_id, attempt_count=job.attempt_count, max_attempts=job.max_attempts)
        except DecisionRetry:
            raise RetryLater() from None
        decisions.requests.extend(extra.requests)
        decisions.responses.extend(extra.responses)
        decisions.errors.extend(extra.errors)
        decisions.execution.extend(extra.execution)
        decisions.seconds += extra.seconds
    inputs.record["decision_client"] = {"version":client.version,"provenance":getattr(client,"provenance",None)}
    inputs.record["decision_execution"] = decisions.execution + observations.execution
    inputs.record["decision_context_source"] = {"version": setup.contexts.version if setup.contexts else None,
        "preparation":getattr(contexts,"audit",None)}
    requests = school_requests + decisions.requests + observations.requests
    responses = school_responses + decisions.responses + observations.responses
    errors, items = decisions.errors + observations.errors, decisions.items
    if school_responses and school_responses[0].get("execution_status") == "failed":
        errors.insert(0, {"condition_id": "school_official",
            "code": school_responses[0].get("error", {}).get("code", "DECISION_FAILED")})
    decision_seconds = school_decision_seconds + decisions.seconds + observations.seconds

    t2 = time.perf_counter()
    calc = CalculationRequestV2.model_validate({
        "request_id": f"calculate-{job.run_id}", "submission_id": submission_id, "policy": ref.model_dump(),
        "initial_check": initial.model_dump(mode="json"), "checks": checked.model_dump(mode="json"),
        "items": items, "items_complete": inputs.items_complete, "facts": {},
        **inputs.money, "decisions": decisions.conditions,
    })
    result = calculate(calc, resolver=setup.resolver)
    rule_seconds += time.perf_counter() - t2
    return _Outcome(inputs, initial.model_dump(mode="json"), checked.model_dump(mode="json"), requests, responses,
                    calc.model_dump(mode="json"), result.model_dump(mode="json"), errors, rule_seconds, decision_seconds)


def _record(job: ClaimedJob, data: _Loaded, client: DecisionClient, setup: ReviewSetup,
            outcome: _Outcome | None) -> ReviewResult:
    common = dict(document_id=job.document_id, job_id=job.id, extraction_result_id=data.result_id,
                  extraction_run_id=data.extraction_run_id, input_sha256=job.input_sha256,
                  reuse_key=data.reuse_key, correction_id=getattr(data, "correction_id", None))
    if outcome is None:  # reuse: copy, pointing at the row that actually ran
        p = data.prior
        return ReviewResult(
            **common, reused_from_id=p.reused_from_id or p.id, policy_ref=p.policy_ref,
            decision_client_version=p.decision_client_version, status=p.status, inputs=p.inputs,
            check_request=p.check_request, check_result=p.check_result, decision_requests=p.decision_requests,
            decision_responses=p.decision_responses, calculation_request=p.calculation_request,
            calculation_result=p.calculation_result, error=p.error, rule_ms=p.rule_ms, decision_ms=p.decision_ms,
        )
    return ReviewResult(
        **common, policy_ref={**setup.policy.ref.model_dump(), **(setup.published or {})},
        decision_client_version=client.version,
        status=outcome.calculation_result["status"], inputs=outcome.inputs.record,
        check_request=outcome.check_request, check_result=outcome.check_result,
        decision_requests=outcome.decision_requests, decision_responses=outcome.decision_responses,
        calculation_request=outcome.calculation_request, calculation_result=outcome.calculation_result,
        error=outcome.errors or None, rule_ms=round(outcome.rule_seconds * 1000),
        decision_ms=round(outcome.decision_seconds * 1000),
    )


def run_once(queue: JobQueue, setup: ReviewSetup | Mapping[str, ReviewSetup], client: DecisionClient,
             session_factory: Callable[[], Session] = SessionLocal) -> bool:
    """Claim and process one review job with the policy of its claim's program (#122). Returns False
    when there was nothing to do."""
    setups = {setup.policy.ref.program_code: setup} if isinstance(setup, ReviewSetup) else setup
    t0 = time.perf_counter()
    job = queue.claim(kind=kinds.REVIEW, lease_seconds=settings.review_lease_seconds)
    claim_ms = (time.perf_counter() - t0) * 1000
    if job is None:
        return False
    try:
        program = _job_program(session_factory, job)
        chosen = setups.get(program)
        if chosen is None:
            _refuse_program(queue, job, program, claim_ms)
        else:
            _process(queue, with_active_policy(chosen, session_factory), client, session_factory, job, claim_ms)
    except Exception as e:
        raise JobCrashed(job.id) from e
    return True


def _refuse_program(queue: JobQueue, job: ClaimedJob, program: str, claim_ms: float) -> None:
    """No policy of this program is loaded: fail the job (not retried) instead of reviewing it with
    another program's policy. Nothing is saved."""
    code = error_codes.POLICY_PROGRAM_NOT_CONFIGURED
    result = queue.fail(job.id, job.lease_token, error=code, code=code, retryable=False)
    job_log.emit({"event": "review_job", "job_id": job.id, "document_id": job.document_id,
                  "run_id": str(job.run_id), "attempt": job.attempt_count, "max_attempts": job.max_attempts,
                  "outcome": result or "lease_lost", "error_code": code, "program_code": program,
                  "claim_ms": round(claim_ms, 1)}, warning=True)


def _process(queue: JobQueue, setup: ReviewSetup, client: DecisionClient,
             session_factory: Callable[[], Session], job: ClaimedJob, claim_ms: float) -> None:
    t1 = time.perf_counter()
    outcome: _Outcome | None = None
    record: ReviewResult | None = None
    error_code: str | None = None
    try:
        data = _load(job, setup, client, session_factory)
        if data.prior is None:
            outcome = _review(job, data, setup, client)
        record = _record(job, data, client, setup, outcome)
    except PermanentError as e:
        error_code = e.code
        result = queue.fail(job.id, job.lease_token, error=e.code, code=e.code, retryable=False)
    except RetryLater:
        error_code = error_codes.DECISION_UNAVAILABLE
        result = queue.fail(job.id, job.lease_token, error=error_code, code=error_code, retryable=True)
    except (RuleEngineError, ValidationError) as e:
        # Input contract problem (e.g. a document value outside the Rule Engine model): the Rule
        # Engine's own catalog decides retry, not BE's default for unknown codes. Code only in logs:
        # messages can quote values. A pydantic error here is also an input contract error.
        failure = to_be_failure(e if isinstance(e, RuleEngineError) else RuleEngineError()).queue_kwargs()
        error_code = failure["code"]
        log.warning("review input rejected job_id=%s code=%s type=%s", job.id, error_code, type(e).__name__)
        result = queue.fail(job.id, job.lease_token, **failure)
    else:
        summary = {"status": record.status, "reused_from_id": record.reused_from_id}
        try:
            saved = queue.complete(job.id, job.lease_token, summary, records=[record])
        except SQLAlchemyError as e:
            sqlstate = getattr(getattr(e, "orig", None), "sqlstate", None)
            retryable = not (sqlstate or "").startswith("22")
            error_code = error_codes.RESULT_SAVE_FAILED
            log.warning("review save failed job_id=%s sqlstate=%s retry=%s", job.id, sqlstate, retryable)
            result = queue.fail(job.id, job.lease_token, error=error_code, code=error_code, retryable=retryable)
        else:
            result = "succeeded" if saved else None
    _emit(job, setup, client, result, error_code, record, outcome, claim_ms=claim_ms,
          process_seconds=time.perf_counter() - t1)


def _emit(job: ClaimedJob, setup: ReviewSetup, client: DecisionClient, outcome: str | None,
          error_code: str | None, record: ReviewResult | None, run: _Outcome | None, *,
          claim_ms: float, process_seconds: float) -> None:
    """One JSON line per job: ids, codes, counts and timings only (no field value, no key)."""
    slow = process_seconds > settings.review_slow_seconds
    job_log.emit({
        "event": "review_job",
        "job_id": job.id,
        "document_id": job.document_id,
        "run_id": str(job.run_id),
        "attempt": job.attempt_count,
        "max_attempts": job.max_attempts,
        "outcome": outcome or "lease_lost",
        "error_code": error_code,
        "policy_version": setup.policy.ref.policy_version,
        "decision_client_version": client.version,
        "reused": record is not None and record.reused_from_id is not None,
        "calculation_status": record.status if record is not None and error_code is None else None,
        "decision_calls": len(run.decision_requests) if run else 0,
        "decision_errors": len(run.errors) if run else 0,
        "queue_wait_ms": round(job.queue_wait_seconds * 1000),
        "since_enqueue_ms": round(job.since_enqueue_seconds * 1000),
        "claim_ms": round(claim_ms, 1),
        "process_ms": round(process_seconds * 1000),
        # Rule Engine (inputs + check + calculate) and Decision AI apart; null when reused.
        "rule_ms": round(run.rule_seconds * 1000) if run else None,
        "decision_ms": round(run.decision_seconds * 1000) if run else None,
        "slow": slow,
        "slow_threshold_s": settings.review_slow_seconds,
    }, warning=slow)


def main() -> None:
    configure_logging()
    # Policy, fixture and Decision client are checked before the first claim: a deployment problem
    # stops the worker and review jobs wait, instead of every job failing.
    try:
        setups = load_setups(settings.review_policy_path, settings.review_fixture_path,
                             settings.review_decision_context_path, settings.review_extra_policy_paths)
        hr_profiles = load_hr_profiles(settings.review_hr_profiles_path)
        setups = {program: replace(setup, hr_profiles=hr_profiles) for program, setup in setups.items()}
        client = make_decision_client(settings.decision_client)
    except (ReviewConfigError, DecisionClientError) as e:
        log.error("review-worker not started code=%s reason=%s", e.code, e)
        sys.exit(2)
    for setup in setups.values():
        ref = setup.policy.ref
        log.info("review-worker ready policy=%s/%s sha256=%s fixture=%s decision_client=%s",
                 ref.program_code, ref.policy_version, ref.policy_sha256,
                 setup.fixture.fixture_id if setup.fixture else None, client.version)
    try:
        run_forever("review-worker", lambda: run_once(get_job_queue(), setups, client))
    finally:
        client.close()


if __name__ == "__main__":
    main()
