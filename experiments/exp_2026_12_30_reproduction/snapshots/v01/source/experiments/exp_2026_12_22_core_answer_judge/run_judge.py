"""Snapshot-bound, blind, strict-JSON offline judge runner; no answer generation."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
from pathlib import Path
import json
import os
import subprocess
import sys
import threading
import time

from protocol import ROOT,EXP,OUT,CASES,read,write,sha,object_sha,request,parse,fixtures,vendor_check
sys.path[:0]=[str(ROOT/'code'),str(ROOT)]
from common import llm
from experiments.shared.api_retry import create_with_retry


class Budget:
    def __init__(self,target,case,limit):
        self.target=target;self.case=case;self.limit=limit;self.amount=0.;self.count=0;self.lock=threading.Lock();self.stopped=threading.Event()
    def record(self,response,request_sha,attempt,taskid):
        with self.lock:
            u=response.usage
            if not u or u.prompt_tokens is None or u.completion_tokens is None:raise ValueError('Provider usage missing')
            actual=str(response.model)
            if actual!=self.case['model'] and not actual.startswith(self.case['model']+'-'):raise ValueError('Unexpected judge model')
            value=(u.prompt_tokens*self.case['input_rate']+u.completion_tokens*self.case['output_rate'])/1e6
            self.amount+=value;self.count+=1
            event={'task_id':taskid,'attempt':attempt,'request_sha256':request_sha,'response_id':response.id,'actual_model':actual,
                   'system_fingerprint':getattr(response,'system_fingerprint',None),'usage':u.model_dump(),'finish_reason':response.choices[0].finish_reason,
                   'raw_content':response.choices[0].message.content,'estimated_usd':value}
            with (self.target/'provider_responses.jsonl').open('a') as f:f.write(json.dumps(event,ensure_ascii=False)+'\n')
            write(self.target/'usage.json',{'successful_provider_responses':self.count,'estimated_usd':self.amount,'cap_usd':self.limit,'includes_reasoning_tokens':True})
            if self.amount>self.limit:self.stopped.set();raise RuntimeError('Condition estimated cost ceiling reached')
            return event


def start(params,path):
    if params['status']!='frozen':raise ValueError('Frozen parameters required')
    vendor_check()
    for source,digest in params['source']['files'].items():
        if sha(ROOT/source)!=digest:raise ValueError('Source SHA mismatch: '+source)
    if subprocess.check_output(['git','status','--porcelain'],cwd=ROOT,text=True).strip():raise ValueError('Committed clean source required')
    for source,digest in params['dataset']['source_files'].items():
        if sha(ROOT/source)!=digest:raise ValueError('Input/source prediction changed: '+source)
    if sha(params['dataset']['input_file'])!=params['dataset']['input_sha256']:raise ValueError('Task artifact changed')
    target=Path(params['caches']['condition_dir'])
    if target.exists():raise FileExistsError(target)
    target.mkdir(parents=True);write(target/'run_config.json',{**params,'parameter_snapshot_sha256':sha(path),'runtime_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),'condition_was_absent':True})
    return target


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--parameters',type=Path,required=True);a=parser.parse_args();p=read(a.parameters)
    target=start(p,a.parameters);case=p['models']['case'];config=CASES[case];client=llm._get_chat_client(config['model'])
    tasks=fixtures() if p['sampling']['phase']=='wiring' else read(p['dataset']['input_file'])
    budget=Budget(target,config,p['cost_limits']['usd']);completed={};begin=time.monotonic()
    def one(index):
        task=tasks[index];args=request(task,case);req_sha=object_sha(args)
        for attempt in range(1,4):
            if budget.stopped.is_set() or time.monotonic()-begin>p['resources']['timeout_hours']*3600:raise RuntimeError('Stopped/resource timeout')
            response=create_with_retry(client.chat.completions.create,retry_log=target/'transport_retries.jsonl',timeout=120,**args)
            event=budget.record(response,req_sha,attempt,task['task_id'])
            try:
                if event['finish_reason']!='stop':raise ValueError('Judge response not complete: '+event['finish_reason'])
                score=parse(event['raw_content'])
                return {'task_id':task['task_id'],**score,'request_sha256':req_sha,'response_id':response.id,'actual_model':response.model,
                    'system_fingerprint':event['system_fingerprint'],'attempts':attempt,'usage':event['usage']}
            except (ValueError,TypeError,json.JSONDecodeError) as error:
                with budget.lock:
                    with (target/'format_failures.jsonl').open('a') as f:f.write(json.dumps({'task_id':task['task_id'],'response_id':response.id,'attempt':attempt,'type':type(error).__name__,'error':str(error),'zero_score_assigned':False})+'\n')
                if attempt==3:budget.stopped.set();raise ValueError('Unresolved judge response, no zero fallback: '+task['task_id']) from error
    try:
        with ThreadPoolExecutor(max_workers=p['resources']['workers']) as pool:
            pending={pool.submit(one,i):i for i in range(len(tasks))}
            for future in as_completed(pending):
                try:row=future.result()
                except Exception:budget.stopped.set();[f.cancel() for f in pending];raise
                completed[pending[future]]=row
                with (target/'judgements.jsonl').open('a') as f:f.write(json.dumps(row,ensure_ascii=False)+'\n')
                if len(completed)%25==0 or len(completed)==len(tasks):
                    write(target/'progress.json',{'completed':len(completed),'total':len(tasks),'phase':p['sampling']['phase'],'case':case});print(p['run_id'],len(completed),'/',len(tasks),flush=True)
        rows=[completed[i] for i in range(len(tasks))]
        result={'schema':'semantic_judge_condition_v1','status':'complete','case':case,'row_count':len(rows),'rows':rows,'input_sha256':p['dataset']['input_sha256'],
            'parameter_snapshot_sha256':sha(a.parameters),'classification':'non-metric wiring diagnostic' if p['sampling']['phase']=='wiring' else 'full saved-answer local0/1/2 core semantic grading; LoCoMo non-official diagnostic',
            'gold_used_offline_only':True,'graph_or_answer_generation_calls':0,'F1_computed':False}
        if p['sampling']['phase']=='wiring':result['fixture_matches']=[{'task_id':t['task_id'],'expected':t['expected_score'],'actual':r['score']} for t,r in zip(tasks,rows,strict=True)]
        write(target/'result.json',result)
    except Exception as error:
        write(target/'failure.json',{'schema':'semantic_judge_failure_v1','status':'failed','error_type':type(error).__name__,'error':str(error),'retained_answers':len(completed),'resumption':'forbidden; snapshot and partials preserved','zero_fallback':False});raise


if __name__=='__main__':main()
