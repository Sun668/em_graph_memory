"""Versioned ES graph repair, strict cached recall, and unscored fresh answers."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor,as_completed
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

ROOT=Path(__file__).resolve().parents[2]
EXP=Path(__file__).resolve().parent
LUNA=ROOT/'experiments/exp_2026_12_22_gpt6_luna_cross_dataset'
BASE=ROOT/'experiments/exp_2026_07_27_locomo_stack_refactor'
OUTPUT=ROOT/'outputs/es_sequence_repair_v02'
sys.path[:0]=[str(ROOT/'code'),str(ROOT),str(LUNA)]
from common import llm
from em_graph import EMGraph,QueryEmbeddingArtifact
from em_graph.build.builder import ensure_memory_sequence_edges,assert_bipartite,_parse_memory_datetime,MEMORY_SEQUENCE_VERSION
from em_graph.cache import EMGraphArtifactStore,QuestionEntityCache
from em_graph.build.config import ENTITY_EXTRACT_VERSION
from es_protocol import system_prompt,clean_answer
from retrieve import reader_time
from experiments.shared.api_retry import create_with_retry

CASES={'luna':{'model':'gpt-6-luna','old':'gpt6_luna_cross_dataset_v02','input_rate':.125,'output_rate':.5},
       'deepseek':{'model':'deepseek-flash','old':'deepseek_v41_cross_dataset','input_rate':.3,'output_rate':1.2}}


def read(path):return json.loads(Path(path).read_text())
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def write(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp');temp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n');os.replace(temp,path)
def key(row):return str(row['sample_id']),int(row['qa_index'])
def runner():
    spec=importlib.util.spec_from_file_location('sequence_repair_active_stack',BASE/'run.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


def messages(row):
    return [{'role':'system','content':system_prompt()},
            {'role':'user','content':'Question: '+row['question']+'\nRelevant Memory:\n'+row['context']}]


def request(row,model):
    shared={'model':model,'messages':messages(row)}
    if model=='gpt-6-luna':return {**shared,'reasoning_effort':'none','max_completion_tokens':128}
    return {**shared,'max_tokens':128,'temperature':0,'extra_body':{'thinking':{'type':'disabled'}}}


def digest(row,model):
    # Retain the exact historical request digest, including its wire-field naming.
    payload=request(row,model)
    if model=='deepseek-flash':payload={**payload,'thinking':payload.pop('extra_body')['thinking']};payload.pop('extra_body',None)
    return hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def check_start(args):
    params=read(args.parameters)
    if params['status']!='frozen' or params['model_case']!=args.model or params['phase']!=args.phase:raise ValueError('Frozen settings mismatch')
    if 'f1' not in read(LUNA/'evaluation_policy.json')['disabled_metrics']:raise ValueError('Unexpected current metric policy')
    for name,value in params['source']['files'].items():
        if sha(ROOT/name)!=value:raise ValueError('Source changed since freeze: '+name)
    if sha(ROOT/'data/evo_emo_graph_qa.json')!=params['dataset']['sha256']:raise ValueError('Dataset changed')
    if subprocess.check_output(['git','status','--porcelain'],cwd=ROOT,text=True).strip():raise ValueError('Committed clean source required')
    target=Path(params['caches']['condition_dir'])
    if target.exists():raise FileExistsError(target)
    return params,target


def audit_order(graph,sample):
    positions={str(t['dia_id']):i for ts in sample['conversation'].values() if isinstance(ts,list) for i,t in enumerate(ts,1)}
    def expected_key(m):
        stamp=_parse_memory_datetime(m.date_time)
        return (0 if stamp else 1,stamp or datetime.max,m.session_num,positions[m.dia_id],m.dia_id)
    ordered=sorted(graph.memories.values(),key=expected_key)
    expected={(a.dia_id,b.dia_id) for a,b in zip(ordered,ordered[1:])}
    actual={(graph.memories[e.src_memory_id].dia_id,graph.memories[e.dst_memory_id].dia_id) for e in graph.memory_edges if e.edge_type.value=='next'}
    if actual!=expected:raise ValueError('Graph sequence differs from original conversation order')
    return len(actual)


def prepare(args,params,target):
    case=CASES[args.model];old=ROOT/'outputs'/case['old']/'es';original=read(old/'preparation/result.json')
    if original['status']!='pass' or read(old/'preparation/independent_validation.json')['status']!='pass':raise ValueError('Original preparation not validated')
    graph_path=old/'preparation/graph_inputs.json';question_path=old/'preparation/questions.json'
    if sha(graph_path)!=original['graph_input']['sha256']:raise ValueError('Original conversation input changed')
    samples=read(graph_path);questions=read(question_path)
    if any(set(s)!={'sample_id','conversation'} for s in samples) or any(set(q)!={'question'} for s in questions for q in s['qa']):raise ValueError('Unstripped graph/query input')
    if (target.parent/'cache').exists():raise FileExistsError('Fresh repaired cache namespace required')
    target.mkdir(parents=True)
    for name in ['graph_inputs.json','questions.json','query_vectors.npz']:shutil.copyfile(old/'preparation'/name,target/name)
    artifact=QueryEmbeddingArtifact.load(target/'query_vectors.npz')
    artifact.validate_exact_dataset(questions,dataset_sha256=sha(target/'questions.json'),model_name='text-embedding-3-small',role='context',normalization='l2_float32_v1')
    if sha(target/'query_vectors.npz')!=original['query_artifact']['sha256']:raise ValueError('Query vector bytes changed')
    store=EMGraphArtifactStore.from_env(str(target.parent/'cache'));rg=runner();records=[]
    for filename in ['conversation_entities.json','question_entities.json']:
        source=Path(original['cache_root'])/'entities'/filename;dest=store.entity_cache_path() if filename=='conversation_entities.json' else store.question_entity_cache_path()
        dest=Path(dest);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,dest)
    for sample,record in zip(samples,original['graphs'],strict=True):
        if sample['sample_id']!=record['sample_id']:raise ValueError('Source graph order mismatch')
        item={'sample_id':sample['sample_id'],'graphs':{}}
        for variant in ['A','B']:
            source=Path(record['graphs'][variant]['path'])
            if sha(source)!=record['graphs'][variant]['sha256']:raise ValueError('Original graph hash changed')
            graph=EMGraph.load_from_file(str(source));assert_bipartite(graph)
            if graph.stats.get('partial') or graph.stats['cache_identity']!=record['graphs'][variant]['identity']:raise ValueError('Invalid original graph')
            before=graph.to_dict()
            if len(graph.memories)!=sum(len(v) for v in sample['conversation'].values() if isinstance(v,list)):raise ValueError('Incomplete Memory coverage')
            for ts in sample['conversation'].values():
                if isinstance(ts,list):
                    for turn in ts:
                        m=graph.memories['memory:'+str(turn['dia_id'])]
                        if m.text!=str(turn.get('text') or '') or m.speaker!=str(turn.get('speaker') or ''):raise ValueError('Conversation text mismatch')
            ensure_memory_sequence_edges(graph);count=audit_order(graph,sample)
            for name in ['memories','entities','edges']:
                if graph.to_dict()[name]!=before[name]:raise ValueError('Repair changed nodes or mentions')
            profile=rg.VARIANTS[variant]['graph'];profiled=rg._profiled_sample(sample,profile)
            identity=rg._graph_identity(profiled,case['model'],memory_only=profile['memory_only'],graph_profile=profile)
            if identity==record['graphs'][variant]['identity']:raise ValueError('Graph identity was not versioned')
            graph.stats.update(cache_identity=identity,memory_sequence_version=MEMORY_SEQUENCE_VERSION,memory_edge_count=len(graph.memory_edges))
            dest=store.graph_path(sample['sample_id'],identity=identity);dest.parent.mkdir(parents=True,exist_ok=True);graph.save_to_file(str(dest))
            item['graphs'][variant]={'path':str(dest),'sha256':sha(dest),'identity':identity,'next_edges':count,'original_sha256':sha(source),'nodes_and_mentions_unchanged':True}
        identity=rg._embedding_identity(rg._profiled_sample(sample,rg.VARIANTS['B']['graph']),'text-embedding-3-small',graph_profile=rg.VARIANTS['B']['graph'],normalization='l2_float32_v1',runtime_identity=None)
        if identity!=record['memory_index']['identity']:raise ValueError('Memory index identity changed')
        source=Path(record['memory_index']['path'])
        if sha(source)!=record['memory_index']['sha256']:raise ValueError('Original Memory index changed')
        dest=store.embedding_index_path(sample['sample_id'],identity=identity);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,dest)
        item['memory_index']={'path':str(dest),'sha256':sha(dest),'identity':identity};records.append(item)
    result={'schema':'es_sequence_repair_preparation_v1','status':'pass','qa_count':1427,'sample_count':18,'graphs':records,
            'cache_root':str(target.parent/'cache'),'query_artifact':artifact.identity(target/'query_vectors.npz'),
            'graph_constraint':'pass; only immutable conversation-built nodes/entities/mentions reused; source turn-order edges rebuilt',
            'new_extraction_embedding_requests':0,'parameter_snapshot_sha256':sha(args.parameters),'source_preparation_sha256':sha(old/'preparation/result.json')}
    write(target/'result.json',result);print(args.model,'prepared18 versioned graphs; unchanged entities/vectors',flush=True)


class NoLiveExtractor:
    def extract(self,text):raise RuntimeError('Live question extraction forbidden')


def retrieve(args,params,target):
    case=CASES[args.model];prep=target.parent/'preparation';manifest=read(prep/'result.json');rg=runner()
    samples=read(prep/'graph_inputs.json');questions={s['sample_id']:s['qa'] for s in read(prep/'questions.json')}
    store=EMGraphArtifactStore.from_env(manifest['cache_root']);qcache=QuestionEntityCache(str(store.question_entity_cache_path()),namespace=f'{ENTITY_EXTRACT_VERSION}::{case["model"]}')
    for sample in samples:
        for i,q in enumerate(questions[sample['sample_id']]):
            if qcache.get(sample['sample_id'],i,q['question']) is None:raise ValueError('Incomplete prepared query entities')
    target.mkdir(parents=True);results={};graphs={}
    def reject(event):raise RuntimeError('Live model request forbidden in retrieval')
    with llm.observe_model_usage(reject,stage='read_only_retrieval'):
        for label,variant in [('dense','A'),('dense_control','B_embed'),('complete','B')]:
            artifact=QueryEmbeddingArtifact.load(prep/'query_vectors.npz');rows=[]
            for sample in samples:
                recall=rg._load_recall(sample,variant=variant,extract_model=case['model'],embedding_model='text-embedding-3-small',
                    embedding_normalization='l2_float32_v1',embedding_runtime=None,store=store,recall_parameters=rg.VARIANTS[variant]['recall'],
                    query_cache=artifact,strict_query_cache=True,use_text_cache=False,question_extractor=NoLiveExtractor(),question_cache=qcache)
                for i,q in enumerate(questions[sample['sample_id']]):
                    answer=recall.recall(sample,i,q['question'],25)
                    row={'sample_id':sample['sample_id'],'qa_index':i,'question':q['question'],'context_ids':list(answer.context_ids),'context':answer.context}
                    if len(row['context_ids'])!=25 or len(set(row['context_ids']))!=25:raise ValueError('Top25 failed')
                    if label=='complete':row['context'],row['reader_substitutions']=reader_time(recall.graph,row,dataset='es')
                    rows.append(row)
            usage=artifact.usage(qa_count=1427,required_lookup_count=1427)
            if usage['cache_misses'] or usage['live_embedding_requests']:raise ValueError('Formal query cache miss')
            results[label]={'schema':'es_sequence_repair_retrieval_v1','status':'pass','rows':rows,'query_usage':usage,'top_k':25,
                            'query_artifact':manifest['query_artifact'],'parameter_snapshot_sha256':sha(args.parameters)}
            write(target/label/'result.json',results[label])
    for a,b in zip(results['dense']['rows'],results['dense_control']['rows'],strict=True):
        if a['context_ids']!=b['context_ids'] or a['context']!=b['context']:raise ValueError('Dense/graph-dense parity failed')
    old=ROOT/'outputs'/case['old']/'es';previous=read(old/'retrieval/A.json')['rows'];baseline=read(old/'answers/v08b_es_dense/result.json')['rows']
    if read(old/'answers/v08b_es_dense/validation.json')['status']!='pass':raise ValueError('Old baseline not validated')
    for row,reference,answer in zip(results['dense']['rows'],previous,baseline,strict=True):
        if key(row)!=key(reference) or key(row)!=key(answer) or row['context_ids']!=reference['context_ids'] or row['context']!=reference['context'] or digest(row,case['model'])!=answer['prompt_sha256']:
            raise ValueError('Unchanged dense answer protocol cannot be proven')
    write(target/'validation.json',{'schema':'es_repaired_retrieval_validation_v1','status':'pass','rows':1427,'dense_control_parity':True,
          'historical_dense_order_context_and_full_prompt_parity':True,'baseline_provenance':str(old/'answers/v08b_es_dense/result.json'),
          'baseline_sha256':sha(old/'answers/v08b_es_dense/result.json'),'query_misses':0,'live_requests':0})
    print(args.model,'1427 complete recalls; dense/control/baseline parity pass',flush=True)


class Meter:
    def __init__(self,target,case,cap):self.target=target;self.case=case;self.cap=cap;self.amount=0.;self.lock=threading.Lock();self.events=[];self.stopped=False
    def __call__(self,event):
        with self.lock:
            if event['operation']!='chat' or event['input_tokens'] is None or event['output_tokens'] is None:raise ValueError('Unexpected provider usage')
            if event['actual_model']!=self.case['model'] and not event['actual_model'].startswith(self.case['model']+'-'):raise ValueError('Unexpected provider model')
            self.events.append(event);self.amount+=(event['input_tokens']*self.case['input_rate']+event['output_tokens']*self.case['output_rate'])/1e6
            with (self.target/'usage.jsonl').open('a') as f:f.write(json.dumps(event)+'\n')
            write(self.target/'usage.json',{'provider_responses':len(self.events),'estimated_usd':self.amount,'cap_usd':self.cap})
            if self.amount>self.cap:self.stopped=True;raise RuntimeError('Cost ceiling reached')


def answers(args,params,target):
    case=CASES[args.model];retrieval=target.parents[1]/'retrieval/complete/result.json';audit=read(target.parents[1]/'retrieval/validation.json')
    if audit['status']!='pass' or sha(retrieval)!=params['retrieval']['artifact_sha256']:raise ValueError('Validated frozen retrieval required')
    rows=read(retrieval)['rows'];target.mkdir(parents=True)
    write(target/'run_config.json',{**params,'parameter_snapshot_sha256':sha(args.parameters),'source_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),'condition_was_absent':True})
    if not os.environ.get('OPENAI_API_KEY') or (args.model=='deepseek' and not os.environ.get('DEEPSEEK_API_KEY')):raise RuntimeError('Inherited provider credentials required')
    client=llm._get_chat_client(case['model']);meter=Meter(target,case,params['cost_limits']['usd']);outputs={}
    def one(i):
        if meter.stopped:raise RuntimeError('Generation stopped')
        start=time.monotonic();response=create_with_retry(client.chat.completions.create,retry_log=target/'transport_retries.jsonl',timeout=60,**request(rows[i],case['model']))
        llm.record_model_usage(operation='chat',requested_model=case['model'],response=response,wall_seconds=time.monotonic()-start)
        text=response.choices[0].message.content
        if not str(text or '').strip():meter.stopped=True;raise ValueError('Empty API response')
        return {'sample_id':rows[i]['sample_id'],'qa_index':rows[i]['qa_index'],'question':rows[i]['question'],
                'answer':clean_answer(text),'raw_answer':text,'context_ids':rows[i]['context_ids'],'prompt_sha256':digest(rows[i],case['model']),
                'actual_model':response.model,'response_id':response.id,'finish_reason':response.choices[0].finish_reason,
                'system_fingerprint':getattr(response,'system_fingerprint',None),'usage':response.usage.model_dump()}
    by_user={}
    for i,row in enumerate(rows):by_user.setdefault(row['sample_id'],[]).append(i)
    order=[indices[j] for j in range(max(map(len,by_user.values()))) for indices in by_user.values() if j<len(indices)]
    first=order[:200];rest=[i for i in range(len(rows)) if i not in set(first)]
    with llm.observe_model_usage(meter,stage='fresh_complete_answers'):
        for stage,indices in [('first200',first),('remaining',rest)]:
            with ThreadPoolExecutor(max_workers=8) as pool:
                jobs={pool.submit(one,i):i for i in indices}
                for future in as_completed(jobs):
                    row=future.result();outputs[jobs[future]]=row
                    with (target/'answers.jsonl').open('a') as f:f.write(json.dumps(row,ensure_ascii=False)+'\n')
                    if len(outputs)%25==0 or len(outputs)==1427:
                        write(target/'progress.json',{'completed':len(outputs),'total':1427,'phase':stage});print(args.model,len(outputs),'/1427 answers',flush=True)
            if stage=='first200':write(target/'first200.json',{'status':'wiring_validated_no_score_gate','count':200,'rows':[outputs[i] for i in sorted(outputs)]})
    result={'schema':'es_repaired_answers_unscored_v1','status':'complete','row_count':len(rows),'rows':[outputs[i] for i in range(len(rows))],
            'parameter_snapshot_sha256':sha(args.parameters),'retrieval_sha256':sha(retrieval),'answer_quality':'not graded; no replacement semantic metric selected',
            'judge_calls':0,'gold_read_by_generator':False,'fresh_API_responses':len(meter.events)}
    write(target/'result.json',result)


def main():
    p=argparse.ArgumentParser();p.add_argument('--phase',choices=['prepare','retrieve','answers'],required=True);p.add_argument('--model',choices=CASES,required=True);p.add_argument('--parameters',type=Path,required=True);args=p.parse_args()
    params,target=check_start(args)
    {'prepare':prepare,'retrieve':retrieve,'answers':answers}[args.phase](args,params,target)


if __name__=='__main__':main()
