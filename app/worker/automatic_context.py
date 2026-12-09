"""Select condition evidence within a caller-reviewed, source-bound document scope.

Selection is mechanical. No missing fact, readability or outbound approval is inferred.
"""
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

VERSION = 'automatic-context-v2-linked-evidence'
TEXT_CONDITIONS = frozenset({'document_kind','school_official','term_regular','scholarship_class','payment_status'})
IMAGE_CONDITIONS = frozenset({'readability'})
PATTERNS = {
    'document_kind': r'교육비납입|등록금.*확인|등록금납입|납입금증명|등록사실확인|수납영수|(?:납부|납입|수납).*?(?:확인합니다|증명합니다)',
    'school_official': r'대학교|전문대|대학원|고등학교|평생교육|학점은행|어학|언어과정',
    'term_regular': r'학기|정규|계절|하계|동계|특별과정|어학|언어과정',
    'scholarship_class': r'장학|감면|학비보조|직접지급|대출|환불|근로',
    'payment_status': r'납부|납입|수납|완납|미납|영수|고지|청구|등록완료',
}
# Defense in depth only. This filter does not establish deidentification.
SENSITIVE = re.compile(r'성명|학번|주민|생년|주소|전화|계좌|사업자|확인번호|진위확인|https?://|[0-9]{7,}')


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class TextApproval(StrictModel):
    evidence_ids: list[str] = Field(default_factory=list, max_length=100)
    # auto_masked: 업로드 자동 사전 검사가 개인정보 줄을 뺀 발췌(사람 검토 아님, decision-ai #113).
    text_origin: Literal['synthetic','deidentified','auto_masked'] | None
    external_text_reviewed: bool
    readability: Literal['readable','unreadable']


class ImageApproval(StrictModel):
    evidence_ids: list[str] = Field(min_length=1, max_length=12)
    page: int = Field(ge=1,le=3)
    render_size: list[int] = Field(min_length=2,max_length=2)
    region: list[int] = Field(min_length=4,max_length=4)
    redactions: list[list[int]] = Field(default_factory=list, max_length=100)
    image_origin: Literal['synthetic','deidentified'] | None
    external_image_reviewed: bool
    region_confirmed: bool

    @model_validator(mode='after')
    def valid_region(self):
        w,h=self.render_size;x0,y0,x1,y1=self.region
        if not (1<=w<=16000 and 1<=h<=16000 and 0<=x0<x1<=w and 0<=y0<y1<=h):
            raise ValueError('Invalid reviewed image region')
        for box in self.redactions:
            if len(box)!=4 or any(type(v) is not int for v in box) or not (0<=box[0]<box[2]<=w and 0<=box[1]<box[3]<=h):
                raise ValueError('Invalid redaction region')
        return self


class DocumentApproval(StrictModel):
    target: dict[str,str]
    policy: dict[str,str]
    bundle_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    submission_id: str = Field(min_length=1)
    text: TextApproval | None = None
    # Accept historic seal entries for parsing only; material preparation rejects them.
    images: dict[Literal['readability','doc_seal'],ImageApproval] = Field(default_factory=dict)

    @model_validator(mode='after')
    def target_and_duplicates(self):
        if set(self.target)!={'document_id','extraction_run_id'} or any(not v.strip() for v in self.target.values()):
            raise ValueError('Invalid approval document identity')
        if set(self.policy)!={'program_code','policy_version','policy_sha256'}:
            raise ValueError('Invalid approval policy identity')
        groups=([self.text.evidence_ids] if self.text else [])+[i.evidence_ids for i in self.images.values()]
        if any(len(ids)!=len(set(ids)) for ids in groups):
            raise ValueError('Duplicate approved evidence')
        return self


def build_text_context(condition_id,bundle,approval,*,method=None):
    if condition_id not in TEXT_CONDITIONS or approval is None or approval.text is None:
        return {}
    from app.worker.evidence_selection import select_evidence
    spec=approval.text;extraction=bundle['extraction']
    from app.worker.tuition_jev import j1_material, j4_material, reviewed_lines, uses_tuition_jev
    # Same choice as the decision path (app/worker/decision.py): the condition's method, not the version.
    if uses_tuition_jev(condition_id, method):
        safe = reviewed_lines(extraction, set(spec.evidence_ids))
        _, selected = j1_material(extraction, safe) if condition_id == "document_kind" else j4_material(
            bundle["review"], safe
        )
        identity = {key: extraction[key] for key in ("document_id", "extraction_run_id")}
        return {
            "evidence_refs": [{**identity, "evidence_id": key} for key in selected],
            "readability": spec.readability,
            "text_origin": spec.text_origin,
            "external_text_reviewed": spec.external_text_reviewed,
        }
    selected=select_evidence(condition_id,bundle,spec.evidence_ids,PATTERNS[condition_id],SENSITIVE,
                             value_rows_only=spec.text_origin=='auto_masked')
    identity={k:extraction[k] for k in ('document_id','extraction_run_id')}
    context={'evidence_refs':[{**identity,'evidence_id':e['id']} for e in selected],
        'readability':spec.readability,'text_origin':spec.text_origin,
        'external_text_reviewed':spec.external_text_reviewed}
    if condition_id=='document_kind':
        # Select a title-like line rather than the prioritized completion assertion.
        title=next((e['text'] for e in selected if re.search(r'확인서|증명서|영수증',re.sub(r'\s+','',e['text']))), '')
        context['title']=title[:300]
    return context
