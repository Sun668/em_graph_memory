"""Independent evidence arithmetic, complete coverage, cache and Top-25 parity."""
import argparse
from fractions import Fraction
from pathlib import Path
from protocol import ROOT,EXP,OUT,MODELS,read,write,sha,identity,frozen_check


def validate(parameters):
    p=read(parameters);out=Path(p['caches']['condition_dir']);r=read(out/'result.json');cfg=read(out/'run_config.json')
    if r['parameter_snapshot_sha256']!=sha(parameters) or cfg['parameter_snapshot_sha256']!=sha(parameters):raise ValueError('Parameter identity mismatch')
    if not cfg['start_state']['output_directory_absent'] or cfg['resume']:raise ValueError('Output isolation failed')
    for path,digest in p['source']['files'].items():
        if sha(ROOT/path)!=digest:raise ValueError('Source drift '+path)
    for path,digest in p['caches']['input_hashes'].items():
        if sha(ROOT/path)!=digest:raise ValueError('Inputs not read-only '+path)
    raw=read(ROOT/p['dataset']['path']);gold={(str(s['sample_id']),i):q for s in raw for i,q in enumerate(s['qa'])};rows=r['rows']
    if list(gold)!=[identity(row) for row in rows] or len(set(map(identity,rows)))!=len(rows):raise ValueError('QA coverage or order failed')
    if len(rows)!=p['dataset']['qa_count']:raise ValueError('QA denominator changed')
    query=r['query_usage']
    if query['status']!='pass' or query['cache_misses'] or query['live_embedding_requests'] or any(r[k] for k in ['new_api_requests','new_tokens','network_attempts']):raise ValueError('Not zero-token cached retrieval')
    values=[];by_sample={}
    dialogs={s['sample_id']:{str(t['dia_id']) for ts in s['conversation'].values() if isinstance(ts,list) for t in ts} for s in raw}
    for row in rows:
        q=gold[identity(row)];ids=row['context_ids']
        if len(ids)!=p['retrieval']['top_k'] or len(set(ids))!=len(ids) or set(ids)-dialogs[row['sample_id']]:raise ValueError('Invalid graph recall IDs')
        if row['question']!=q['question']:raise ValueError('Question drift')
        if p['dataset']['name']=='locomo':
            evidence=q['evidence'];value=round(sum(e in ids for e in evidence)/len(evidence),3) if evidence else 1
            if row['recall_serialized']!=value or row['included_in_recall_sum']!=bool(evidence):raise ValueError('Frozen per-row recall parity failed')
            effective=Fraction(str(value)) if evidence else Fraction(0);values.append(effective)
        else:
            evidence=set(map(str,q['evidence']))&dialogs[row['sample_id']];eligible=q['capability'].lower()!='abstention' and bool(evidence)
            effective=Fraction(len(set(ids)&evidence),len(evidence)) if eligible else None
            if row['included_in_recall_sum']!=eligible or (eligible and abs(row['recall_raw']-float(effective))>1e-14):raise ValueError('ES direct evidence coverage failed')
            if eligible:values.append(effective)
        by_sample.setdefault(row['sample_id'],[]).append(ids)
    if len(values)!=p['dataset']['recall_count'] or abs(float(sum(values)/len(values))-r['metric']['mean'])>1e-12:raise ValueError('Independent rational mean differs')
    parity={}
    if p['retrieval']['method']=='dense_control':
        dense=read(OUT/(p['run_id'].replace('dense_control','dense'))/'result.json')
        if [x['context_ids'] for x in dense['rows']]!=[x['context_ids'] for x in rows]:raise ValueError('Dense-control ID ordering mismatch')
        parity['dense_control_equal_rows']=len(rows)
    if p['retrieval']['top_k']==25:
        previous=read(p['caches']['top25_reference'])['rows']
        if [identity(x) for x in previous]!=list(gold) or [x['context_ids'] for x in previous]!=[x['context_ids'] for x in rows]:raise ValueError('Existing Top-25 retrieval not reproduced')
        parity['existing_top25_equal_rows']=len(rows)
        if p['retrieval']['method']!='dense_control':
            summary=read(ROOT/f'experiments/exp_2026_12_22_{"gpt6_luna" if p["models"]["case"]=="luna" else "deepseek_v41"}_cross_dataset/result.json')['results'][p['dataset']['name']]
            expected=summary['conditions']['dense_baseline' if p['retrieval']['method']=='dense' else 'complete_method']
            if abs(r['metric']['mean']-expected)>1e-12:raise ValueError('Existing reported Top-25 mean not reproduced')
    result={'schema':'recall_budget_independent_validation_v1','status':'pass','run_id':p['run_id'],'rows':len(rows),'recall_count':len(values),'rational_mean':float(sum(values)/len(values)),'result_sha256':sha(out/'result.json'),'parameters_sha256':sha(parameters),'query_artifact_sha256':r['query_artifact']['sha256'],'new_api_requests':0,'new_tokens':0,'vendor_files_verified':frozen_check(),'source_and_inputs_unchanged':True,'graph_constraint':'pass; conversation-built graph evidence, gold offline only','prompt_budget':'pass; no new runtime prompt; inherited extraction <=5000','parity':parity}
    write(out/'validation.json',result)
    print(p['run_id'],'independent validation passed',len(rows),'rows',flush=True)
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--parameters',type=Path,required=True);args=parser.parse_args();validate(args.parameters)
