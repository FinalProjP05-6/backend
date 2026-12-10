"""Shared Jev evidence preparation for tuition J1 and J4."""

import re

from app.worker.automatic_context import SENSITIVE
from app.worker.jev_questions import runtime_questions
from app.worker.tuition_condition_evidence import document_type_evidence

POLICY_VERSION = "TUITION-AUTOMATIC-JEV-v1-draft"
CONDITIONS = frozenset({"document_kind", "term_regular"})
VERSION = "tuition-document-jev-v1"
# The Jev path is chosen by the condition's own method, not by the policy version name: a policy
# republished under a new version (HR policy editing, backend #121) keeps its J1·J4 Jev path.
JEV_METHOD = "code+jev"


def uses_tuition_jev(condition_id, method):
    return method == JEV_METHOD and condition_id in CONDITIONS

J1_SIGNAL = re.compile(r"납입|납부|수납|영수증|고지서|증명서|확인서|확인증|재학|가족관계|소득세법시행령")
J1_FOOTER = re.compile(r"연말정산.*사용할수없|간소화서비스|증명서를사용하시|영수증을대체|증명서로사용가능")
J1_CONFIRMATION_TITLE = re.compile(
    r"(?:20\d{2}(?:학년도|년도|년)?(?:제?[12]학기)?)?"
    r"(?:등록금(?:납부|납입)확인(?:서|증)|등록금및기타(?:납부금확인서|경비납부확인서))[.]?"
)
J4_SIGNAL = re.compile(r"학기|하계|동계|계절|학점은행|대학원|semester|spring|fall|autumn|summer|winter",
                       re.IGNORECASE)
J4_NUMBER = re.compile(r"(?<!\d)([12])학기|(?:19|20)\d{2}[-/]([12])(?![\d./-])"
                       r"|\b([12])(?:st|nd)\s+semester\b", re.IGNORECASE)


def _identifier_left(texts):
    from decision_ai.transmission import leaked_identifiers

    return bool(leaked_identifiers(texts))


def reviewed_lines(extraction, allowed_ids=None):
    """Enforce source identity and omit lines matching the existing sensitive-text filter."""
    return {
        entry["id"]: entry["text"]
        for entry in extraction.get("evidence", [])
        if entry.get("document_id") == extraction["document_id"]
        and (allowed_ids is None or entry["id"] in allowed_ids)
        and isinstance(entry.get("text"), str) and 0 < len(entry["text"].strip()) <= 600
        and not SENSITIVE.search(re.sub(r"\s+", "", entry["text"]))
    }


def pick_lines(safe, signal, preferred=()):
    keys = list(dict.fromkeys([*preferred, *(key for key, text in safe.items()
                                            if signal.search(re.sub(r"\s+", "", text))
                                            or signal.search(text))]))
    selected = {}
    size = 0
    for key in keys:
        if key in safe and len(selected) < 36 and size + len(safe[key]) <= 4800:
            selected[key] = safe[key]
            size += len(safe[key])
    return selected


def choice_result(client, condition, *, question, choices, state, evidence_refs, threshold, guard=None,
                  corroborates=None):
    from decision_ai import JevError

    if not evidence_refs:
        return {"status": "skipped", "reason": "no_reviewed_evidence", "api_calls": 0}
    try:
        answer = client.classify(state=state, instructions=question, options=list(choices),
                                 question_id=condition, criteria=choices)
    except JevError as error:
        if error.code in {"connection_error", "authentication_error", "permission_denied", "model_unavailable"}:
            raise
        return {"status": "error", "reason": error.code, "api_calls": 1}
    decision_basis = None
    if answer.choice in {"unknown", "판단 불가"}:
        reason = "model_unknown"
    elif guard is not None and not guard(answer.choice):
        reason = "term_evidence_missing_or_conflicting"
    elif answer.confidence < threshold:
        if corroborates is not None and corroborates(answer.choice):
            reason = None
            decision_basis = "model_agrees_with_verified_ocr"
        else:
            reason = "confidence_below_threshold"
    else:
        reason = None
        decision_basis = "model"
    return {"status": "review" if reason else "classified", "reason": reason,
            "judgment": None if reason else answer.choice, "model": answer.model_dump(mode="json"),
            "evidence_refs": list(evidence_refs), "api_calls": 1, "decision_basis": decision_basis}


def confirmation_title_matches(title, choice):
    return choice == "alternative_payment_confirmation" and bool(
        J1_CONFIRMATION_TITLE.fullmatch(re.sub(r"\s+", "", title))
    )


def term_guard(excerpts, choice, verified_semester=None):
    matches = {int(a or b or c) for text in excerpts
               for a, b, c in J4_NUMBER.findall(text) + J4_NUMBER.findall(re.sub(r"\s+", "", text))}
    if len(matches) > 1:
        return False
    text = "\n".join(excerpts)
    keywords = {
        "summer_session": r"하계|여름\s*계절|summer\s*(?:session|semester)",
        "winter_session": r"동계|겨울\s*계절|winter\s*(?:session|semester)",
        "graduate_term": r"대학원",
        "credit_bank_term": r"학점\s*은행",
    }
    explicit = {value for value, pattern in keywords.items() if re.search(pattern, text, re.IGNORECASE)}
    if len(explicit) > 1:
        return False
    if choice in keywords:
        return choice in explicit
    number = int(choice[-1])
    if verified_semester is not None:
        return not explicit and verified_semester == number and (not matches or matches == {number})
    names = r"봄학기|spring\s*semester" if number == 1 else r"가을학기|(?:fall|autumn)\s*semester"
    return not explicit and (matches == {number} or (not matches and bool(re.search(names, text, re.I))))


def verified_semester_field(fields, safe):
    """Recognize a verified term label and value, including separate OCR cells."""
    term = fields.get("semester") or {}
    value = term.get("normalized_value")
    refs = term.get("evidence_refs") or []
    if (term.get("status") != "extracted" or type(value) is not int or value not in (1, 2)
            or not refs or not all(ref in safe for ref in refs)):
        return None
    texts = [re.sub(r"\s+", "", safe[ref]) for ref in refs]
    explicit = {int(a or b or c) for text in texts for a, b, c in J4_NUMBER.findall(text)}
    if explicit == {value} or (
        not explicit and str(value) in texts
        and any(re.fullmatch(r"(?:\d+[.]?)?(?:년도및|수납|해당|납부)?학기(?:분)?", text) for text in texts)
    ):
        return value
    return None


def j1_material(extraction, safe):
    headings = [key for key in document_type_evidence(extraction) if key in safe]
    title = " ".join(safe[key] for key in headings if not re.search(r"소득세법|교육비\s*부담액", safe[key]))
    selected = pick_lines({key: text for key, text in safe.items()
                           if not J1_FOOTER.search(re.sub(r"\s+", "", text))}, J1_SIGNAL, headings)
    return title, selected


def j4_material(review, safe):
    fields = review.get("fields", {})
    term_refs = [key for name in ("academic_year", "semester")
                 for key in fields.get(name, {}).get("evidence_refs", [])]
    selected = pick_lines(safe, J4_SIGNAL, term_refs)
    return verified_semester_field(fields, selected), selected


def evaluate_j1(client, extraction, safe):
    title, selected = j1_material(extraction, safe)
    question = runtime_questions().document_kind
    return choice_result(client, "document_kind", question=question.ask, choices=question.options,
                         state={"title": title, "excerpts": list(selected.values())},
                         evidence_refs=selected, threshold=question.confidence_threshold,
                         corroborates=lambda choice: confirmation_title_matches(title, choice))


def evaluate_j4(client, review, safe):
    semester, selected = j4_material(review, safe)
    excerpts = list(selected.values())
    state = {"excerpts": excerpts}
    if semester is not None:
        state["verified_semester"] = semester
    question = runtime_questions().term_regular
    return choice_result(client, "term_regular", question=question.ask, choices=question.options,
                         state=state, evidence_refs=selected, threshold=question.confidence_threshold,
                         guard=lambda choice: term_guard(excerpts, choice, semester),
                         corroborates=lambda choice: semester is not None and choice == f"semester_{semester}")


def classify_approved_document(request, client):
    """Run the selected Choice from approved evidence and return the common worker result."""
    from decision_ai import JevError, is_retryable_error

    condition = request["condition_id"]
    if condition not in CONDITIONS:
        raise ValueError("Unsupported tuition document condition")
    question = getattr(runtime_questions(), condition)
    result = {
        **{key: request[key] for key in ("request_id", "condition_id", "target", "policy_version", "rule_results")},
        "schema_version": "decision-common-result-v2-draft",
        "execution_status": "skipped",
        "condition_status": "needs_review",
        "judgment": {"value": None, "treatment": None},
        "model_result": None,
        "document_evidence_refs": [],
        "criteria_version": f"{VERSION}:{condition}",
        "prompt_version": question.prompt_version,
        "reasons": ["EXTERNAL_TEXT_APPROVAL_REQUIRED"],
        "error": None,
    }
    context = request["context"]
    origin = context.get("text_origin")
    # auto_masked: 업로드 자동 발췌(사람 검토 아님, backend #151·decision-ai #113).
    if not (((context.get("external_text_reviewed") is True and origin in {"deidentified", "synthetic"})
             or origin == "auto_masked")
            and context.get("readability") == "readable"):
        return result
    if any(rule["status"] == "fail" for rule in request["rule_results"]):
        return result | {"reasons": ["INITIAL_CHECK_FAILED"]}
    bundle, = request["documents"]
    extraction, review = bundle["extraction"], bundle["review"]
    identity = {key: extraction[key] for key in ("document_id", "extraction_run_id")}
    if (request["target"] != {"kind": "document", **identity}
            or any(review.get(key) != value for key, value in identity.items())
            or not extraction.get("source_sha256") or extraction["source_sha256"] != review.get("source_sha256")
            or extraction.get("extraction_status") != "completed"
            or (review.get("followup") or {}).get("action") == "reject_and_request_reupload"):
        return result | {"reasons": ["DOCUMENT_NOT_READY"]}
    approved = {
        ref["evidence_id"] for ref in context.get("evidence_refs", [])
        if all(ref.get(key) == value for key, value in identity.items())
    }
    term = context.get("application_term")
    if condition == "term_regular" and term is not None:
        # 규칙 확인 필요를 Jev가 대신할 때(#157) 신청과 다른 문서를 통과시키지 않는다.
        if not isinstance(term, dict) or type(term.get("semester")) is not int:
            return result | {"reasons": ["APPLICATION_TERM_REQUIRED"]}
        year = (review.get("fields") or {}).get("academic_year") or {}
        if (year.get("status") == "extracted" and type(term.get("academic_year")) is int
                and year.get("normalized_value") != term["academic_year"]):
            return result | {"reasons": ["TERM_YEAR_MISMATCH"]}
    safe = reviewed_lines(extraction, approved)
    if origin == "auto_masked" and _identifier_left(safe.values()):
        # 자동 발췌에 식별자 패턴이 남아 있으면 보내지 않는다(decision-ai #113 재검사와 같은 기준).
        return result | {"reasons": ["AUTO_MASKED_IDENTIFIER_LEFT"]}
    try:
        decision = evaluate_j1(client, extraction, safe) if condition == "document_kind" else evaluate_j4(
            client, review, safe
        )
    except JevError as error:
        decision = {"status": "error", "reason": error.code}
    status, reason = decision["status"], decision.get("reason")
    if status == "skipped":
        return result | {"reasons": [reason]}
    if status == "error":
        return result | {
            "execution_status": "failed", "condition_status": "error",
            "reasons": ["JEV_EXECUTION_FAILED"], "error": {"code": reason, "retryable": is_retryable_error(reason)},
        }
    if (condition == "term_regular" and isinstance(term, dict) and status == "classified"
            and decision["judgment"] != f"semester_{term.get('semester')}"):
        # 신청 학기와 다른 학기로 확정하면 통과로 쓰지 않는다(HR 확인).
        status, decision = "needs_review", {**decision, "decision_basis": "TERM_SEMESTER_MISMATCH"}
    return result | {
        "execution_status": "completed",
        "condition_status": "classified" if status == "classified" else "needs_review",
        "judgment": {"value": decision["judgment"], "treatment": None},
        "model_result": {"kind": "choice", **decision["model"]},
        "document_evidence_refs": [{**identity, "evidence_id": key} for key in decision["evidence_refs"]],
        "reasons": [decision["decision_basis"] or reason],
    }
