from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    # Upload file storage. local: files under upload_dir (local compose, CI, tests). s3: S3_BUCKET with
    # S3_PREFIX in front of each key, credentials from boto3's default chain (IRSA on the cluster, no
    # access key in settings). Only the cluster manifests set s3; nothing switches by itself.
    storage_backend: Literal["local", "s3"] = "local"
    s3_bucket: str | None = None
    s3_prefix: str = "uploads/"
    aws_region: str | None = None
    # local inside Kubernetes is refused at start (Pod disks are not shared and do not survive a
    # restart). Set true only to allow it on purpose.
    allow_local_storage_in_cluster: bool = False
    upload_dir: Path = Path("data/uploads")
    # Input limits from document-ai docs/contract.md (document-result-v1-draft).
    max_upload_bytes: int = 12 * 1024 * 1024
    max_upload_pages: int = 3

    # Must exceed the longest real OCR (extract) / Jev (review) run, or another worker
    # will re-claim a job that is still being processed. Add a heartbeat if runs vary a lot.
    extract_lease_seconds: int = 300
    job_retry_base_seconds: int = 5
    job_retry_cap_seconds: int = 300
    worker_poll_seconds: float = 1.0
    # A job whose processing takes longer is logged as a warning (not stopped; a stuck job is
    # re-claimed when its lease expires).
    extract_slow_seconds: float = 30.0
    # Debug only: also log full tracebacks of unexpected worker errors. Off by default because
    # exception messages can carry OCR text or file names (DB errors quote values).
    log_tracebacks: bool = False

    # mock: tests, CI and api development (no document-ai install). document_ai: real OCR,
    # needs the `extract` dependency group (extract-worker image only).
    extractor: Literal["mock", "document_ai"] = "mock"
    # EXTRACTOR=document_ai only. The extract-worker image sets both (Dockerfile); models are
    # baked into the image at build time and never downloaded at run time.
    document_ai_model_dir: Path | None = None
    # auto: PDF text layer first, OCR when a page has none (images always OCR). paddle: OCR every page.
    # accurate: also deskew/rotation, PDF cross-check, limited zoomed re-reading and missing-value
    # recovery; no external model calls. Slower and needs the `preprocess` extra (in the extract group).
    document_ai_mode: Literal["auto", "paddle", "accurate"] = "auto"
    # Draft HR sidecar only. Does not change J5 or calculation inputs; consumer review first.
    document_ai_include_items: bool = False

    # review-worker. Must exceed the longest check + Decision AI run (see extract_lease_seconds).
    review_lease_seconds: int = 300
    review_slow_seconds: float = 30.0
    # Compiled runtime policy JSON (app.rule_engine.policy_review --runtime-output ... --require-executable).
    # No default on purpose: a policy is never picked automatically, and the worker refuses to
    # start without one (docs/rule-engine/execution.md).
    review_policy_path: Path | None = None
    # More programs' compiled policies (#122), one per program, e.g. ["/srv/review-policies/vehicle.json"].
    # A job runs the policy of its claim's program; a program with none loaded is not reviewed
    # (POLICY_PROGRAM_NOT_CONFIGURED). The fixture applies to REVIEW_POLICY_PATH only; decision contexts
    # (reviewed or automatic) apply to every policy, bound to each policy's own PolicyRef (#127).
    review_extra_policy_paths: list[Path] = []
    # Synthetic fixed values for inputs BE has no source for yet (HR, history, requested amount...).
    # Unset: those inputs go to the Rule Engine as unavailable and the amount stays undetermined.
    # Every value taken from it is marked source=fixture in the saved result.
    review_fixture_path: Path | None = None
    # Optional reviewed contexts, bound to policy + document/run + extraction/review bundle hash.
    review_decision_context_path: Path | None = None
    # Automatic upload preparation (excerpts without private-field lines). Alone it never sends text out.
    review_automatic_context: bool = False
    # With review_automatic_context: mark those excerpts text_origin="auto_masked" so Jev is called without
    # a per-document human approval (#151, decision-ai #113). Needs a decision-ai pin that accepts it.
    review_auto_masked_text: bool = False
    # Synthetic HR profiles by applicant_id (name, birth YYMMDD, spouse) for vehicle owner checks (#127),
    # until the HR database exists (app/worker/hr_profiles.py). Unset or empty: no HR reference, owner checks
    # go to HR (#135: an empty value turns it off instead of reading Path(".")).
    review_hr_profiles_path: Path | None = None

    @field_validator("review_hr_profiles_path", mode="before")
    @classmethod
    def _empty_is_unset(cls, value):
        return None if isinstance(value, str) and not value.strip() else value
    # mock: fixed responses (tests, CI, local). jev: decision_ai.decide + JevClient.from_env(); needs
    # decision-ai installed and TYPESAFE_API_KEY, which only the review-worker env file may carry.
    decision_client: Literal["mock", "jev"] = "mock"
    review_source_item_classification: bool = False

    # api (#120): the policy HR edits starts from these files when the program has no version published
    # in the service yet. The same pair the review-worker image compiles into REVIEW_POLICY_PATH
    # (Dockerfile), so the starting point is what the worker runs. Unset: editing is refused (404).
    policy_authoring_path: Path | None = None
    policy_bindings_path: Path | None = None
    # Edit starting points of other programs (#122), {"VEHICLE": ["authoring.yaml", "bindings.yaml"]}: the same
    # pairs the review-worker compiles into REVIEW_EXTRA_POLICY_PATHS.
    policy_extra_sources: dict[str, tuple[Path, Path]] = {}
    # Largest authoring YAML the service accepts (bytes).
    policy_max_bytes: int = 256 * 1024
    # Publishing and re-activating policies (#120). Off by default: the X-Demo-Role headers are not an
    # authentication, so anyone who reaches the API could change the rules of every later review. Turn
    # on only for the demo (campus-only domain); a real deployment needs an authenticated admin role.
    policy_edit_enabled: bool = False

    # 시연용 역할 헤더(X-Demo-Role, X-Demo-User)로 신청자·HR 동작을 나눈다(app/api/demo_actor.py, #60).
    # 사용자 확인이 아니다. false: 헤더 없이 전부 열린다(로컬 개발·기존 테스트). 클러스터에서는 true로 둔다.
    demo_role_check: bool = True


settings = Settings()
