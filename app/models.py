import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (BigInteger, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func,
                        text)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Claim(Timestamps, Base):
    __tablename__ = "claims"
    # applicant 목록(GET /claims): 본인 신청을 최근 순으로 (migration 0010).
    __table_args__ = (Index("ix_claims_applicant_id", "applicant_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="submitted")
    # What the applicant entered (app/application.py). Never updated: a correction is a new claim.
    # Null for claims created without a body (before #50).
    program_code: Mapped[str | None] = mapped_column(String(32))
    application: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # 시연용 가상 사용자 ID(X-Demo-User, app/api/demo_actor.py). 신청자가 본인 신청만 보는 데 쓴다.
    # 이름이 아닌 ID지만 응답(ClaimSummary, ClaimView)에는 넣지 않는다. Null: #60 이전 신청, 또는
    # DEMO_ROLE_CHECK=false에서 만든 신청(applicant 조회에 나오지 않는다).
    applicant_id: Mapped[str | None] = mapped_column(String(64))
    # The registered employee the applicant is (#140), found by login at POST /claims. Null when not found,
    # without demo roles, or before #140.
    employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    # The registered family member the tuition is for, when the entered student matched exactly one (#140).
    beneficiary_id: Mapped[int | None] = mapped_column(ForeignKey("family_members.id"))


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"), index=True)
    original_filename: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    # Storage key `<claim_id>/<uuid>` (app/storage.py): under UPLOAD_DIR for local, after S3_PREFIX
    # for S3. The same value works for both backends.
    storage_path: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Timestamps, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index(
            "ix_jobs_queued_kind",
            "kind",
            "next_retry_at",
            "id",
            postgresql_where=text("status = 'queued'"),
        ),
        # Serves _REAP_EXHAUSTED and _CLAIM_EXPIRED in app/jobs/postgres.py (migration 0005).
        Index(
            "ix_jobs_running_lease",
            "kind",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    next_retry_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    input_sha256: Mapped[str] = mapped_column(String(64))
    last_error: Mapped[str | None] = mapped_column(Text)
    # Machine-readable code (app.error_codes). The worker stores the same safe code in last_error,
    # never a provider message (it may contain OCR text, paths or personal data).
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    # Small summary only. Extraction output lives in extraction_results.
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class ExtractionResult(Base):
    """One saved document-ai output ({extraction, review, timing}) per succeeded extract job.

    Rows are never updated. A re-run adds a row; the API shows the row of the latest extract job."""

    __tablename__ = "extraction_results"
    __table_args__ = (
        Index("ix_extraction_results_reuse", "input_sha256", "document_ai_version", "id"),
        UniqueConstraint("job_id", name="uq_extraction_results_job_id"),
        # Serves review-worker's lookup and GET /claims/{id}'s review matching (migration 0007).
        Index("ix_extraction_results_bundle", "document_id", "bundle_sha256"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    # jobs.run_id of the job that saved this row.
    extraction_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    input_sha256: Mapped[str] = mapped_column(String(64))
    extraction_schema_version: Mapped[str] = mapped_column(String(64))
    review_schema_version: Mapped[str] = mapped_column(String(64))
    # document-ai commit that produced the JSON, or "mock".
    # <commit>[+<mode>][+items-v1 | +scenario=<id>] (app/worker/scenarios.py). 128 since #95.
    document_ai_version: Mapped[str] = mapped_column(String(128))
    # Set when the JSON was copied from an earlier row (same input_sha256 + document_ai_version)
    # instead of running document-ai again. The JSON then keeps that row's document/run ids.
    reused_from_id: Mapped[int | None] = mapped_column(ForeignKey("extraction_results.id"))
    extraction: Mapped[dict[str, Any]] = mapped_column(JSONB)
    review: Mapped[dict[str, Any]] = mapped_column(JSONB)
    timing: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # Opt-in producer sidecar, never merged into fields/tables or calculation inputs.
    item_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # app.worker.bundle.bundle_sha256(extraction, review). The review job queued for this row has the
    # same value as input_sha256; that is how a review is tied to this extraction (not by job ids).
    bundle_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReviewResult(Base):
    """One review-worker output per succeeded review job: what went into the Rule Engine (with the
    source of every value), check(), each Decision AI request and its original response, and
    calculate(). Rows are never updated; the API shows the row of the latest review job.

    The JSON keeps the Rule Engine / Decision AI contract shapes as returned (rule-check-*,
    rule-calculate-*, decision-common-*). BE does not reshape or recompute them."""

    __tablename__ = "review_results"
    __table_args__ = (
        UniqueConstraint("job_id", name="uq_review_results_job_id"),
        Index("ix_review_results_reuse", "reuse_key", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"), index=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    # The extraction result that was reviewed, and its extract run.
    extraction_result_id: Mapped[int] = mapped_column(ForeignKey("extraction_results.id"))
    extraction_run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    # The review job's input_sha256 = extraction_results.bundle_sha256 of the reviewed row.
    input_sha256: Mapped[str] = mapped_column(String(64))
    # Hash of everything else the result depends on: input_sha256, policy, fixture, Decision client.
    # A later job with the same key copies this row instead of calling Decision AI again.
    reuse_key: Mapped[str] = mapped_column(String(64))
    reused_from_id: Mapped[int | None] = mapped_column(ForeignKey("review_results.id"))
    # PolicyRef used for this result: {program_code, policy_version, policy_sha256}.
    policy_ref: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # "mock" or the decision-ai commit.
    decision_client_version: Mapped[str] = mapped_column(String(64))
    # calculate() status: calculated / undetermined / policy_violation.
    status: Mapped[str] = mapped_column(String(32))
    # Inputs given to the Rule Engine with their source (document / fixture / none).
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONB)
    check_request: Mapped[dict[str, Any]] = mapped_column(JSONB)
    check_result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # Requests as sent (the document bundle replaced by a reference to extraction_result_id),
    # and the original responses, unchanged.
    decision_requests: Mapped[list[Any]] = mapped_column(JSONB)
    decision_responses: Mapped[list[Any]] = mapped_column(JSONB)
    calculation_request: Mapped[dict[str, Any]] = mapped_column(JSONB)
    calculation_result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # Decision AI failures kept as "not run" in the result (not retried), e.g.
    # [{"item_id": ..., "code": ...}]. null when every call succeeded or none was needed.
    error: Mapped[list[Any] | None] = mapped_column(JSONB(none_as_null=True))
    # Worker-side processing time, Rule Engine (inputs + check + calculate) and Decision AI apart.
    rule_ms: Mapped[int] = mapped_column(Integer)
    decision_ms: Mapped[int] = mapped_column(Integer)
    # The HR correction laid over the reading for this result (#138). Null: the reading as extracted.
    correction_id: Mapped[int | None] = mapped_column(ForeignKey("reading_corrections.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReadingCorrection(Base):
    """One HR edit of a reading (#138). The extraction result is never updated: `fields` (every corrected
    field of that result after this edit, {field: value}) is laid over it by the review-worker. `changes`
    is what this edit changed ([{field, before, after}]). Append-only: a later edit is a new row whose
    `fields` already holds the earlier ones. The review job queued with it
    (review_job_id) has `input_sha256` as its input hash."""

    __tablename__ = "reading_corrections"
    __table_args__ = (
        Index("uq_reading_corrections_review_job", "review_job_id", unique=True),
        Index("ix_reading_corrections_extraction", "extraction_result_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"))
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"))
    extraction_result_id: Mapped[int] = mapped_column(ForeignKey("extraction_results.id"))
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB)
    changes: Mapped[list[Any]] = mapped_column(JSONB)
    input_sha256: Mapped[str] = mapped_column(String(64))
    # The review job queued with this edit, in the same transaction (jobs = outbox).
    review_job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"))
    # Free label until there is a login, like claim_decisions.decided_by. Not authenticated.
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ClaimDecision(Base):
    """One HR decision on a claim. Append-only: a later decision is a new row, never an update.
    basis keeps what the decision was made on (per document: review result id, calculation status,
    amount, policy ref), so a later re-run cannot change what this decision referred to."""

    __tablename__ = "claim_decisions"
    __table_args__ = (Index("ix_claim_decisions_claim_id", "claim_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"))
    decision: Mapped[str] = mapped_column(String(32))
    approved_amount: Mapped[int | None] = mapped_column(BigInteger)
    reason: Mapped[str | None] = mapped_column(Text)
    # Free label until there is a login (#54): who the HR screen says decided. Not authenticated.
    decided_by: Mapped[str | None] = mapped_column(String(64))
    basis: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PolicyVersion(Base):
    """A policy published in the service (#120). Append-only except `active` (one per program).

    authoring_yaml is what the HR wrote; bindings is the developer-reviewed execution binding it was
    compiled with (re-pinned to this authoring); runtime_policy is the compiled JSON the review-worker
    loads, and policy_sha256 its hash (the PolicyRef saved with every review result)."""

    __tablename__ = "policy_versions"
    __table_args__ = (
        UniqueConstraint("program_code", "policy_version", name="uq_policy_versions_program_version"),
        Index("uq_policy_versions_active", "program_code", unique=True, postgresql_where=text("active")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    program_code: Mapped[str] = mapped_column(String(32))
    policy_version: Mapped[str] = mapped_column(String(128))
    policy_sha256: Mapped[str] = mapped_column(String(64))
    authoring_sha256: Mapped[str] = mapped_column(String(64))
    authoring_yaml: Mapped[str] = mapped_column(Text)
    bindings: Mapped[dict[str, Any]] = mapped_column(JSONB)
    runtime_policy: Mapped[str] = mapped_column(Text)
    # policy_sha256 of the image policy (POLICY_AUTHORING_PATH + POLICY_BINDINGS_PATH, the same pair the
    # review-worker image compiles) this version descends from. Mismatch = a newer image: not used.
    image_policy_sha256: Mapped[str] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # The policy_version this one was edited from (the active one at publish time).
    based_on: Mapped[str | None] = mapped_column(String(128))
    note: Mapped[str | None] = mapped_column(Text)
    # Free label until there is a login, like claim_decisions.decided_by. Not authenticated.
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Employee(Base):
    """A copy of the HR master (myHR), #140. Demo seed until that link exists (source=demo_seed); the API
    never writes it. No resident registration number: name + birth date identify a person."""

    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_no: Mapped[str] = mapped_column(String(32), unique=True)
    login_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(Text)
    birth_date: Mapped[date | None] = mapped_column(Date)
    grade: Mapped[str] = mapped_column(String(16))  # executive / regular / contract
    status: Mapped[str] = mapped_column(String(16))  # active / leave / retired
    spouse_employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    hired_on: Mapped[date | None] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(32))
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FamilyMember(Base):
    """A registered family member of an employee (myHR 가족사항), #140."""

    __tablename__ = "family_members"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    relation: Mapped[str] = mapped_column(String(16))  # spouse / child / parent
    name: Mapped[str] = mapped_column(Text)
    birth_date: Mapped[date | None] = mapped_column(Date)
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BenefitHistory(Base):
    """A benefit paid (#140): legacy rows from before the service, and one row per tuition approval in the
    service, added in the decision's transaction. Source of the term count (사규 제16조) and the one-time
    admission fee (제18조)."""

    __tablename__ = "benefit_history"
    __table_args__ = (Index("ix_benefit_history_employee", "employee_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    family_member_id: Mapped[int | None] = mapped_column(ForeignKey("family_members.id"))
    program_code: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))  # tuition / admission_fee
    academic_year: Mapped[int | None] = mapped_column(Integer)
    semester: Mapped[str | None] = mapped_column(String(8))
    amount: Mapped[int | None] = mapped_column(BigInteger)
    paid_on: Mapped[date | None] = mapped_column(Date)
    claim_id: Mapped[int | None] = mapped_column(ForeignKey("claims.id"), unique=True)
    source: Mapped[str] = mapped_column(String(32))  # legacy / service
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ClaimVerification(Base):
    """One check of a claim against the HR registry (#140). Append-only. `checks` holds codes and
    statuses only, no names or birth dates; registry_sha256 is the hash of the registry rows it saw."""

    __tablename__ = "claim_verifications"
    __table_args__ = (Index("ix_claim_verifications_claim", "claim_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"))
    stage: Mapped[str] = mapped_column(String(16))  # application / document
    status: Mapped[str] = mapped_column(String(16))  # passed / needs_review
    checks: Mapped[list[Any]] = mapped_column(JSONB)
    registry_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScheduleDate(Base):
    """A date HR sets for the screens (#171): 신청 마감일 per program, 급여 마감일, 지급일. Append-only:
    the current value of a (kind, program_code) is its newest row, and older rows are the change
    history. due_date null clears the date. program_code null means every program."""

    __tablename__ = "schedule_dates"
    __table_args__ = (Index("ix_schedule_dates_key", "kind", "program_code", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))  # app.schedule.ScheduleKind
    program_code: Mapped[str | None] = mapped_column(String(16))
    due_date: Mapped[date | None] = mapped_column(Date)
    set_by: Mapped[str | None] = mapped_column(String(64))  # demo user (X-Demo-User); null with the role check off
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CalendarEvent(Base):
    """An HR calendar entry (#189): a to-do or a hand-off (급여 반영 전달, 가족 자료 정비 요청, 직원 안내 …).
    program_code null means every program. Deleting sets deleted_at, so the row stays for the record.
    details holds the screen's own fields (short label, period text, request info); the service does not
    read it. The 신청 마감일·급여 마감일·지급일 stay in schedule_dates (#171)."""

    __tablename__ = "calendar_events"
    __table_args__ = (Index("ix_calendar_events_date", "event_date", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_date: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(16))  # todo / send
    status: Mapped[str] = mapped_column(String(16))  # todo / plan / done
    title: Mapped[str] = mapped_column(Text)
    program_code: Mapped[str | None] = mapped_column(String(16))
    memo: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_by: Mapped[str | None] = mapped_column(String(64))
    updated_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AdminAction(Base):
    """One system-admin action (#199), e.g. retrying a failed job. Append-only. detail holds ids and
    codes only (job kind, claim id, previous error code), never names, amounts or OCR values."""

    __tablename__ = "admin_actions"
    __table_args__ = (Index("ix_admin_actions_created", "created_at", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    action: Mapped[str] = mapped_column(String(32))  # job_retry
    target_kind: Mapped[str] = mapped_column(String(16))  # job
    target_id: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # Demo user (X-Demo-User); null with the role check off. Not authenticated.
    actor: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
