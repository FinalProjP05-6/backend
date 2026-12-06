"""Source evidence for tuition document type and application-period checks."""

import re


_TITLE = re.compile(
    r"(?:20\d{2}(?:학년도|년도|년)?(?:제?[12]학기)?)?(?:재학생)?"
    r"(?:등록금(?:납입|납부|수납)?(?:영수증|확인서|확인증|증명서)"
    r"|등록금및기타(?:납부금확인서|경비납부확인서)|등록사실확인서"
    r"|(?:교육비(?:\(등록금\))?)?납입[증중]명서|납입확인서|납입금증명서|등록금납입표)[.]?"
)


def document_type_evidence(extraction):
    """Return OCR references for a title without independently reclassifying it."""
    headings = []
    tax_support = []
    for line in extraction.get("evidence", []):
        if line.get("document_id") != extraction["document_id"] or not line.get("id"):
            continue
        text = re.sub(r"\s+", "", line.get("text") or "")
        box, height = line.get("bbox"), line.get("image_height")
        if (line.get("page") == 1 and type(height) in (int, float) and height > 0
                and isinstance(box, (list, tuple)) and len(box) == 4
                and all(type(coordinate) in (int, float) for coordinate in box)
                and box[1] <= height * .35):
            headings.append((line["id"], text, box))
        if re.search(r"소득세법시행령|교육비부담액", text):
            tax_support.append(line["id"])
    title = next(([key] for key, text, _ in headings if _TITLE.fullmatch(text)), [])
    if not title:
        for _, _, anchor in headings:
            center = (anchor[1] + anchor[3]) / 2
            row = sorted(
                (item for item in headings if abs((item[2][1] + item[2][3]) / 2 - center)
                 <= (anchor[3] - anchor[1]) / 2),
                key=lambda item: item[2][0],
            )
            for start in range(len(row)):
                for stop in range(start + 2, min(start + 7, len(row)) + 1):
                    group = row[start:stop]
                    if _TITLE.fullmatch("".join(text for _, text, _ in group)):
                        return [key for key, _, _ in group] + (
                            tax_support[:1] if extraction.get("document_type") == "education_tax_certificate" else []
                        )
    return title + (tax_support[:1] if extraction.get("document_type") == "education_tax_certificate" else [])


def scoped_tax_term(extraction, fields, application_period):
    """Use Document AI's selected tax row only for the two application-period facts."""
    if extraction.get("document_type") != "education_tax_certificate":
        return {}
    if not {"academic_year", "semester"} <= application_period.keys():
        return {}
    if not 1900 <= application_period["academic_year"] <= 2099:
        return {}
    if (fields.get("semester") or {}).get("status") != "conflict":
        return {}
    if (fields.get("academic_year") or {}).get("status") == "extracted" and fields["academic_year"].get(
        "normalized_value"
    ) != application_period["academic_year"]:
        return {}
    try:
        from document_ai.review import review_extraction
    except ModuleNotFoundError as error:
        if error.name != "document_ai":
            raise
        return {}
    period = {name: application_period[name] for name in ("academic_year", "semester")}
    scoped = review_extraction(extraction, application_period=period)["fields"]
    month = scoped.get("payment_month") or {}
    if month.get("status") != "extracted" or month.get("method") != "selected_application_period_row":
        return {}
    evidence = {line["id"] for line in extraction["evidence"]
                if line.get("document_id") == extraction["document_id"]}
    month_evidence = set(month.get("evidence_refs", []))
    if not month_evidence or not month_evidence <= evidence:
        return {}
    term = {name: scoped.get(name, {}) for name in period}
    if any(field.get("status") != "extracted" or field.get("normalized_value") != period[name]
           or not field.get("evidence_refs") or not set(field["evidence_refs"]) <= month_evidence
           for name, field in term.items()):
        return {}
    return term
