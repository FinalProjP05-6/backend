"""Replay frozen extraction JSON through opt-in item transport, without OCR or external calls.

Manifest: {"cases":[{"id":"case-id","group":"official30","result":{"extraction":{},"review":{}}}]}.
Use `python -m scripts.compare_source_items`. Output contains private OCR; keep outside Git.
The before/after files work with document-ai/examples/evaluate_grounded_items_private.py.
"""
import argparse
from collections import Counter
import copy
import hashlib
import json
import os
from pathlib import Path
import time

from app.worker.review_inputs import build_inputs
from app.worker.source_items import validate_item_result, j5_alignment


def compare(cases):
    from document_ai.item_view import build_item_view
    before,after,details,failures=[],[],[],[]
    for case in cases:
        identity=case['id']; started=time.perf_counter()
        try:
            extraction=case['result']['extraction']; review=case['result']['review']
            original=copy.deepcopy(case['result'])
            # No gold, existing UI overlay or preview enters the production mapper.
            view=build_item_view(extraction)
            if not validate_item_result(extraction,view):raise ValueError('item_contract_invalid')
            restored=json.loads(json.dumps(view,ensure_ascii=False))
            old=build_inputs(extraction,review,input_keys=(),fixture=None)
            new=build_inputs(extraction,review,input_keys=(),fixture=None)
            if (restored!=view or case['result']!=original or old!=new):raise ValueError('source_changed')
            alignment=j5_alignment(extraction,restored)
            before.append({'id':identity,'item_result':view});after.append({'id':identity,'item_result':restored})
            details.append({'case_id':identity,'items':len(view['items']),
                'states':dict(Counter(i['status'] for i in view['items'])),
                'j5_before':old.rows,'j5_after':new.rows,'j5_alignment':alignment,
                'seconds':time.perf_counter()-started})
        except Exception as error:
            record={'id':identity,'execution_failed':True,'error_type':type(error).__name__}
            before.append(record);after.append(record);failures.append(record)
    summary={'scope':'Frozen OCR postprocessing/JSON transport only; two-file PostgreSQL E2E is separate',
        'documents':len(cases),'items':sum(c['items'] for c in details),
        'states':dict(sum((Counter(c['states']) for c in details),Counter())),
        'j5_targets_before':sum(len(c['j5_before']) for c in details),
        'j5_targets_after':sum(len(c['j5_after']) for c in details),
        'source_values_changed':0,'status_promotions':0,'execution_failures':failures,
        'ocr_calls':0,'model_calls':0,'seconds':sum(c['seconds'] for c in details),
        'accuracy_measured':False}
    return before,after,details,summary


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--group',default='official30')
    args=parser.parse_args();os.umask(0o077)
    raw=args.manifest.read_bytes();cases=[c for c in json.loads(raw)['cases'] if c.get('group')==args.group]
    if not cases or len({c['id'] for c in cases})!=len(cases):raise SystemExit('invalid_case_manifest')
    result=compare(cases);args.output.mkdir(parents=True,exist_ok=False)
    result[-1]['manifest_sha256']=hashlib.sha256(raw).hexdigest()
    for name,data in zip(('before.json','after.json','details.json','summary.json'),result):
        (args.output/name).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result[-1],ensure_ascii=False)) # counts/codes only, never OCR text
    if result[-1]['execution_failures']:raise SystemExit(1)


if __name__=='__main__':main()
