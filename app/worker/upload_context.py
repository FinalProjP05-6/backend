"""Prepare minimized inputs for a new upload; no per-document operator JSON.

Enabled by REVIEW_AUTOMATIC_CONTEXT. With REVIEW_AUTO_MASKED_TEXT, lines that pass the private
filter are marked text_origin="auto_masked" (backend #151, decision-ai #113): Jev may be called
without a per-document human approval; otherwise text_origin stays null and nothing is sent. It never claims human review (external_text_reviewed stays false);
decision-ai refuses auto_masked for name comparisons and rechecks identifiers before sending.
"""
import re
from app.worker.automatic_context import (DocumentApproval,build_text_context,TEXT_CONDITIONS,
                                         IMAGE_CONDITIONS,SENSITIVE)
from app.worker.bundle import bundle_sha256

VERSION='upload-context-v5'
PRIVATE_KEY=re.compile(r'student_name|applicant_name|birth|resident|student_number|student_id|phone|account|address'
                       r'|owner|spouse|patient_name|guardian|registration_number|identification_number')
# Every other person's *_name field is private too; these name an organization or a cost item.
PUBLIC_NAMES=frozenset({'school_name','provider_name','institution_name','hospital_name','raw_name','normalized_name'})


def _is_private_field(name):
    return bool(PRIVATE_KEY.search(name)) or (name.endswith('_name') and name not in PUBLIC_NAMES)


def _text_origin():
    from app.config import settings
    return 'auto_masked' if settings.review_auto_masked_text else None


def _version():
    # Reuse key part (#151): results prepared before auto_masked was switched on are not reused after.
    return f"{VERSION}-{'auto-masked' if _text_origin() else 'unreviewed'}"
PRIVATE_LINE=re.compile(r'성명|학번|주민|생년|주소|전화|계좌|사업자|확인번호|진위확인|https?://|\bTEL\b|\d{2,4}[-)]\d{3,4}[-]\d{4}',re.I)


# 사람 이름 칸의 라벨. 필드 판독 여부와 관계없이 라벨 줄과 같은 행 바로 오른쪽·바로 아래 칸을 뺀다(#152 리뷰).
NAME_LABEL=re.compile(r'성명|(?<!학교)(?<!기관)(?<!과정)(?<!병원)(?<!상호)이름|학생명|납부자|신청인|신청자|보호자|수진자|환자명|피보험자|소유자|예금주|대표자')


def _compact(text):return re.sub(r'\s+','',text)


def _bbox(e):
    box=e.get('bbox')
    if (isinstance(box,list) and len(box)==4 and all(type(v) in (int,float) for v in box)
            and box[0]<box[2] and box[1]<box[3]):return box
    return None


_LABEL_WORDS=re.compile(r'학생|환자|신청|보호|수진|피보험|예금|대표|소유|납부|공동|성명|이름|name',re.I)
# 표 머리글 한 줄에 이름 라벨과 같이 찍히는 다른 열 이름('성명 학과 학번', #191). 이것만 남으면 값이 아니라
# 머리글이므로 아래·오른쪽 칸(이름일 수 있음)을 뺀다.
_HEADER_WORDS=re.compile(r'학과|학번|학년|학부|전공|소속|관계|성별|구분|비고|번호|생년월일|주민등록번호|주민번호|'
                         r'연락처|전화|주소|학교명?|대학교?|기관명?|과정|계열|일자|날짜|금액|순번|직위|부서')


def _inline_value(text):
    """라벨 뒤에 값이 같은 줄에 있는지('학생명: 김하늘'). 라벨만 있는 줄('성명', '성명:')이나
    여러 열 머리글을 합친 줄('성명 학과 학번')이면 False."""
    rest=re.sub(r'[\s:：·\-()\[\]/|]','',NAME_LABEL.sub('',text))
    # 라벨을 이루는 말(학생·환자·신청 등)과 다른 열 머리글은 값으로 보지 않는다. 남은 글자가 2자 이상이면 값이 같이 적힌 줄.
    rest=_HEADER_WORDS.sub('',_LABEL_WORDS.sub('',rest))
    return len(re.findall(r'[가-힣A-Za-z]',rest))>=2


def _name_neighbours(evidence):
    """이름 라벨 줄과, 같은 쪽에서 그 오른쪽 가장 가까운 칸·바로 아래 가장 가까운 칸.

    라벨 줄에 이름이 같이 적혀 있으면(라벨: 값) 그 줄만 빼고 이웃 칸은 남긴다. 이웃은 학기·날짜 같은
    다른 칸일 수 있다(#157 실호출에서 '학생명: 김하늘' 아래 '2026학년도 2학기'가 빠진 사례)."""
    out=set()
    for label in evidence:
        text=label.get('text','')
        if not NAME_LABEL.search(_compact(text)):continue
        out.add(label['id']);box=_bbox(label)
        if box is None or _inline_value(text):continue
        height=box[3]-box[1];right=[];below=[]
        for e in evidence:
            other=_bbox(e)
            if e is label or other is None or e.get('page')!=label.get('page'):continue
            overlap_y=min(box[3],other[3])-max(box[1],other[1])
            overlap_x=min(box[2],other[2])-max(box[0],other[0])
            if overlap_y>=.5*min(height,other[3]-other[1]) and other[0]>=box[0]+.5*(box[2]-box[0]):
                right.append((other[0],e['id']))
            elif overlap_x>0 and box[3]-.25*height<=other[1]<=box[3]+2.5*height:
                below.append((other[1],e['id']))
        for group in (right,below):
            if group:out.add(min(group)[1])
    return out


def _known_values(names):
    return {_compact(n) for n in names if isinstance(n,str) and len(_compact(n))>=2}


def _private_evidence(bundle,known_names=()):
    """known_names: 이 신청에서 나올 수 있는 이름(신청서 학생명, 인사 정보의 직원·가족 이름). OCR이 이름 칸을
    못 읽거나 라벨 없이 문장에 이름이 들어가도 그 이름이 든 줄을 뺀다(#152 리뷰). 값은 기록하지 않는다."""
    ids=set();values=_known_values(known_names)
    for part in ('extraction','review'):
        for name,field in bundle[part].get('fields',{}).items():
            if _is_private_field(name):
                ids.update(field.get('evidence_refs',[]))
                ids.update(field.get('value_evidence_refs') or [])
                for key in ('raw_value','normalized_value'):
                    value=field.get(key)
                    if isinstance(value,str) and len(value.strip())>=2:values.add(_compact(value))
                # Vehicle owner cell: every listed owner and co-owner (Document AI observed_owners).
                for owner in field.get('observed_owners') or []:
                    if not isinstance(owner,dict):continue
                    ids.update(owner.get('evidence_refs') or [])
                    for key in ('raw_name','normalized_name'):
                        value=owner.get(key)
                        if isinstance(value,str) and len(value.strip())>=2:values.add(_compact(value))
    evidence=bundle['extraction'].get('evidence',[])
    for e in evidence:
        text=_compact(e.get('text',''))
        if PRIVATE_LINE.search(text) or any(v in text for v in values):ids.add(e['id'])
    ids.update(_name_neighbours(evidence))
    return ids


def _box(e,w,h):
    box=e.get('bbox');ew=e.get('image_width');eh=e.get('image_height')
    if (not isinstance(box,list) or len(box)!=4 or not ew or not eh
            or any(type(v) not in (int,float) for v in box)):
        return None
    import math
    if not all(math.isfinite(v) for v in (*box,ew,eh)) or ew<=0 or eh<=0:return None
    x0,y0,x1,y1=box
    if not (0<=x0<x1<=ew and 0<=y0<y1<=eh):return None
    return [int(x0*w/ew),int(y0*h/eh),min(w,int(x1*w/ew)+1),min(h,int(y1*h/eh)+1)]


# 인식 점수 0.85 미만이어도 보내도 되는 줄: 확정된 금액 칸(실납입액 등)의 근거 묶음 안에 있고, 개인정보 단계는
# 이미 통과했으며, 숫자·날짜·납부어나 비용명 꼴인 짧은 줄. 묶음의 한 줄 때문에 금액 근거 전체가 빠지는 것을 막는다.
MONEY_FIELDS=frozenset({'paid_amount','actual_paid_amount','gross_education_amount','education_burden_amount'})
_VALUE_SHAPE=re.compile(r'(?:[\d.,/\-()년월일원:：]|학기|차|납부|납입|수납|완납|미납|분납)+')
# 비용명은 꼴(…비·…금)이 아니라 정해진 이름으로만 받는다. 꼴로 받으면 '김영대'·'이정금' 같은 이름도 맞는다(#186).
# decision-ai outbound.ALLOWED_FEE_NAMES·PROVIDED_POLICY_FEE_NAMES(J5 전송 허용 어휘)와 금액 묶음의 합계·감면 라벨.
# 새 이름을 넣을 때는 사람 이름이 될 수 없는지 확인하고 test_money_group_lines에 같이 넣는다.
MONEY_GROUP_LABELS=frozenset({
    '수업료','등록금','입학금','학생회비','교과서대','교재비','실습비','실험실습비','기숙사비','급식비','식비','통학비',
    '방과후학교수업료','방과후수업료','교육비','학교운영지원비','졸업앨범비','동창회비','원우회비','보험료','선택경비',
    '연세춘추비','방송비','건강공제회비','오리엔테이션비','교지대','동문회비','연구등록금','졸업비',
    '의료공제비','보건비','고연전필승기금','교우회비',
    '앨범대','개인저축','수학여행비','과외활동비','건강공제비','특별과정','계절학기',
    '기성회비','수업료등','등록금계','납입금','기타납입금','자율경비','기타경비',
    '장학금','장학금액','감면','감면액','학비감면','감면합계','직접지급',
    '합계','소계','총계','계','총액','합계금액','납부총액','청구총액','고지금액','고지액','납부금액','납입금액','실납입액','납부액',
})


def _money_group_ids(bundle):
    ids=set()
    for part in ('extraction','review'):
        for name,f in bundle[part].get('fields',{}).items():
            if name in MONEY_FIELDS and isinstance(f,dict) and f.get('status')=='extracted':
                ids.update(f.get('evidence_refs') or [])
    return ids


def _money_group_line(e,money_ids):
    score=e.get('recognition_score')
    text=_compact(e.get('text',''))
    return (e.get('id') in money_ids and type(score) in (int,float) and .7<=score<.85 and 0<len(text)<=12
            and bool(_VALUE_SHAPE.fullmatch(text) or text in MONEY_GROUP_LABELS))


class UploadContexts:
    @property
    def version(self):return _version()
    # 승인을 이 묶음에서 바로 만든다. HR 정정 전 해시(approval_sha256)는 쓰지 않는다.
    def bind_source(self,storage_key,approval_sha256=None,known_names=()):
        return BoundUploadContexts(storage_key,known_names)


class BoundUploadContexts:
    def __init__(self,storage_key,known_names=()):
        self.storage_key=storage_key;self._known_names=tuple(known_names)
        self.version=_version();self.text_origin=_text_origin()
        self.audit={'preparation':'automatic_preflight_not_human_review','version':self.version,
                    'text_origin':self.text_origin,'images':{}}

    def resolve(self,condition_id,target,policy,bundle,submission_id,*,method=None):
        from app.worker import medical_context, vehicle_context
        if medical_context.is_medical(bundle):
            # 의료비(#153): 원문 발췌 없이 출처만. M2는 워커가 HR 가구 대조로 채운다(medical_context.enrich).
            x=bundle['extraction'];r=bundle['review']
            identity={k:x.get(k) for k in ('document_id','extraction_run_id')}
            if (target!={'kind':'document',**identity} or any(r.get(k)!=v for k,v in identity.items())
                    or x.get('extraction_status')!='completed'):return {}
            return medical_context.text_context(condition_id,self.text_origin)
        vehicle=vehicle_context.is_vehicle(bundle)
        text_ids=vehicle_context.TEXT_CONDITIONS if vehicle else TEXT_CONDITIONS
        if condition_id not in text_ids|IMAGE_CONDITIONS|{'item_class'}:return {}
        x=bundle['extraction'];r=bundle['review']
        identity={k:x.get(k) for k in ('document_id','extraction_run_id')}
        if condition_id=='item_class' and target.get('kind')=='source_item':
            target={k:v for k,v in target.items() if k!='item_id'}|{'kind':'document'}
            source_item=True
        else:
            source_item=False
        if (target!={'kind':'document',**identity} or any(r.get(k)!=v for k,v in identity.items())
                or not x.get('source_sha256') or r.get('source_sha256')!=x['source_sha256']
                or x.get('extraction_status')!='completed'):return {}
        private=_private_evidence(bundle,self._known_names)
        money_ids=_money_group_ids(bundle)
        allowed=[e['id'] for e in x.get('evidence',[]) if e['id'] not in private
                 and isinstance(e.get('text'),str) and not SENSITIVE.search(_compact(e['text']))
                 and ((type(e.get('recognition_score')) in (int,float) and .85<=e['recognition_score']<=1)
                      or (e.get('recognition_score') is None and e.get('method') in {'pdf_text','pymupdf_text','pymupdf'})
                      or _money_group_line(e,money_ids))][:100]
        a=DocumentApproval.model_validate({'target':identity,'policy':policy.model_dump(mode='json'),
            'bundle_sha256':bundle_sha256(x,r),'submission_id':submission_id,
            'text':{'evidence_ids':allowed,'text_origin':self.text_origin,'external_text_reviewed':False,
                    'readability':'readable'},'images':{}})
        if source_item:
            # J5 원문 비용명: 항목 근거 줄이 이 범위 안일 때만 source_item_decisions가 호출한다.
            if self.text_origin is None:return {}
            return {'external_text_reviewed':False,'text_origin':self.text_origin,'approved_evidence_ids':allowed}
        if condition_id=='item_class':return {}
        if condition_id in text_ids:
            context=(vehicle_context.text_context(condition_id,bundle,a.text) if vehicle
                     else build_text_context(condition_id,bundle,a,method=method))
            self.audit.setdefault('text_evidence_ids',{})[condition_id]=[e['evidence_id'] for e in context.get('evidence_refs',[])]
            return context
        if not self.storage_key:return {}
        from app.storage import get_storage
        from app.worker.decision_material import build_image_context
        with get_storage().local_copy(self.storage_key) as path:
            import hashlib
            if hashlib.sha256(path.read_bytes()).hexdigest()!=x['source_sha256']:return {}
            spec=self._image_spec(condition_id,bundle,private,path)
            if spec is None:return {}
            a.images[condition_id]=spec
            self.audit['images'][condition_id]=spec.model_dump(mode='json')
            result=build_image_context(condition_id,bundle,a,path)
            return result

    def _image_spec(self,cid,bundle,private,path):
        from PIL import Image
        from app.worker.automatic_context import ImageApproval
        from app.worker.readability_regions import private_boxes_for_page, select_readability_region
        x=bundle['extraction'];evidence=x.get('evidence',[])
        if cid != 'readability':return None
        is_pdf = path.read_bytes()[:5] == b"%PDF-"
        from app.worker import vehicle_context
        if vehicle_context.is_vehicle(bundle):
            # 자동차등록증(#127): 차량번호·소유자·발급일 세 칸 영역. 검토·승인 전이라 전송되지 않는다.
            return self._vehicle_spec(bundle,path,is_pdf)
        if not is_pdf:
            try:
                with Image.open(path) as image:
                    selected = select_readability_region(bundle, image.size, private)
            except (OSError, ValueError):
                return None
            if selected:
                return ImageApproval(
                    evidence_ids=selected["evidence_ids"], page=selected["page"],
                    render_size=selected["render_size"], region=selected["region"],
                    redactions=selected["redactions"], image_origin=None,
                    external_image_reviewed=False, region_confirmed=False,
                )
        refs=set()
        for part in ('extraction','review'):
            for f in bundle[part].get('fields',{}).values():
                if f.get('value_type')=='money' and f.get('status')=='extracted':refs.update(f.get('evidence_refs',[]))
        candidates=[e for e in evidence if e['id'] in refs and e['id'] not in private]
        if not candidates:return None
        # One explicit region/page, not a statement about the entire document.
        page=candidates[0].get('page')
        if type(page) is not int or not 1<=page<=3:return None
        candidates=[e for e in candidates if e.get('page')==page][:12]
        try:
            if is_pdf:
                w,h=candidates[0].get('image_width'),candidates[0].get('image_height')
            else:
                if page!=1:return None
                with Image.open(path) as im:w,h=im.size
            if type(w) is not int or type(h) is not int or not (1<=w<=16000 and 1<=h<=16000):return None
            boxes=[_box(e,w,h) for e in candidates]
            if any(b is None for b in boxes):return None
            region=[max(0,min(b[0] for b in boxes)-8),max(0,min(b[1] for b in boxes)-8),
                    min(w,max(b[2] for b in boxes)+8),min(h,max(b[3] for b in boxes)+8)]
            owned = {entry["id"]: entry for entry in evidence
                     if entry.get("document_id") == x["document_id"]}
            private_boxes = private_boxes_for_page(owned, (w, h), private, page)
            if private_boxes is None:
                return None
            redactions = []
            for _, top, _, bottom in private_boxes:
                pad = max(8, bottom - top)
                redactions.append([0, max(0, top - pad), w, min(h, bottom + pad)])
            return ImageApproval(evidence_ids=[e['id'] for e in candidates],page=page,
                render_size=[w,h],region=region,redactions=redactions,image_origin=None,
                external_image_reviewed=False,region_confirmed=False)
        except (OSError,ValueError,TypeError):return None

    def _vehicle_spec(self,bundle,path,is_pdf):
        from PIL import Image
        from app.worker.automatic_context import ImageApproval
        from app.worker import vehicle_context
        try:
            if is_pdf:
                x=bundle['extraction'];refs=vehicle_context._value_refs(vehicle_context._field(x,'owner_name'))
                entry=next((e for e in x.get('evidence',[]) if e.get('id') in refs),None)
                if entry is None:return None
                size=(entry.get('image_width'),entry.get('image_height'))
                if any(type(v) is not int for v in size):return None
            else:
                with Image.open(path) as image:size=image.size
            selected=vehicle_context.readability_region(bundle,size)
            if selected is None:return None
            return ImageApproval(**selected,image_origin=None,external_image_reviewed=False,region_confirmed=False)
        except (OSError,ValueError,TypeError):return None
