"""Process-isolated sample scheduling around the unmodified LoCoMo evaluator.

Each child owns its evaluator and injected recall. There are no shared runtime
module patches, mutable query caches, or RNG seeding between children.
"""
import argparse
from pathlib import Path
import sys

from driver import ROOT,write
sys.path.insert(0,str(ROOT/'experiments/exp_2026_07_27_locomo_stack_refactor'))
import formal_graph as formal
from common.llm import set_api_key_from_env
from em_graph import QueryEmbeddingArtifact
from em_graph.cache import QuestionEntityCache
from em_graph.build.config import ENTITY_EXTRACT_VERSION
from locomo_eval import OfficialLoCoMoEvaluator,LoCoMoEvaluationConfig
from point_time_context import PointTimeFirstEvidenceRecall


class StrictTelemetry(formal.CostTelemetry):
    def __init__(self,path,model):
        super().__init__('warm');self.path=Path(path);self.count=0;self.usd=0.0;self.model=model

    def _observe(self,event):
        super()._observe(event)
        if event['stage']=='query_entity':
            raise RuntimeError('Formal recall attempted a live query-entity call')
        if event['stage']=='answer_generation' and event['operation']=='chat':
            actual=str(event.get('actual_model',''))
            if actual!=self.model and not actual.startswith(self.model+'-'):
                raise RuntimeError('Unexpected actual answer model')
            self.count+=1
            input_rate,output_rate=(.3,1.2) if self.model=='deepseek-flash' else (.125,.5)
            self.usd+=(int(event['input_tokens'])*input_rate+int(event['output_tokens'])*output_rate)/1e6
            if self.count%20==0:
                write(self.path,{'stage':'answers','completed_api_answers':self.count,'estimated_usd':self.usd})
            if self.usd>.4:
                raise RuntimeError('Per-conversation answer cost ceiling reached')


def evaluate_sample(job):
    arguments,sample,progress_path=job;args=argparse.Namespace(**arguments)
    set_api_key_from_env()
    rg=formal.graph_runner
    store=rg.EMGraphArtifactStore.from_env(args.cache_dir)
    query=QueryEmbeddingArtifact.load(Path(args.query_artifact))
    settings=rg._recall_parameters_from_args(args)
    full_pool=settings['force_full_pool']
    qcache=None if full_pool else QuestionEntityCache(str(store.question_entity_cache_path()),namespace=f'{ENTITY_EXTRACT_VERSION}::{args.extract_model}')
    if qcache is not None:
        for i,q in enumerate(sample['qa']):
            if qcache.get(sample['sample_id'],i,q['question']) is None:
                raise RuntimeError('Incomplete frozen question-entity coverage')
    recall=rg._load_recall(sample,variant=args.variant,extract_model=args.extract_model,
        embedding_model=args.embedding_model,embedding_normalization=args.embedding_normalization,
        embedding_runtime=args.embedding_runtime_identity,store=store,recall_parameters=settings,
        query_cache=query,strict_query_cache=True,use_text_cache=False,
        question_extractor=None if full_pool else rg._question_extractor(args.extract_model,store),
        question_cache=qcache)
    mapping={str(sample['sample_id']):recall}
    router=rg.EMGraphRecallRouter(mapping)
    if args.reader_context_mode=='point_time_first':router=PointTimeFirstEvidenceRecall(router,mapping)
    telemetry=StrictTelemetry(progress_path,args.answer_model)
    evaluator=OfficialLoCoMoEvaluator(formal._TimedRecallRouter(router,telemetry),
        LoCoMoEvaluationConfig(model=args.answer_model,top_k=args.top_k,rag_mode='dialog',batch_size=1,overwrite=False))
    with telemetry.stage('answer_generation'):
        output=evaluator.evaluate_sample(sample)
    write(progress_path,{'stage':'complete','completed_api_answers':telemetry.count,'qa_count':len(sample['qa']),'estimated_usd':telemetry.usd})
    return {'sample':output,'hits':query.hits,'misses':query.misses,
            'provider_events':telemetry.provider_events,'stage_walls':telemetry.stage_walls,
            'retrieval_latencies':telemetry.retrieval_latencies}
