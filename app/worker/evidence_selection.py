"""Select complete, approved OCR evidence groups without inventing field values."""
import re

MAX_REFS = 48
MAX_TEXT = 6000
FIELD_NAMES = {
    'document_kind': (),
    'school_official': ('school_name', 'school_type', 'course_type'),
    'term_regular': ('academic_year', 'semester', 'course_type'),
    'scholarship_class': ('scholarship_reduction', 'scholarship_direct'),
    'payment_status': ('paid_amount', 'actual_paid_amount', 'academic_year', 'semester', 'payment_date'),
}
SCOPE_FIELDS = ('academic_year', 'semester')
CERTIFICATE = re.compile(r'위와같이|상기.*(?:납부|납입|수납)|(?:납부|납입|수납).*?(?:확인합니다|증명합니다|완료)|완납')


def _confirmed(field, reviewed):
    return (isinstance(field, dict) and isinstance(reviewed, dict)
            and field.get('status') == reviewed.get('status') == 'extracted'
            and field.get('normalized_value') is not None
            and field.get('normalized_value') == reviewed.get('normalized_value')
            and field.get('unit') == reviewed.get('unit')
            and bool(field.get('evidence_refs'))
            and set(field['evidence_refs']) == set(reviewed.get('evidence_refs', [])))


# Decision AI가 HR 정정값을 받는 조건(decision-ai #102 context.HR_CORRECTION_CONDITIONS). 다른 조건은
# 정정된 필드를 지금처럼 고르지 않는다(학교 유형은 정정 학교명을 판단에 쓰지 않는다).
HR_CORRECTION_CONDITIONS = frozenset({'term_regular', 'scholarship_class', 'payment_status'})


def _hr_corrected(condition_id, field, reviewed):
    """HR이 원본을 보고 값만 고친 필드(backend #139 계약). 원문 근거는 최초 추출 그대로라 그 근거 줄을 고른다.

    고른 줄은 OCR 원문이고, 정정값은 Decision AI가 `hr_value`로 따로 표시한다. 승인 범위 밖 줄은 늘리지 않는다."""
    return (condition_id in HR_CORRECTION_CONDITIONS
            and isinstance(field, dict) and isinstance(reviewed, dict)
            and reviewed.get('method') == 'hr_correction' and reviewed.get('corrected') is True
            and field.get('status') == reviewed.get('status') == 'extracted'
            and field.get('normalized_value') is not None and reviewed.get('normalized_value') is not None
            and type(field.get('normalized_value')) is type(reviewed.get('normalized_value'))
            and bool(field.get('evidence_refs'))
            and set(field['evidence_refs']) == set(reviewed.get('evidence_refs', [])))


def select_evidence(condition_id, bundle, approved_ids, pattern, sensitive):
    """All-or-none field/row groups; never expand the caller's approved scope.

    There is deliberately no nearby-line search: page proximity does not prove
    that a value belongs to a scholarship or a payment period.
    """
    extraction = bundle['extraction']
    review = bundle.get('review', {})
    evidence = extraction.get('evidence', [])
    approved = set(approved_ids)
    safe = {}
    for entry in evidence:
        text = entry.get('text')
        if (entry.get('id') in approved and isinstance(text, str)
                and 0 < len(text.strip()) and len(text) <= 600
                and not sensitive.search(re.sub(r'\s+', '', text))):
            safe[entry['id']] = entry
    selected = []
    selected_ids = set()
    incomplete_ids = set()
    chars = 0

    def add_group(ids):
        nonlocal chars
        ids = list(dict.fromkeys(ids))
        if not ids or any(ref not in safe for ref in ids):
            return False
        new = [ref for ref in ids if ref not in selected_ids]
        size = sum(len(safe[ref]['text']) for ref in new)
        # Reserve title space for J1's existing repeated title field.
        limit = MAX_TEXT - (300 if condition_id == 'document_kind' else 0)
        if len(selected) + len(new) > MAX_REFS or chars + size > limit:
            return False
        selected.extend(safe[ref] for ref in new)
        selected_ids.update(new)
        chars += size
        return True

    fields = extraction.get('fields', {})
    reviewed = review.get('fields', {})
    for name in FIELD_NAMES[condition_id]:
        field = fields.get(name)
        if _confirmed(field, reviewed.get(name)) or _hr_corrected(condition_id, field, reviewed.get(name)):
            if not add_group(field['evidence_refs']):
                incomplete_ids.update(field['evidence_refs'])

    if condition_id == 'payment_status':
        assertion = re.compile(r'(?:교육비를?지출|등록(?:하였|한사실|을필하)).{0,35}(?:증명합니다|확인합니다|확인함)')
        payment_confirmation = re.compile(
            r'위와같이(?:본대학교)?(?:등록금[을를]|교육비를|수업료를)?'
            r'(?:납부|납입|수납|남입)(?:하였|했)음을(?:확인|증명)(?:합니다|함)[.]?$'
        )
        dated_label = re.compile(r"(?:등록|납부|수납|발급)(?:일자|년월일|연월일|일)[:：]?\d{4}[년./-]\d{1,2}[월./-]\d{1,2}일?\.?$")
        uncertain_dates = {ref for source in (fields, reviewed)
                           for key in ("payment_date", "issue_date", "payment_month")
                           for field in [source.get(key) or {}] if field.get("status") != "extracted"
                           for ref in field.get("evidence_refs", [])}
        for ref, entry in safe.items():
            compact = re.sub(r'\s+', '', entry['text'])
            if ref not in incomplete_ids and (
                assertion.search(compact) or payment_confirmation.search(compact)
                or (ref not in uncertain_dates and dated_label.fullmatch(compact))
            ):
                add_group([ref])
        for row in extraction.get('tables', []):
            if row.get('kind') != 'detail' or not row.get('payment_month'):
                continue
            for name in ('paid_amount', 'gross_education_amount', 'education_burden_amount'):
                cell = row.get('cells', {}).get(name, {})
                if cell.get('status') == 'extracted' and cell.get('evidence_refs'):
                    add_group(row['evidence_refs'] + cell['evidence_refs'])

    # A row's explicit evidence/cell links are stronger than loose keywords.
    if condition_id == 'scholarship_class':
        for row in extraction.get('tables', []):
            if not re.search(pattern, re.sub(r'\s+', '', row.get('raw_label', ''))):
                continue
            cells = list(row.get('cells', {}).values())
            if not cells or any(c.get('status') != 'extracted' or c.get('normalized_value') is None
                                or not c.get('evidence_refs') for c in cells):
                continue
            # The downstream consumer still checks reviewed/uncertain evidence.
            refs = list(row.get('evidence_refs', []))
            refs.extend(ref for cell in cells for ref in cell['evidence_refs'])
            if not add_group(refs):
                incomplete_ids.update(refs)

    matches = [entry for entry in evidence if entry.get('id') in safe and entry['id'] not in incomplete_ids
               and re.search(pattern, re.sub(r'\s+', '', entry['text']))]
    # Keep assertion text ahead of generic headers and blank form sections.
    if condition_id in {'document_kind', 'payment_status'}:
        matches.sort(key=lambda entry: not bool(CERTIFICATE.search(re.sub(r'\s+', '', entry['text']))))
    for entry in matches:
        add_group([entry['id']])

    if condition_id in {'document_kind', 'scholarship_class'}:
        for name in SCOPE_FIELDS:
            field = fields.get(name)
            if _confirmed(field, reviewed.get(name)) or _hr_corrected(condition_id, field, reviewed.get(name)):
                add_group(field['evidence_refs'])
    return selected
