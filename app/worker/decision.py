"""Call site for Decision AI. review-worker depends on this interface, not on the library, so the
in-process import can later be swapped for an HTTP client (like Extractor for document-ai).

Requests and responses are plain JSON dicts in decision-ai's common contract
(decision-common-request-v1-draft / decision-common-result-v1-draft, decision-ai main b60b99d,
docs/common-decision-contract.md). The worker never reshapes a response: it stores it as returned and
hands it to the Rule Engine adapter, which checks it against the request.
"""

import json
import hashlib
from importlib import metadata
from typing import Any, Protocol

from app.rule_engine.execution_schemas import CalculationPlan
from app.rule_engine.policy_loader import LoadedPolicy
from app.rule_engine.errors import PolicyValidationError
from app.worker.decision_policy import ADAPTER_VERSION, RuntimePolicyProvider
from app.worker.condition_policy import VERSION as CONDITION_VERSION, RuntimeConditionProvider, RuntimeObservationProvider
from app.worker.tuition_jev import VERSION as TUITION_JEV_VERSION, classify_approved_document, uses_tuition_jev


RESULT_SCHEMA_VERSION = "decision-common-result-v1-draft"

# Copied from decision_ai/retry.py RETRYABLE_ERROR_CODES (b60b99d) for the mock only, so tests can
# exercise the retry path without installing decision-ai. DecisionAiClient uses the library's own.
_MOCK_RETRYABLE = frozenset({"timeout", "connection_error", "rate_limit", "service_unavailable"})


class DecisionClient(Protocol):
    # Identifies what produced the responses ("mock", or the decision-ai commit). Saved with every
    # result; results are reused only for the same version.
    version: str

    def decide(self, request: dict[str, Any], *, policy: LoadedPolicy | None = None,
               plan: CalculationPlan | None = None) -> dict[str, Any]:
        """One condition for one target. Returns the common result JSON; a Jev failure is a result
        with execution_status=failed and error={code, retryable}, not an exception."""
        ...

    def is_retryable(self, result: dict[str, Any]) -> bool:
        """True only for errors decision_ai.is_retryable_error() accepts."""
        ...

    def close(self) -> None: ...

    def classify_school(self, request: dict[str, Any]) -> dict[str, Any]: ...

    def observe(self, request: dict[str, Any], *, policy: LoadedPolicy) -> dict[str, Any]: ...


class DecisionClientError(Exception):
    """The client could not be created (start-up problem, worker exits before claiming jobs)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _error_code(result: dict[str, Any]) -> str | None:
    error = result.get("error")
    return error.get("code") if isinstance(error, dict) else None


# (fee name in the row's raw label, treatment). A fixed lookup that stands in for J5 in tests, CI
# and local runs. It is not Decision AI's judgment and not the policy's support/exclude lists.
_MOCK_LABELS: tuple[tuple[str, str], ...] = (
    ("입학금", "support"), ("수업료", "support"), ("학교운영지원비", "support"), ("학생회비", "support"),
    ("기숙사비", "exclude"), ("교과서대", "exclude"), ("급식비", "exclude"),
)


class MockDecisionClient:
    """Fixed responses in the shape of decision-ai docs/examples/common_decision_examples.json
    (j5_normal, and needs_review when the label is not in the lookup). No network, no key."""

    version = "mock"

    def decide(self, request: dict[str, Any], *, policy: LoadedPolicy | None = None,
               plan: CalculationPlan | None = None) -> dict[str, Any]:
        target = request["target"]
        if request["condition_id"] != "item_class":
            return {"schema_version": RESULT_SCHEMA_VERSION, "request_id": request["request_id"],
                    "condition_id": request["condition_id"], "target": target,
                    "execution_status": "skipped", "condition_status": "needs_review",
                    "judgment": {"value": None, "treatment": None}, "model_result": None,
                    "policy_version": request["policy_version"], "rule_results": request["rule_results"],
                    "reasons": ["mock 모드에서는 일반 조건의 의미를 추정하지 않습니다."], "error": None}
        row = _row(request, target)
        raw_label = row.get("raw_label") if row else None
        match = next(((name, t) for name, t in _MOCK_LABELS if isinstance(raw_label, str) and name in raw_label), None)
        evidence = [
            {"document_id": target["document_id"], "extraction_run_id": target["extraction_run_id"], "evidence_id": e}
            for e in (row.get("evidence_refs", []) if row else [])
        ]
        return {
            "schema_version": RESULT_SCHEMA_VERSION,
            "request_id": request["request_id"],
            "condition_id": request["condition_id"],
            "target": target,
            "execution_status": "completed",
            "condition_status": "classified" if match else "needs_review",
            "judgment": {"value": match[0] if match else None, "treatment": match[1] if match else None},
            "model_result": {"kind": "choice", "choice": match[0] if match else "판단 불가",
                             "confidence": None, "probabilities": {}, "model": "mock", "elapsed_seconds": 0.0},
            "reasons": ["(mock) 고정 응답입니다. 실제 Jev 판단이 아닙니다."],
            "document_evidence_refs": evidence,
            "clauses": [],
            "policy_version": request["policy_version"],
            "criteria_version": None,
            "prompt_version": None,
            "rule_results": request["rule_results"],
            "result_code": "REVIEW_REQUIRED",
            "route": "hr_review",
            "error": None,
            "document_reviews": [],
        }

    def observe(self, request, *, policy):
        return {"schema_version":"decision-common-result-v2-draft","request_id":request["request_id"],
            "condition_id":request["condition_id"],"target":request["target"],"policy_version":policy.ref.policy_version,
            "rule_results":request["rule_results"],"execution_status":"skipped","condition_status":"needs_review",
            "judgment":{"value":None,"treatment":None},"model_result":None,"error":None,
            "reasons":["mock 모드에서는 이미지 관찰을 추정하지 않습니다."]}

    def is_retryable(self, result: dict[str, Any]) -> bool:
        return _error_code(result) in _MOCK_RETRYABLE

    def close(self) -> None:
        pass

    def classify_school(self, request: dict[str, Any]) -> dict[str, Any]:
        return {"request_id": request["request_id"], "condition_id": "school_official",
                "execution_status": "skipped", "condition_status": "needs_review",
                "model_result": None, "reason": "mock 모드에서는 모호한 기관 유형을 추정하지 않습니다."}


def _row(request: dict[str, Any], target: dict[str, Any]) -> dict[str, Any] | None:
    for bundle in request.get("documents", []):
        extraction = bundle.get("extraction", {})
        if (extraction.get("document_id"), extraction.get("extraction_run_id")) != (
            target["document_id"], target["extraction_run_id"]
        ):
            continue
        return next((r for r in extraction.get("tables", []) if r.get("id") == target.get("item_id")), None)
    return None


def _payment_request_with_optional_months(request):
    """Allow older Document AI table rows to reach the pinned J7 verifier."""
    original = request.get("documents")
    if not isinstance(original, list):
        return request
    documents = []
    for bundle in original:
        extraction = bundle.get("extraction") if isinstance(bundle, dict) else None
        tables = extraction.get("tables") if isinstance(extraction, dict) else None
        if not isinstance(tables, list) or not all(isinstance(row, dict) for row in tables):
            documents.append(bundle)
            continue
        rows = [row if "payment_month" in row else {**row, "payment_month": None} for row in tables]
        documents.append({**bundle, "extraction": {**extraction, "tables": rows}})
    return {**request, "documents": documents}


def packaged_scenario_profile(policy_version: str) -> bool:
    """decision-ai가 이 규정 버전을 학자금 외 시나리오의 패키지 프로필(예: 차량 VH-DESIGN-…)로 갖는지.

    그런 정책은 decision-ai의 질문·조항을 그대로 쓰므로 버전명을 바꿀 수 없다(#127). decision-ai가
    없으면(mock·CI) False: 실제 클라이언트는 decision-ai 없이 만들어지지 않는다."""
    try:
        from decision_ai.criteria import profile_for
    except ImportError:
        return False
    profile = profile_for(policy_version)
    return profile is not None and profile.scenario_id != "tuition"


_DISTRIBUTION = "skala-decision-ai"


def _installed_version() -> str:
    """decision-ai commit from the install record (like extract_document_ai.installed_commit)."""
    dist = metadata.distribution(_DISTRIBUTION)
    commit = json.loads(dist.read_text("direct_url.json") or "{}").get("vcs_info", {}).get("commit_id")
    return commit or dist.version


class DecisionAiClient:
    """decision_ai.decide with JevClient.from_env(), imported in-process. Only with
    DECISION_CLIENT=jev; decision-ai is not a backend dependency yet, so this is code only.

    J5 uses the worker's selected runtime policy and calculation plan. No separate
    packaged policy or version alias is substituted for the selected BE policy."""

    def __init__(self) -> None:
        try:
            import decision_ai
        except ImportError as e:
            raise DecisionClientError("DECISION_CLIENT_UNAVAILABLE", "decision-ai is not installed") from e
        if not hasattr(decision_ai, "ConditionPlan"):
            raise DecisionClientError("DECISION_CLIENT_UNAVAILABLE", "decision-ai does not support runtime condition plans")
        try:
            self._client = decision_ai.JevClient.from_env()  # reads TYPESAFE_API_KEY
        except decision_ai.JevError as e:
            # Only the class name: the message is the library's and is not needed to fix this.
            raise DecisionClientError("DECISION_CLIENT_UNAVAILABLE", f"Jev client not created ({type(e).__name__})") from None
        self._lib = decision_ai
        self.provenance = {"library": _installed_version(), "sdk": metadata.version("typesafe-sdk"),
            "item_adapter": ADAPTER_VERSION, "condition_adapter": CONDITION_VERSION,
                           "tuition_document_adapter": TUITION_JEV_VERSION,
            "observation_adapter": RuntimeObservationProvider.VERSION}
        # review_results.decision_client_version is varchar(64). Full provenance stays in inputs.
        self.version = "jev-" + hashlib.sha256(json.dumps(self.provenance,sort_keys=True).encode()).hexdigest()[:32]

    def decide(self, request: dict[str, Any], *, policy: LoadedPolicy | None = None,
               plan: CalculationPlan | None = None) -> dict[str, Any]:
        if policy is None:
            raise PolicyValidationError("판단에는 BE가 선택한 실행 정책이 필요합니다.")
        if request.get("policy_version") != policy.ref.policy_version:
            raise PolicyValidationError("판단 요청과 BE 선택 정책의 문맥이 다릅니다.")
        if request.get("condition_id") == "item_class":
            if plan is None or request["condition_id"] != plan.classification_condition_id:
                raise PolicyValidationError("항목 판단과 선택 계산 계획의 문맥이 다릅니다.")
            provider = RuntimePolicyProvider(policy, plan)
        else:
            condition = next((c for c in policy.definition.conditions if c.id == request.get("condition_id")), None)
            if condition is None or condition.method == "code" or condition.decision is None:
                raise PolicyValidationError("선택 정책에 요청한 AI 조건 해석이 없습니다.")
            # 정책 버전이 decision-ai가 패키지로 가진 학자금 외 시나리오 프로필(예: 차량 VH-DESIGN-…, #127)이면
            # 그 프로필의 질문·조항으로 판단한다. 학자금 J1·J4 경로와 BE 주입 계획은 학자금 질문이라 쓰지 않는다.
            packaged = self._packaged_scenario(policy)
            if not packaged and uses_tuition_jev(condition.id, condition.method):
                # application_term은 BE 학자금 J4 경로 전용 문맥(#157)이라 decision-ai 공통 요청 검증에서는 뺀다.
                context = {k: v for k, v in (request.get("context") or {}).items() if k != "application_term"}
                self._lib.CommonDecisionRequest.model_validate({**request, "context": context})
                return classify_approved_document(request, self._client)
            provider = None if packaged else RuntimeConditionProvider(policy)

        if request["condition_id"] == "payment_status":
            request = _payment_request_with_optional_months(request)
        model = self._lib.CommonDecisionRequest.model_validate(request)
        return self._lib.decide(model, provider=provider, client=self._client).model_dump(mode="json")

    def _packaged_scenario(self, policy: LoadedPolicy) -> bool:
        return packaged_scenario_profile(policy.ref.policy_version)

    def observe(self, request, *, policy):
        if request.get("condition_id") not in {"readability"} or request.get("policy_version")!=policy.ref.policy_version:
            raise PolicyValidationError("기술 관찰 요청과 정책이 다릅니다.")
        model=self._lib.CommonDecisionRequest.model_validate(request)
        return self._lib.decide(model,provider=RuntimeObservationProvider(policy),client=self._client).model_dump(mode="json")

    def is_retryable(self, result: dict[str, Any]) -> bool:
        return self._lib.is_retryable_error(_error_code(result))

    def close(self) -> None:
        self._client.close()

    def classify_school(self, request: dict[str, Any]) -> dict[str, Any]:
        """RAG에 정의된 J3 Choice를 기존 Decision AI JevClient로 실행한다.

        공통 decide()의 J5 정책 공급자와 분리하며 학교 동일성이나 적격성을 확정하지 않는다.
        """
        base = {"request_id": request["request_id"], "condition_id": "school_official",
                "target": request["target"], "policy": request["policy"],
                "criteria_version": request["criteria_version"]}
        try:
            answer = self._client.classify(
                state=request["state"], instructions=request["instructions"],
                options=request["options"], question_id="school_official",
            )
        except self._lib.JevError as e:
            return {**base, "execution_status": "failed", "condition_status": "error", "model_result": None,
                    "error": {"code": e.code, "retryable": self._lib.is_retryable_error(e.code)}}
        uncertain = (answer.confidence is None or answer.confidence < request["confidence_threshold"]
                     or answer.choice == request["unknown_option"])
        return {**base, "execution_status": "completed", "condition_status": "needs_review" if uncertain else "classified",
                "judgment": {"value": None if uncertain else answer.choice},
                "model_result": {"kind": "choice", **answer.model_dump(mode="json")},
                "reason": "기관 유형 후보입니다. 학교 동일성·최종 지원 적격성은 확정하지 않습니다."}


def make_decision_client(kind: str) -> DecisionClient:
    if kind == "jev":
        return DecisionAiClient()
    return MockDecisionClient()
