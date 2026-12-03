"""Read saved OCR only; never instantiate a model client or authorize transmission."""
import argparse
import json
from pathlib import Path
from decision_ai import CommonDecisionRequest
from decision_ai.document import InputNotReady
from decision_ai.source_items import SourceItemRequest,inspect_source_item
from decision_ai.outbound import build_outbound_item,ALLOWED_FEE_NAMES,PROVIDED_POLICY_FEE_NAMES
from document_ai.j5_item_links import verify_j5_items


def inspect_bundle(bundle):
    x=bundle['extraction'];projection=verify_j5_items(x,bundle['item_result']);view=projection['item_result']
    results=[]
    for item in view['items']:
        if item.get('kind')!='detail' or item.get('amount_role')!='cost':continue
        raw=dict(schema_version='decision-common-request-v3-draft',request_id='offline-inspection',
            condition_id='item_class',target=dict(kind='source_item',item_id=item['item_id'],
                **{k:x[k] for k in ('document_id','extraction_run_id')}),
            documents=[{'extraction':x,'review':bundle['review']}],policy_version='OFFLINE-STRUCTURE-ONLY',
            rule_results=[],context=dict(item_result=view,external_text_reviewed=False,text_origin=None))
        result={k:item.get(k) for k in ('item_id','raw_label','normalized_amount','status')}
        try:
            prepared,refs=inspect_source_item(SourceItemRequest(CommonDecisionRequest.model_validate(raw)))
            build_outbound_item(prepared,allowed_fee_names=ALLOWED_FEE_NAMES|PROVIDED_POLICY_FEE_NAMES)
            result.update(readiness='ready',classification_label=prepared['raw_name'],evidence_refs=refs)
        except InputNotReady as error:
            result.update(readiness='blocked',reason=str(error))
        results.append(result)
    return dict(items=results,label_corrections=projection['label_corrections'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-dir',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():parser.error('Use a new output path to preserve prior evidence.')
    files=sorted(args.input_dir.glob('case-*.json'))
    if not files:parser.error('No saved case-*.json bundles found.')
    documents=[dict(file=p.name,**inspect_bundle(json.loads(p.read_text()))) for p in files]
    report=dict(kind='offline_source_input_inspection',actual_ocr_calls=0,actual_jev_calls=0,
        external_text_reviewed=False,ready_is_not_classified=True,documents=documents)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    count=sum(any(i['readiness']=='ready' and (i['normalized_amount'] or 0)>0 for i in d['items']) for d in documents)
    print(f'{len(documents)} documents; {count} with positive cost inputs ready; external calls 0; accuracy not evaluated')


if __name__=='__main__':main()
