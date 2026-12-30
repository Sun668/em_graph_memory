"""Generate answers from frozen ES graph evidence; runtime never reads gold."""
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
import hashlib
import json
import subprocess
import sys

from driver import ROOT,EXP,OUT,read,write,sha,Budget,check_env
from common import llm
from es_protocol import system_prompt,clean_answer
from experiments.shared.api_retry import create_with_retry


def messages(row):
    return [{'role':'system','content':system_prompt()},
            {'role':'user','content':'Question: '+row['question']+'\nRelevant Memory:\n'+row['context']}]


def digest(row):
    request={'model':'deepseek-flash','thinking':{'type':'disabled'},'max_tokens':128,'temperature':0,'messages':messages(row)}
    return hashlib.sha256(json.dumps(request,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def main():
    p=argparse.ArgumentParser();p.add_argument('--run-id',required=True)
    p.add_argument('--variant',choices=['A','B','time_routed','time_all_first_sensitivity'],required=True)
    p.add_argument('--workers',type=int,default=8);p.add_argument('--paired-graph-control')
    args=p.parse_args();check_env()
    params_path=EXP/'snapshots'/args.run_id/'parameters.json';params=read(params_path)
    if params['status']!='frozen' or params['run_id']!=args.run_id:raise ValueError('Unfrozen answer settings')
    target=OUT/'es/answers'/args.run_id
    if target.exists():raise FileExistsError(target)
    recalled_path=OUT/'es/retrieval'/(args.variant+'.json')
    if sha(recalled_path)!=params['retrieval']['artifact_sha256']:raise ValueError('Frozen retrieval SHA changed')
    rows=read(recalled_path)['rows']
    if len(rows)!=1427:raise ValueError('Full ES coverage required')
    paired={}
    if args.paired_graph_control:
        control=read(args.paired_graph_control)
        if control['status']!='complete' or control['variant']!='B':raise ValueError('Invalid matched graph control')
        paired={(x['sample_id'],x['qa_index']):x for x in control['rows']}
    target.mkdir(parents=True)
    write(target/'run_config.json',{**params,'parameter_snapshot_sha256':sha(params_path),
        'condition_directory_was_absent':True,'source_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()})
    # Calls use the repository's single common client. Preserve a two-message
    # ES protocol by submitting the message list through that client's SDK.
    client=llm._get_chat_client('deepseek-flash')
    budget=Budget(target/'usage.json',cap=params['cost_limits']['usd'])
    outputs={};reused=0
    def _one(row):
        identity=(row['sample_id'],row['qa_index']);fingerprint=digest(row)
        previous=paired.get(identity)
        if previous and previous['prompt_sha256']==fingerprint:
            return {**previous,'provenance':'same-experiment graph answer; identical full prompt'},False
        response=create_with_retry(client.chat.completions.create,retry_log=target/'transport_retries.jsonl',model='deepseek-flash',messages=messages(row),
            max_tokens=128,temperature=0,extra_body={'thinking':{'type':'disabled'}},timeout=60)
        if response.model!='deepseek-flash' and not response.model.startswith('deepseek-flash-'):
            raise ValueError('Actual answer model differs from frozen model')
        llm.record_model_usage(operation='chat',requested_model='deepseek-flash',response=response,wall_seconds=0)
        text=response.choices[0].message.content
        if not str(text or '').strip():raise ValueError('Empty model output; do not silently score an API failure')
        return {'sample_id':row['sample_id'],'qa_index':row['qa_index'],'question':row['question'],
            'answer':clean_answer(text),'raw_answer':text,'context_ids':row['context_ids'],
            'prompt_sha256':fingerprint,'actual_model':response.model,'response_id':response.id,
            'finish_reason':response.choices[0].finish_reason,'usage':response.usage.model_dump(),
            'provenance':'fresh API answer'},True
    def one(row):
        if budget.stopped:raise RuntimeError('Stopped after a terminal answer-generation failure')
        try:return _one(row)
        except Exception:
            budget.stopped=True
            raise
    by_user={}
    for i,row in enumerate(rows):by_user.setdefault(row['sample_id'],[]).append(i)
    order=[v[j] for j in range(max(map(len,by_user.values()))) for v in by_user.values() if j<len(v)]
    preflight=order[:200];rest=[i for i in range(len(rows)) if i not in set(preflight)]
    with llm.observe_model_usage(budget,stage='es_answer_generation'):
        for stage,indices in [('first200',preflight),('remaining',rest)]:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futures={pool.submit(one,rows[i]):i for i in indices}
                for future in as_completed(futures):
                    value,fresh=future.result();outputs[futures[future]]=value
                    if not fresh:reused+=1
                    with (target/'answers.jsonl').open('a') as handle:handle.write(json.dumps(value,ensure_ascii=False)+'\n')
                    if len(outputs)%25==0 or len(outputs)==len(rows):
                        write(target/'progress.json',{'completed':len(outputs),'total':len(rows),'shared_identical_prompts':reused})
                        print(args.run_id,len(outputs),'/',len(rows),'answers',flush=True)
            if stage=='first200':
                write(target/'stage200.json',{'schema':'es_answers_v1','status':'partial200','variant':args.variant,
                    'rows':[outputs[i] for i in sorted(outputs)],'scope':'predefined round-robin first200, no quality tuning'})
                subprocess.run([sys.executable,str(EXP/'score_es.py'),'--answers',str(target/'stage200.json'),
                                '--output',str(target/'stage200_f1.json'),'--allow-partial'],check=True,cwd=ROOT)
    result={'schema':'es_answers_v1','status':'complete','variant':args.variant,
            'rows':[outputs[i] for i in range(len(rows))], 'row_count':len(rows),
            'shared_identical_prompt_answers':reused,'parameter_snapshot_sha256':sha(params_path),
            'retrieval_sha256':sha(recalled_path),'judge_calls':0,'gold_read_by_generator':False}
    write(target/'result.json',result)
    print(args.run_id,'complete',len(rows),'answers',flush=True)


if __name__=='__main__':main()
