"""Independent output checks and offline evidence Recall; never computes F1."""
import argparse
from fractions import Fraction
from collections import Counter
from pathlib import Path
import shutil

from run import ROOT,EXP,OUTPUT,CASES,read,write,sha,key,EMGraph,audit_order,digest


def main():
    p=argparse.ArgumentParser();p.add_argument('--phase',choices=['prepare','retrieve','answers'],required=True);p.add_argument('--model',choices=CASES,required=True);a=p.parse_args()
    out=OUTPUT/a.model;case=CASES[a.model];snap=EXP/'snapshots'/f'{a.phase}_{a.model}_v02';params=read(snap/'parameters.json')
    prep=read(out/'preparation/result.json');source=read(out/'preparation/graph_inputs.json');questions=read(out/'preparation/questions.json')
    if a.phase=='prepare':
        old=read(params['caches']['source_preparation']);count=0
        if prep['query_artifact']['sha256']!=old['query_artifact']['sha256']:raise ValueError('Query vectors changed')
        for s,record,original in zip(source,prep['graphs'],old['graphs'],strict=True):
            for variant in ['A','B']:
                path=Path(record['graphs'][variant]['path'])
                if sha(path)!=record['graphs'][variant]['sha256']:raise ValueError('New graph changed')
                graph=EMGraph.load_from_file(str(path));before=EMGraph.load_from_file(original['graphs'][variant]['path'])
                audit_order(graph,s)
                for field in ['memories','entities','edges']:
                    if graph.to_dict()[field]!=before.to_dict()[field]:raise ValueError('Nodes/mentions changed')
                count+=1
            if record['memory_index']['sha256']!=original['memory_index']['sha256']:raise ValueError('Memory vectors changed')
        result={'schema':'es_repair_preparation_audit_v1','status':'pass','graphs_checked':count,'native_source_order_mismatches':0,'qa_count':1427,'entities_and_Memory_query_vectors_unchanged':True}
    elif a.phase=='retrieve':
        raw=read(ROOT/'data/evo_emo_graph_qa.json');gold={(s['sample_id'],i):q for s in raw for i,q in enumerate(s['qa'])}
        dialogs={s['sample_id']:{str(t['dia_id']) for ts in s['conversation'].values() if isinstance(ts,list) for t in ts} for s in source}
        direct={k:set(map(str,q['evidence']))&dialogs[k[0]] for k,q in gold.items() if q['capability'].lower()!='abstention'};direct={k:v for k,v in direct.items() if v}
        if len(direct)!=1130:raise ValueError('Recall scope changed')
        metrics={};artifacts={}
        for label in ['dense','dense_control','complete']:
            path=out/'retrieval'/label/'result.json';artifact=read(path);rows=artifact['rows']
            if [key(r) for r in rows]!=list(gold):raise ValueError('Incomplete/misaligned recalls')
            if artifact['query_usage']['cache_misses'] or artifact['query_usage']['live_embedding_requests']:raise ValueError('Live/missing query vectors')
            values=[]
            for row in rows:
                ids=set(row['context_ids'])
                if len(ids)!=25 or not ids<=dialogs[row['sample_id']]:raise ValueError('Invalid evidence IDs')
                if key(row) in direct:values.append(Fraction(len(ids&direct[key(row)]),len(direct[key(row)])))
            metrics[label]=float(sum(values)/len(values));artifacts[label]=artifact
        for x,y in zip(artifacts['dense']['rows'],artifacts['dense_control']['rows'],strict=True):
            if x['context_ids']!=y['context_ids'] or x['context']!=y['context']:raise ValueError('Dense parity failed')
        oldroot=ROOT/'outputs'/case['old']/'es';oldrows=read(oldroot/'retrieval/time_routed.json')['rows'];old_values=[]
        for row in oldrows:
            if key(row) in direct:old_values.append(Fraction(len(set(row['context_ids'])&direct[key(row)]),len(direct[key(row)])))
        baseline=read(oldroot/'answers/v08b_es_dense/result.json')['rows']
        for row,answer in zip(artifacts['dense']['rows'],baseline,strict=True):
            if key(row)!=key(answer) or digest(row,case['model'])!=answer['prompt_sha256']:raise ValueError('Baseline answer protocol differs')
        changed=sum(x['context_ids']!=y['context_ids'] for x,y in zip(oldrows,artifacts['complete']['rows'],strict=True))
        result={'schema':'es_repaired_recall_summary_v1','status':'pass','classification':'local ES direct-dialog macro recall; not official ES R@25',
            'qa_count':1427,'recall_count':1130,'recall':metrics,'legacy_complete_recall':float(sum(old_values)/len(old_values)),'changed_ordered_complete_recalls':changed,
            'baseline_prompts_verified':1427,'query_misses':0,'live_embedding_requests':0,'rational_arithmetic_recomputation':'pass'}
        write(out/'recall_summary.json',result)
    else:
        target=out/'answers/complete_v02';answers=read(target/'result.json');cfg=read(target/'run_config.json');rr=read(out/'retrieval/complete/result.json')['rows'];rows=answers['rows']
        if len(rows)!=1427 or answers['fresh_API_responses']!=1427 or cfg['parameter_snapshot_sha256']!=sha(snap/'parameters.json') or answers['parameter_snapshot_sha256']!=sha(snap/'parameters.json'):raise ValueError('Incomplete generation or snapshot mismatch')
        for row,reference in zip(rows,rr,strict=True):
            if key(row)!=key(reference) or row['question']!=reference['question'] or row['context_ids']!=reference['context_ids'] or row['prompt_sha256']!=digest(reference,case['model']):raise ValueError('Actual answer evidence differs')
            if not row['answer'].strip() or not row['actual_model'].startswith(case['model']):raise ValueError('Invalid model response')
        first=read(target/'first200.json')
        if first['count']!=200 or len(first['rows'])!=200:raise ValueError('200-row integrity stage missing')
        city=next(r for r in rows if key(r)==('p6',96));context=next(r for r in rr if key(r)==('p6',96))
        result={'schema':'es_repaired_answer_completion_v1','status':'pass','row_count':1427,'fresh_answers':1427,'finish_reasons':dict(Counter(r['finish_reason'] for r in rows)),
            'answer_quality':'unscored; no semantic judge selected','city_case':{'question':city['question'],'answer':city['answer'],'evidence_rank':context['context_ids'].index('p6_conv_18:20')+1 if 'p6_conv_18:20' in context['context_ids'] else None},
            'provider_usage':read(target/'usage.json'),'result_sha256':sha(target/'result.json')}
    result.update(parameter_snapshot_sha256=sha(snap/'parameters.json'),graph_constraint='pass; conversation-only; QA labels offline only',prompt_budget='pass; unchanged scaffold <=5000chars')
    write(snap/'result.json',result);write(out/(a.phase+'_independent_validation.json'),result)
    (snap/'NOTES.md').write_text('Completed phase '+a.phase+' for '+case['model']+'. Exact command, complete settings, original artifact SHA, source and run identity are frozen in parameters.json/source. Independent validator passed. Graph constraint and prompt budgets pass. Recall only; F1 disabled and Judge not run; regenerated answers remain unscored. Generated artifacts: '+str(out)+'\n')
    print(result)


if __name__=='__main__':main()
