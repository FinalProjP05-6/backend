"""Select complete, approved OCR evidence groups without inventing field values."""
import re

from app.corrections import CORRECTION_METHOD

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


# Conditions and fields where Decision AI takes an HR-corrected value (decision-ai #102:
# HR_CORRECTION_CONDITIONS x its FIELD_NAMES). Anywhere else a corrected field's OCR lines stay
# out, because Jev would see the old OCR text without the HR value.
# tests/evidence_context/test_selection.py checks this against the pinned decision-ai.
CORRECTION_FIELDS = {
    'term_regular': frozenset({'academic_year', 'semester'}),
    'scholarship_class': frozenset({'scholarship_reduction', 'scholarship_direct', 'academic_year', 'semester'}),
    'payment_status': frozenset({'paid_amount', 'actual_paid_amount', 'academic_year', 'semester',
                                 'payment_date'}),
}


def _confirmed(condition_id, name, field, reviewed):
    """'same' or 'corrected' when the field's source lines can go out with the condition, else None.

    'same': the reviewed value equals the extracted one.
    'corrected': an HR correction (app/corrections.py) that kept the same source lines and value
    type, for a condition and field where Decision AI takes the HR value beside the OCR text
    (CORRECTION_FIELDS). Selection stays inside the approved IDs either way.
    """
    if not (isinstance(field, dict) and isinstance(reviewed, dict)
            and field.get('status') == reviewed.get('status') == 'extracted'
            and field.get('normalized_value') is not None
            and reviewed.get('normalized_value') is not None
            and field.get('unit') == reviewed.get('unit')
            and bool(field.get('evidence_refs'))
            and set(field['evidence_refs']) == set(reviewed.get('evidence_refs', []))):
        return None
    if field['normalized_value'] == reviewed['normalized_value']:
        return 'same'
    if (name in CORRECTION_FIELDS.get(condition_id, ())
            and reviewed.get('method') == CORRECTION_METHOD and reviewed.get('corrected') is True
            and type(field['normalized_value']) is type(reviewed['normalized_value'])):
        return 'corrected'
    return None


# 금액·날짜·학기와 납부 상태 낱말만으로 된 줄.
VALUE_LINE = re.compile(r'(?:[\d.,/\-()년월일원:：]|학기|차|납부|납입|수납|완납|미납|분납)+')


def select_evidence(condition_id, bundle, approved_ids, pattern, sensitive, *, value_rows_only=False):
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
        confirmed = _confirmed(condition_id, name, field, reviewed.get(name))
        # A corrected field's lines were not held back before it could be selected, so a group
        # that does not fit leaves them to the keyword paths as before.
        if confirmed and not add_group(field['evidence_refs']) and confirmed == 'same':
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
                    row_refs = row['evidence_refs']
                    if value_rows_only:
                        # auto_masked(#152 리뷰): 행 전체가 아니라 금액·날짜·납부 문구 줄만 보낸다.
                        # 이름 셀처럼 다른 글자가 든 줄은 빼고, 남은 줄이 없으면 금액 셀만 보낸다.
                        row_refs = [ref for ref in row_refs if ref in safe
                                    and VALUE_LINE.fullmatch(re.sub(r'\s+', '', safe[ref]['text']))]
                    add_group(row_refs + cell['evidence_refs'])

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
            if value_rows_only:
                # auto_masked(#152 리뷰): 장학 명칭·금액·날짜 줄만 보낸다. 이름 셀 등 다른 줄은 뺀다.
                refs = [ref for ref in refs if ref in safe and (
                    VALUE_LINE.fullmatch(re.sub(r'\s+', '', safe[ref]['text']))
                    or re.search(pattern, re.sub(r'\s+', '', safe[ref]['text'])))]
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
            if _confirmed(condition_id, name, field, reviewed.get(name)):
                add_group(field['evidence_refs'])
    return selected
