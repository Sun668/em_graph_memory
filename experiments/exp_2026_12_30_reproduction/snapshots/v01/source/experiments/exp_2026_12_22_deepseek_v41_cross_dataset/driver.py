#!/usr/bin/env python3
"""Fresh preparation; no gold labels are passed to graph construction or recall."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import hashlib
import importlib.util
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
EXP = Path(__file__).resolve().parent
OUT = Path(os.environ.get('RESEARCH_OUTPUT_ROOT',str(ROOT / 'outputs/deepseek_v41_cross_dataset'))).resolve()
BASE = ROOT / 'experiments/exp_2026_07_27_locomo_stack_refactor'
sys.path[:0] = [str(ROOT/'code'), str(ROOT), str(BASE)]

from common import llm
from em_graph import EMGraph, EMGraphArtifactStore, EMGraphConfig, QueryEmbeddingArtifact
from em_graph.build.builder import build_em_graph, build_memory_graph, assert_bipartite, _dialog_extraction_text
from em_graph.build.config import ENTITY_EXTRACT_VERSION, ENTITY_EXTRACTION_PROMPT
from em_graph.build.entity_extractor import EntityExtractor
from em_graph.cache import EntityCache, QuestionEntityCache
from em_graph.cache import TextEmbeddingCache
from em_graph.recall.retrieval import extract_question_entity_keys
from em_graph.recall.embedding_index import MemoryEmbeddingIndex, L2_NORMALIZATION


def read(path):
    return json.loads(Path(path).read_text())


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')
    os.replace(temp, path)


def runner():
    spec = importlib.util.spec_from_file_location('fresh_graph_runner', BASE/'run.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Budget:
    def __init__(self, path, cap=8.0):
        self.path, self.cap = Path(path), cap
        self.lock = threading.Lock()
        self.events = []
        self.amount = 0.0
        self.stopped = False
        self.start = time.monotonic()

    def __call__(self, event):
        with self.lock:
            if event.get('input_tokens') is None or (event['operation']=='chat' and event.get('output_tokens') is None):
                raise RuntimeError('Missing provider usage; stop for audit')
            event = {**event, 'output_tokens':event.get('output_tokens') or 0}
            self.events.append(event)
            # Conservative input billing: explicit cache writes can cost 1.25x.
            self.amount += ((event['input_tokens']*.3+event['output_tokens']*1.2)/1e6
                            if event['operation']=='chat' else event['input_tokens']*.02/1e6)
            self.path.parent.mkdir(parents=True,exist_ok=True)
            with self.path.with_suffix('.jsonl').open('a') as handle:
                handle.write(json.dumps(event)+'\n')
            write(self.path, {'estimated_usd':self.amount, 'cap_usd':self.cap,
                             'provider_requests':len(self.events), 'event_log':str(self.path.with_suffix('.jsonl'))})
            if self.amount > self.cap or time.monotonic()-self.start > 12*3600:
                self.stopped = True
                raise RuntimeError('Resource ceiling reached; preserve this run')


class AuditedExtractor(EntityExtractor):
    def __init__(self, *, budget, **kwargs):
        super().__init__(**kwargs)
        self.budget = budget

    def extract(self, text):
        if self.budget.stopped:
            raise RuntimeError('Extraction stopped after a terminal/resource failure')
        try:
            return super().extract(text)
        except Exception:
            self.budget.stopped = True
            raise


def check_env():
    if not os.environ.get('DEEPSEEK_API_KEY'):
        raise RuntimeError('DEEPSEEK_API_KEY must be inherited from the shell environment')
    if not os.environ.get('OPENAI_API_KEY'):
        raise RuntimeError('OPENAI_API_KEY must be inherited')
    if os.environ.get('OPENAI_MODEL', 'deepseek-flash') != 'deepseek-flash':
        raise RuntimeError('This frozen experiment requires deepseek-flash')


def samples(dataset):
    source = ROOT / ('data/locomo10.json' if dataset=='locomo' else 'data/evo_emo_graph_qa.json')
    raw = read(source)
    # Only these conversation fields enter graph construction. QA is separate.
    graph = [{'sample_id':x['sample_id'], 'conversation':x['conversation']} for x in raw]
    questions = [{'sample_id':x['sample_id'], 'qa':[{'question':q['question']} for q in x['qa']]} for x in raw]
    return source, graph, questions


def prepare(args):
    check_env()
    target = OUT / args.dataset / 'preparation'
    if target.exists():
        raise FileExistsError(target)
    snapshot = EXP/'snapshots'/args.run_id/'parameters.json'
    params = read(snapshot)
    if params.get('status')!='frozen' or params['run_id']!=args.run_id:
        raise RuntimeError('Frozen preparation snapshot missing/mismatched')
    target.mkdir(parents=True)
    source, graph_samples, question_samples = samples(args.dataset)
    write(target/'graph_inputs.json', graph_samples)
    write(target/'questions.json', question_samples)
    # For ES the query artifact is bound to this separated question-only file.
    query_data = source if args.dataset=='locomo' else target/'questions.json'
    cache = OUT/args.dataset/'cache'
    if cache.exists():
        raise FileExistsError(f'Fresh cache required: {cache}')
    recovery_reference=params['caches'].get('recovery_manifest')
    if recovery_reference:
        recovery=read(recovery_reference)
        if recovery['status']!='audited_for_preparation_recovery':raise ValueError('Recovery audit did not pass')
        for entry in recovery['reusable_cache_files']:
            origin=Path(entry['path'])
            if sha(origin)!=entry['sha256']:raise ValueError('Recovery source artifact changed')
            destination=cache/entry['relative_path'];destination.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(origin,destination)
    store = EMGraphArtifactStore.from_env(str(cache))
    graph_runner = runner()
    budget = Budget(target/'usage.json', cap=params['cost_limits']['usd'])
    graph_records = []
    entity_cache = EntityCache(str(store.entity_cache_path()))
    extractor = AuditedExtractor(model='deepseek-flash', cache=entity_cache, budget=budget)
    llm.set_api_key_from_env()
    with llm.observe_model_usage(budget, stage=args.dataset+'_fresh_preparation'):
        # New question vectors, not an old artifact or mutable query cache.
        reusable_query=params['caches'].get('reuse_query_artifact')
        shared_root=params['caches'].get('shared_embedding_study_root')
        if reusable_query or shared_root:
            origin=Path(reusable_query or (Path(shared_root)/args.dataset/'preparation/query_vectors.npz'))
            started=time.monotonic()
            while not origin.exists() or (shared_root and not (origin.parent/'query_report.json').exists()):
                if time.monotonic()-started>12*3600:raise TimeoutError('Shared question vectors not available')
                time.sleep(5)
            copied=QueryEmbeddingArtifact.load(origin)
            copied.validate_exact_dataset(read(query_data),dataset_sha256=sha(query_data),model_name='text-embedding-3-small',role='context',normalization=L2_NORMALIZATION)
            shutil.copyfile(origin,target/'query_vectors.npz')
            write(target/'query_report.json',{'status':'pass','source_path':str(origin),'source_sha256':sha(origin),
                'artifact':copied.identity(target/'query_vectors.npz'),'embedding_requests':0,
                'provenance':'validated read-only vectors generated in this new study; no historical published cache'})
        else:
            spec = importlib.util.spec_from_file_location('fresh_queries', BASE/'prepare_query_embeddings.py')
            query_module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(query_module)
            query_module.command_build(argparse.Namespace(
                data_file=str(query_data), embedding_model='text-embedding-3-small',
                normalization=L2_NORMALIZATION, role='context',
                output=str(target/'query_vectors.npz'), report=str(target/'query_report.json')))
        query = QueryEmbeddingArtifact.load(target/'query_vectors.npz')
        text_cache = TextEmbeddingCache(str(store.text_embedding_cache_path('text-embedding-3-small')))
        for position, sample in enumerate(graph_samples):
            sample_record = {'sample_id':sample['sample_id'], 'graphs':{}}
            loaded = {}
            for variant in ['A','B']:
                profile = graph_runner.VARIANTS[variant]['graph']
                profiled = graph_runner._profiled_sample(sample, profile)
                identity = graph_runner._graph_identity(profiled, 'deepseek-flash',
                    memory_only=profile['memory_only'], graph_profile=profile)
                path = store.graph_path(sample['sample_id'], identity=identity)
                if path.exists():
                    if not recovery_reference:raise FileExistsError(path)
                    graph=EMGraph.load_from_file(str(path))
                    if graph.stats.get('partial') or graph.stats.get('cache_identity')!=identity:
                        raise ValueError('Recovery graph identity/complete-state mismatch')
                elif variant=='A':
                    graph = build_memory_graph(profiled, auto_time_words=profile['use_time_annotations'])
                else:
                    graph = build_em_graph(profiled,
                        config=EMGraphConfig(model='deepseek-flash', add_speaker_as_entity=profile['add_speaker_as_entity'], auto_time_words=profile['use_time_annotations']),
                        extractor=extractor, checkpoint_path=str(path), checkpoint_every=40,
                        max_workers=args.workers)
                if variant=='B':
                    # Check both newly extracted and explicitly recovered graphs.
                    misses = []
                    for turns in profiled['conversation'].values():
                        if not isinstance(turns,list): continue
                        for turn in turns:
                            mem = graph.memories['memory:'+str(turn['dia_id'])]
                            txt = _dialog_extraction_text(turn, mem.text_normalized)
                            if txt and entity_cache.get(txt,'deepseek-flash') is None:
                                misses.append(mem.dia_id)
                    if misses:
                        raise RuntimeError(f'Terminal extraction failure: {sample["sample_id"]}: {misses}')
                graph.stats.update(cache_identity=identity, graph_profile=profile,
                    memory_only=profile['memory_only'], prompt_scaffold_chars=len(ENTITY_EXTRACTION_PROMPT.format(text='')) if variant=='B' else 0,
                    graph_constraint={'construction_inputs':['conversation only'], 'qa_question_used':False,'qa_answer_used':False,'qa_evidence_used':False,'qa_category_used':False,'judge_output_used':False})
                assert_bipartite(graph)
                graph.save_to_file(str(path))
                loaded[variant] = graph
                sample_record['graphs'][variant] = {'path':str(path),'sha256':sha(path),'identity':identity,'memories':len(graph.memories),'entities':len(graph.entities)}
            profile = graph_runner.VARIANTS['A']['graph']
            profiled = graph_runner._profiled_sample(sample, profile)
            idx_identity = graph_runner._embedding_identity(profiled,'text-embedding-3-small',graph_profile=profile,normalization=L2_NORMALIZATION,runtime_identity=None)
            index_path = store.embedding_index_path(sample['sample_id'],identity=idx_identity)
            if shared_root:
                origin=Path(shared_root)/args.dataset/'cache/embedding_indexes'/index_path.name
                started=time.monotonic()
                while True:
                    source_preparation=origin.parents[2]/'preparation'
                    report=read(source_preparation/'progress.json') if (source_preparation/'progress.json').exists() else {}
                    completed={r['sample_id'] for r in report.get('records',[])}
                    ready=sample['sample_id'] in completed or report.get('phase')=='question_entities' or (source_preparation/'result.json').exists()
                    if ready and origin.exists():break
                    if time.monotonic()-started>12*3600:raise TimeoutError('Shared Memory vectors not available')
                    time.sleep(5)
                if MemoryEmbeddingIndex.load(str(origin)) is None:raise ValueError('Unsupported shared Memory index; refusing fallback')
                index_path.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(origin,index_path)
            index = MemoryEmbeddingIndex.build(loaded['A'],model_name='text-embedding-3-small',
                normalization=L2_NORMALIZATION,cache_path=str(index_path),text_cache=None if shared_root else text_cache,
                query_cache=query,strict_query_cache=True,use_text_cache=not bool(shared_root))
            # A/B profiles have the same embedding identity; prove it explicitly.
            bp = graph_runner.VARIANTS['B']['graph']
            bident = graph_runner._embedding_identity(graph_runner._profiled_sample(sample,bp),
                'text-embedding-3-small',graph_profile=bp,normalization=L2_NORMALIZATION,runtime_identity=None)
            if idx_identity!=bident:
                raise RuntimeError('Dense and graph Memory index identity differs')
            sample_record['memory_index']={'path':str(index_path),'sha256':sha(index_path),'identity':idx_identity}
            graph_records.append(sample_record)
            write(target/'progress.json',{'phase':'conversation_graphs','completed':position+1,'total':len(graph_samples),'records':graph_records})
        entity_cache.flush()
        # Extract question entities into their own new raw/key caches. No gold.
        qraw=EntityCache(str(store.question_extraction_cache_path()))
        qextract=AuditedExtractor(model='deepseek-flash',cache=qraw,budget=budget)
        qkeys=QuestionEntityCache(str(store.question_entity_cache_path()),namespace=f'{ENTITY_EXTRACT_VERSION}::deepseek-flash')
        rows=[(x['sample_id'],i,q['question']) for x in question_samples for i,q in enumerate(x['qa'])]
        def one(row):
            sid,i,q=row
            keys=extract_question_entity_keys(q,extractor=qextract)
            qkeys.set(sid,i,q,keys)
            return sid,i
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures=[pool.submit(one,row) for row in rows]
            for count,future in enumerate(as_completed(futures),1):
                future.result()
                if count%25==0 or count==len(rows):
                    write(target/'progress.json',{'phase':'question_entities','completed':count,'total':len(rows)})
                    print(f'{args.dataset} question entities {count}/{len(rows)}',flush=True)
        qraw.flush(); qkeys.flush()
    result={'schema':'deepseek_flash_fresh_preparation_v1','status':'pass','dataset':args.dataset,
            'source_dataset':{'path':str(source),'sha256':sha(source)},
            'graph_input':{'path':str(target/'graph_inputs.json'),'sha256':sha(target/'graph_inputs.json')},
            'query_artifact':query.identity(target/'query_vectors.npz'),'qa_count':len(rows),
            'sample_count':len(graph_samples),'cache_root':str(cache),'graphs':graph_records,
            'models':{'extraction':'deepseek-flash','embedding':'text-embedding-3-small','answer':'deepseek-flash','judge':None},
            'parameter_snapshot_sha256':sha(snapshot),'started_with_absent_cache':True,
            'parameter_snapshot_path':str(snapshot),
            'old_published_artifacts_read':False,'explicit_recovery_manifest':recovery_reference,
            'shared_embedding_study_root':shared_root,'graph_constraint':'pass',
            'prompt_budget':{'scaffold_chars':len(ENTITY_EXTRACTION_PROMPT.format(text='')),'limit':5000},
            'separate_question_caches':True,'finished_at':datetime.now().astimezone().isoformat()}
    write(target/'result.json',result)
    snap=EXP/'snapshots'/args.run_id
    write(snap/'result.json',{k:v for k,v in result.items() if k!='graphs'})
    (snap/'NOTES.md').write_text('Fresh preparation passed. Conversation-only graph; QA questions extracted only into separate query caches. No answer F1 or Judge observed. Full artifact manifest: '+str(target/'result.json')+'\n')
    print(json.dumps({'status':'pass','dataset':args.dataset,'qa_count':len(rows)}),flush=True)


def main():
    parser=argparse.ArgumentParser()
    sub=parser.add_subparsers(dest='action',required=True)
    p=sub.add_parser('prepare')
    p.add_argument('--dataset',choices=['locomo','es'],required=True)
    p.add_argument('--run-id',required=True)
    p.add_argument('--workers',type=int,default=8)
    args=parser.parse_args()
    if args.action=='prepare':prepare(args)


if __name__=='__main__':main()
