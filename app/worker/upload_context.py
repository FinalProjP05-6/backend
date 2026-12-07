"""Prepare minimized inputs for a new upload; no per-document operator JSON.

Enabled explicitly for local machine preflight. It never authorizes external
transmission or claims human approval/anonymity; reviewed contexts remain separate.
"""
import re
from app.worker.automatic_context import (DocumentApproval,build_text_context,TEXT_CONDITIONS,
                                         IMAGE_CONDITIONS,SENSITIVE)
from app.worker.bundle import bundle_sha256

VERSION='upload-context-v4-no-seal-unreviewed'
PRIVATE_KEY=re.compile(r'student_name|applicant_name|birth|resident|student_number|student_id|phone|account|address')
PRIVATE_LINE=re.compile(r'성명|학번|주민|생년|주소|전화|계좌|사업자|확인번호|진위확인|https?://|\bTEL\b|\d{2,4}[-)]\d{3,4}[-]\d{4}',re.I)


def _compact(text):return re.sub(r'\s+','',text)


def _private_evidence(bundle):
    ids=set();values=set()
    for part in ('extraction','review'):
        for name,field in bundle[part].get('fields',{}).items():
            if PRIVATE_KEY.search(name):
                ids.update(field.get('evidence_refs',[]))
                for key in ('raw_value','normalized_value'):
                    value=field.get(key)
                    if isinstance(value,str) and len(value.strip())>=2:values.add(_compact(value))
    for e in bundle['extraction'].get('evidence',[]):
        text=_compact(e.get('text',''))
        if PRIVATE_LINE.search(text) or any(v in text for v in values):ids.add(e['id'])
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


class UploadContexts:
    version=VERSION
    def bind_source(self,storage_key):return BoundUploadContexts(storage_key)


class BoundUploadContexts:
    version=VERSION
    def __init__(self,storage_key):
        self.storage_key=storage_key
        self.audit={'preparation':'automatic_preflight_not_human_review','version':VERSION,'images':{}}

    def resolve(self,condition_id,target,policy,bundle,submission_id,*,method=None):
        if condition_id not in TEXT_CONDITIONS|IMAGE_CONDITIONS:return {}
        x=bundle['extraction'];r=bundle['review']
        identity={k:x.get(k) for k in ('document_id','extraction_run_id')}
        if (target!={'kind':'document',**identity} or any(r.get(k)!=v for k,v in identity.items())
                or not x.get('source_sha256') or r.get('source_sha256')!=x['source_sha256']
                or x.get('extraction_status')!='completed'):return {}
        private=_private_evidence(bundle)
        allowed=[e['id'] for e in x.get('evidence',[]) if e['id'] not in private
                 and isinstance(e.get('text'),str) and not SENSITIVE.search(_compact(e['text']))
                 and ((type(e.get('recognition_score')) in (int,float) and .85<=e['recognition_score']<=1)
                      or (e.get('recognition_score') is None and e.get('method') in {'pdf_text','pymupdf_text','pymupdf'}))][:100]
        a=DocumentApproval.model_validate({'target':identity,'policy':policy.model_dump(mode='json'),
            'bundle_sha256':bundle_sha256(x,r),'submission_id':submission_id,
            'text':{'evidence_ids':allowed,'text_origin':None,'external_text_reviewed':False,
                    'readability':'readable'},'images':{}})
        if condition_id in TEXT_CONDITIONS:
            context=build_text_context(condition_id,bundle,a,method=method)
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
