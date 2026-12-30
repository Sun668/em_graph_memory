"""Independent offline ES F1; no model client or model calls."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from es_protocol import f1

ROOT=Path(__file__).resolve().parents[2]


def main():
    p=argparse.ArgumentParser();p.add_argument('--answers',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--allow-partial',action='store_true')
    a=p.parse_args();answers=json.loads(a.answers.read_text())
    source=ROOT/'data/evo_emo_graph_qa.json';data=json.loads(source.read_text())
    gold={(s['sample_id'],i):q for s in data for i,q in enumerate(s['qa'])}
    if not a.allow_partial and len(answers['rows'])!=len(gold):raise ValueError('Incomplete answers')
    if a.allow_partial and len(answers['rows'])!=200:raise ValueError('Partial stage must be exactly200')
    scored=[];seen=set();buckets=defaultdict(list)
    for row in answers['rows']:
        key=(row['sample_id'],row['qa_index'])
        if key in seen:raise ValueError('Duplicate answer identity')
        seen.add(key);q=gold[key]
        if row['question']!=q['question']:raise ValueError('Question identity drift')
        value=f1(str(q['answer']),row['answer'])
        scored.append({'sample_id':key[0],'qa_index':key[1],'capability':q['capability'],
                       'f1':value,'predicted_answer':row['answer'],'gold_answer':q['answer']})
        buckets[q['capability']].append(value)
    result={'schema':'es_offline_f1_v1','status':'partial200' if a.allow_partial else 'complete',
            'classification':'adapted local ES answer F1, pinned upstream scoring math',
            'count':len(scored),'overall_f1':sum(x['f1'] for x in scored)/len(scored),
            'by_capability':{k:{'count':len(v),'f1':sum(v)/len(v)} for k,v in buckets.items()},
            'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
            'answer_artifact_sha256':hashlib.sha256(a.answers.read_bytes()).hexdigest(),
            'judge':'not run; user requested F1 only','rows':scored}
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k!='rows'},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
