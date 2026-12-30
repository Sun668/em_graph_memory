"""Validate saved predictions and freeze a balanced blind calibration corpus."""
from __future__ import annotations
from collections import Counter
from pathlib import Path
import random
import shutil
import subprocess

from protocol import ROOT,EXP,OUT,LUNA,DATASETS,SEED,read,write,sha,object_sha,qkey,reference,select_questions,vendor_check


def main():
    target=OUT/'inputs'
    if target.exists():raise FileExistsError(target)
    vendor_check();sources={};source_info=[];question_sets={};all_tasks={};selection={}
    for dataset,path in DATASETS.items():
        samples=read(path);sources[str(path.relative_to(ROOT))]=sha(path)
        refs=[];gold={}
        for sample in samples:
            for i,q in enumerate(sample['qa']):
                ref,mode=reference(dataset,q)
                r={'dataset':dataset,'sample_id':sample['sample_id'],'qa_index':i,'question':q['question'],
                   'reference_answer':ref,'reference_mode':mode,'original_reference':q.get('answer',''),
                   'stratum':str(q['category']) if dataset=='locomo' else q['capability']}
                refs.append(r);gold[qkey(r)]=q
        expected=1986 if dataset=='locomo' else 1427
        if len(refs)!=expected:raise ValueError('Dataset length changed')
        selected=select_questions(refs,dataset);selection[dataset]=selected;wanted={qkey(r) for r in selected};tasks=[]
        for model,folder in [('luna','gpt6_luna_cross_dataset_v02'),('deepseek','deepseek_v41_cross_dataset')]:
            for method,runid in [('dense','v05b_locomo_dense'),('complete','v07_locomo_time')]:
                if dataset=='locomo':
                    base=ROOT/'outputs'/folder/'locomo/answers'/runid
                    cfg=read(base/'run_config.json');key=cfg['prediction_key'];source=base/'predictions.json';validation=base/'validation.json'
                    if read(validation)['status']!='pass':raise ValueError('Unvalidated saved LoCoMo predictions')
                    loaded=read(source);rows=[]
                    for sample in loaded:
                        for i,q in enumerate(sample['qa']):
                            rows.append({'sample_id':sample['sample_id'],'qa_index':i,'question':q['question'],'answer':q[key],'context_ids':q[key+'_context'],'finish_reason':'not retained per QA in this prediction artifact'})
                            if q.get('answer')!=gold[(sample['sample_id'],i)].get('answer') or q.get('category')!=gold[(sample['sample_id'],i)].get('category'):raise ValueError('LoCoMo reference mismatch')
                    source_info.append({'dataset':dataset,'model':model,'method':method,'path':str(source),'run_config':cfg,'validation_sha256':sha(validation)})
                else:
                    base=ROOT/'outputs'/folder/'es/answers/v08b_es_dense' if method=='dense' else ROOT/'outputs/es_sequence_repair_v02'/model/'answers/complete_v02'
                    source=base/'result.json';validation=base/'validation.json' if method=='dense' else base.parents[1]/'answers_independent_validation.json'
                    if read(validation)['status']!='pass':raise ValueError('Unvalidated saved ES answers')
                    rows=read(source)['rows'];source_info.append({'dataset':dataset,'model':model,'method':method,'path':str(source),'run_config':read(base/'run_config.json'),'validation_sha256':sha(validation)})
                source_digest=sha(source);sources[str(source.relative_to(ROOT))]=source_digest
                if [qkey(r) for r in rows]!=[qkey(r) for r in refs]:raise ValueError('Saved answer row identity/order differs')
                for row,ref in zip(rows,refs,strict=True):
                    if row['question']!=ref['question'] or len(row['context_ids'])!=25 or len(set(row['context_ids']))!=25:raise ValueError('Question/top25 evidence mismatch')
                    t={**ref,'answer_model':model,'method':method,'candidate_answer':row['answer'],'source_path':str(source),'source_sha256':source_digest,'source_finish_reason':row.get('finish_reason'),
                       'task_id':object_sha([dataset,model,method,*qkey(row)])[:24]}
                    tasks.append(t)
        if len(tasks)!=expected*4:raise ValueError('Four-condition corpus incomplete')
        blind=[t for t in tasks if qkey(t) in wanted];random.Random(SEED+int(dataset=='es')).shuffle(blind)
        if len(blind)!=800:raise ValueError('Calibration coverage differs')
        question_sets[dataset]=refs;all_tasks[dataset]=tasks
        write(target/(dataset+'_calibration.json'),blind);write(target/(dataset+'_full_corpus.json'),tasks)
    manifest={'schema':'semantic_judge_corpus_v1','status':'pass','source_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        'sources':sources,'source_conditions':source_info,'selection':selection,'sampling':'40/category,200 questions/dataset; stable hash seed20261222,user round robin; ES3 nonunknown abstention references deliberately included',
        'scope':'calibration only; balanced slice means do not estimate full-dataset average','calibration_questions':400,'calibration_answers_per_judge':1600,
        'reference_audit':{'locomo_category5':446,'target':'semantic abstention, never raw distractor answer','category3':'first semicolon segment as pinned existing evaluator','es_abstention_with_concrete_gold':3,'ES_rule':'preserve concrete reference, capability is not a score override'},
        'artifacts':{str(p.relative_to(ROOT)):sha(p) for p in target.glob('*.json')},'graph_constraint':'pass; offline scoring only, no changes to conversation-built graph, recall or predictions',
        'future_full_corpus':13652,'human_calibration':'pending; no synthetic or LLM label counts as human'}
    write(target/'manifest.json',manifest)
    snap=EXP/'snapshots/input_audit_v02';snap.mkdir(parents=True);write(snap/'result.json',{k:v for k,v in manifest.items() if k not in ['source_conditions','selection']})
    write(snap/'selection.json',selection);(snap/'NOTES.md').write_text('Offline source/prediction validation and deterministic pre-result selection. Graph-only runtime constraint preserved; QA/gold read only here.40/category balanced200QA per dataset is diagnostic calibration, not full-dataset quality. No API or model scores. Pinned original reference transformations explicitly recorded.\n')
    shutil.copyfile(Path(__file__),snap/'prepare.py');shutil.copyfile(Path(__file__).with_name('protocol.py'),snap/'protocol.py')
    print('Prepared400 selected QA,1600 answers/judge; full reference corpus13652; original graphs/answers unchanged.')


if __name__=='__main__':main()
