"""Bind every existing answer to the same unchanged reference-only protocol."""
from pathlib import Path
import shutil

from protocol import ROOT,EXP,OUT,OLDOUT,DATASETS,read,write,sha,fixtures,vendor_check


def main():
    target=OUT/'inputs'
    if target.exists():raise FileExistsError(target)
    vendor_check();old=read(OLDOUT/'inputs/manifest.json')
    for name,digest in old['sources'].items():
        if sha(ROOT/name)!=digest:raise ValueError('Original dataset/prediction changed: '+name)
    records=[]
    for dataset in DATASETS:
        path=OLDOUT/'inputs'/(dataset+'_full_corpus.json')
        if sha(path)!=old['artifacts'][str(path.relative_to(ROOT))]:raise ValueError('Original full corpus changed')
        rows=read(path)
        for model in ['luna','deepseek']:
            for method in ['dense','complete']:
                tasks=[r for r in rows if r['answer_model']==model and r['method']==method]
                n=1986 if dataset=='locomo' else 1427
                assert len(tasks)==n and len({r['task_id'] for r in tasks})==n
                dest=target/f'{dataset}_{model}_{method}.json';write(dest,tasks)
                records.append({'dataset':dataset,'answer_model':model,'method':method,'qa_count':n,'path':str(dest),'sha256':sha(dest)})
    write(target/'wiring.json',fixtures())
    result={'schema':'simple_core_judge_input_v1','status':'pass','source_files':old['sources'],'conditions':records,'total_answers':13652,
        'reference_policy':old['reference_audit'],'prediction':'unchanged delivered answer from validated dense and current complete conditions','no_source_conversation_in_judge_payload':True,
        'no_extra_information_verification':True,'manual_reference_or_score_overrides':0,'graph_constraint':'pass; all gold/QA read only offline, original graphs/recall/answers unchanged'}
    write(target/'manifest.json',result);snap=EXP/'snapshots/input_audit_v01';snap.mkdir(parents=True);write(snap/'result.json',result)
    for name in ['prepare.py','protocol.py']:shutil.copyfile(EXP/name,snap/name)
    (snap/'NOTES.md').write_text('All8 full answer conditions identity-bound,13652 rows, no old score reused. Original reference mapping retained across every method (LoCoMo category5 canonical refusal, category3 first semicolon segment; ES concrete references kept). No source dialogue supplied to judge, no case-specific correction or manual score patch. All graph/inference data unchanged; prompts bounded. No API calls.\n')
    print('All8 conditions prepared,13652 unchanged answers, one reference-only core correctness rubric.')


if __name__=='__main__':main()
