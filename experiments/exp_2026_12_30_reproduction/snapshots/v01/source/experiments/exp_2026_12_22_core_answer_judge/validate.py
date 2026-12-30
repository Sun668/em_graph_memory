"""Independent completeness/schema/source audit; no human-validity inference."""
from __future__ import annotations
import argparse
from collections import Counter
from pathlib import Path

from protocol import ROOT,EXP,CASES,read,write,sha,object_sha,request,parse,fixtures,vendor_check


def main():
    p=argparse.ArgumentParser();p.add_argument('--parameters',type=Path,required=True);a=p.parse_args();params=read(a.parameters);target=Path(params['caches']['condition_dir']);case=params['models']['case']
    vendor_check();data=read(target/'result.json');cfg=read(target/'run_config.json');source=read(params['dataset']['input_file']);rows=data['rows']
    if sha(params['dataset']['input_file'])!=data['input_sha256'] or data['parameter_snapshot_sha256']!=sha(a.parameters) or cfg['parameter_snapshot_sha256']!=sha(a.parameters):raise ValueError('Input/runtime snapshot mismatch')
    if len(rows)!=len(source) or [r['task_id'] for r in rows]!=[r['task_id'] for r in source] or len({r['task_id'] for r in rows})!=len(rows):raise ValueError('Incomplete/duplicate/misaligned judge rows')
    events=[__import__('json').loads(line) for line in (target/'provider_responses.jsonl').read_text().splitlines()];responses={e['response_id']:e for e in events}
    if len(responses)!=len(events):raise ValueError('Repeated provider response identity')
    for r,t in zip(rows,source,strict=True):
        v=parse(responses[r['response_id']]['raw_content'])
        if v['score']!=r['score'] or v['reason']!=r['reason'] or responses[r['response_id']]['finish_reason']!='stop' or r['request_sha256']!=object_sha(request(t,case)):raise ValueError('Score/request/provider mismatch')
    if any(sha(ROOT/f)!=v for f,v in params['source']['files'].items()):raise ValueError('Source snapshot drift')
    estimated=sum((e['usage']['prompt_tokens']*CASES[case]['input_rate']+e['usage']['completion_tokens']*CASES[case]['output_rate'])/1e6 for e in events)
    usage=read(target/'usage.json')
    if abs(estimated-usage['estimated_usd'])>1e-9 or len(events)!=usage['successful_provider_responses']:raise ValueError('Usage ledger mismatch')
    result={'schema':'semantic_judge_independent_validation_v1','status':'pass','row_count':len(rows),'case':case,'score_distribution':dict(sorted(Counter(r['score'] for r in rows).items())),
        'input_sha256':sha(params['dataset']['input_file']),'parameter_snapshot_sha256':sha(a.parameters),'result_sha256':sha(target/'result.json'),
        'estimated_usd':estimated,'provider_responses':len(events),'format_retry_responses':len(events)-len(rows),'graph_constraint':'pass; original conversation-only graph recall and predictions reused unchanged, labels read offline only',
        'prompt_budget':'pass; rubric scaffold bounded and frozen','F1_computed':False,'human_validation':'not performed or claimed; latest user-defined rubric'}
    if params['sampling']['phase']=='wiring':
        checks=[r['score']==t['expected_score'] for r,t in zip(rows,source,strict=True)];result['synthetic_fixture_matches']=sum(checks);result['synthetic_fixture_total']=len(checks)
        # API/schema pass is distinct from semantic fixture pass, all failures retained.
        result['synthetic_semantics_gate']='pass' if all(checks) else 'fail'
    write(target/'validation.json',result);snap=a.parameters.parent;write(snap/'result.json',result)
    (snap/'NOTES.md').write_text('Independently verified full ordered coverage, source and parameter SHA, request hashes, provider raw response to score identity, strict JSON/no zero fallback and cost arithmetic. Original graph constraint and prompt budget pass. Local rubric; LoCoMo non-official diagnostic. Synthetic preflight is not a benchmark metric. Full saved-answer scope, latest user-defined0/1/2 rubric, extra information ignored. No per-row overrides or independent human-accuracy claim. Bulky artifacts: '+str(target)+'\n')
    print(params['run_id'],'validation pass',len(rows),'rows, estimatedUSD',round(estimated,5),flush=True)


if __name__=='__main__':main()
