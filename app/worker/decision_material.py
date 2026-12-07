"""Prepare approved image crops from storage bytes. Never fetch arbitrary paths/URLs."""
import base64
import hashlib
import io
from PIL import Image, ImageOps, ImageDraw


def render_image_crop(spec, path, source_sha256):
    """Render the exact crop for local preview or construction of an approved context."""
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != source_sha256:
        return None
    try:
        if raw.startswith(b'%PDF-'):
            import fitz
            with fitz.open(stream=raw,filetype='pdf') as doc:
                if spec.page>len(doc):return None
                page=doc[spec.page-1];w,h=spec.render_size
                pix=page.get_pixmap(matrix=fitz.Matrix(w/page.rect.width,h/page.rect.height),alpha=False)
                image=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
        else:
            if spec.page!=1:return None
            image=Image.open(io.BytesIO(raw));image.load();image=image.convert('RGB')
        if list(image.size)!=spec.render_size:return None
        # Redact detected identity rows before crop/resize; source bytes stay immutable.
        if spec.redactions:
            draw=ImageDraw.Draw(image)
            for box in spec.redactions:draw.rectangle(tuple(box),fill='white')
        image=image.crop(tuple(spec.region))
        # Preserve region meaning; never enhance, redraw or infer content.
        if max(image.size)>1568:image.thumbnail((1568,1568),Image.Resampling.LANCZOS)
        dx=max(0,280-image.width);dy=max(0,280-image.height)
        image=ImageOps.expand(image,(dx//2,dy//2,dx-dx//2,dy-dy//2),fill='white')
        buffer=io.BytesIO();image.save(buffer,format='PNG')
        return buffer.getvalue()
    except (OSError,ValueError,ImportError):
        return None


def build_image_context(condition_id,bundle,approval,path):
    if condition_id != 'readability' or approval is None or condition_id not in approval.images or path is None:
        return {}
    spec=approval.images[condition_id];extraction=bundle['extraction']
    if not spec.external_image_reviewed or not spec.region_confirmed:
        return {}
    evidence={e['id']:e for e in extraction.get('evidence',[])}
    if any(i not in evidence or evidence[i].get('page')!=spec.page for i in spec.evidence_ids):
        return {}
    data = render_image_crop(spec, path, extraction.get('source_sha256'))
    if data is None:
        return {}
    identity={k:extraction[k] for k in ('document_id','extraction_run_id')}
    result={'evidence_refs':[{**identity,'evidence_id':i} for i in spec.evidence_ids],
        'image_base64':base64.b64encode(data).decode(),'source_sha256':extraction['source_sha256'],
        'image_sha256':hashlib.sha256(data).hexdigest(),'page':spec.page,
        'image_origin':spec.image_origin,'external_image_reviewed':True}
    result['text_region_confirmed']=True
    return result
