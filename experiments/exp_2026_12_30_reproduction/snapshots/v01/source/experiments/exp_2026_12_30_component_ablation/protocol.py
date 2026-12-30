"""Read-only retrieval budget protocol; no answer generation or judge requests."""
from __future__ import annotations
import contextlib
from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]
EXP=Path(__file__).resolve().parent
OUT=ROOT/'outputs/component_ablation_v01'
PIN=ROOT/'outputs/ablation_source_4cdef3d6/code'
sys.path[:0]=[str(PIN),str(ROOT/'code'),str(ROOT)]
from em_graph import EMGraph,MemoryEmbeddingIndex,QueryEmbeddingArtifact
from em_graph.cache import EMGraphArtifactStore,QuestionEntityCache
from em_graph.cache.text_embeddings import text_digest
from em_graph.recall.service import EMGraphRecall
from em_graph.recall.tokenize import memory_search_text
from em_graph.build.builder import assert_bipartite
from common import llm

MODELS={'luna':('gpt-6-luna','gpt6_luna_cross_dataset_v02'),'deepseek':('deepseek-flash','deepseek_v41_cross_dataset')}
TOP_K=[25]
METHODS={
    'complete': {},
    'noseq': dict(expand_sequence=False),
    'gate_seq': dict(entity_weight=0.,semantic_weight=1.),
    'gate': dict(entity_weight=0.,semantic_weight=1.,expand_sequence=False),
    'entity': dict(entity_weight=1.,semantic_weight=0.),
    'no_speaker': {},
}
SETTINGS={'entity_weight':.3,'semantic_weight':.7,'semantic_score_normalization':'none','expand_sequence':True,'force_full_pool':False,'sequence_secondary_scale':.5,'entity_min_rel_score':.5,'entity_top_k_per_key':20,'who_only_dampen':.25,'degree_discount':True,'fill_to_top_k':True}
PREFLIGHT=Path(__import__('os').environ.get('RESEARCH_PREFLIGHT','research_preflight.py'))

def read(p):return json.loads(Path(p).read_text())
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def write(p,value):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
    temp=p.with_suffix(p.suffix+'.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n');temp.replace(p)
def identity(row):return str(row['sample_id']),int(row['qa_index'])
def prep_path(dataset,model):
    return ROOT/(f'outputs/{MODELS[model][1]}/locomo/preparation' if dataset=='locomo' else f'outputs/es_sequence_repair_v02/{model}/preparation')
def retrieval_settings(method):
    d=dict(SETTINGS)
    d.update(METHODS[method])
    return d

def frozen_check():
    base=ROOT/'code/locomo_eval/vendor';count=0
    for line in (base/'MANIFEST.sha256').read_text().splitlines():
        if not line.strip():continue
        h,name=line.split(maxsplit=1)
        if sha(base/name.lstrip('*'))!=h:raise ValueError('Frozen vendor mismatch: '+name)
        count+=1
    if subprocess.check_output(['git','status','--porcelain','--','code/locomo_eval'],cwd=ROOT,text=True).strip():raise ValueError('Frozen evaluator directory dirty')
    return count

class NoLiveExtractor:
    def extract(self,_):raise RuntimeError('Live entity extraction forbidden')
class ReadOnlyQuestionCache:
    def __init__(self,path,namespace):self.cache=QuestionEntityCache(str(path),namespace=namespace);self.hits=0
    def get(self,*args):
        v=self.cache.get(*args)
        if v is None:raise RuntimeError('Missing question entities; stop instead of making API request')
        self.hits+=1;return v
    def set(self,*_):raise RuntimeError('Question cache is read-only')

def block_network():
    state={'network_attempts':0,'model_usage_events':0}
    def audit(event,args):
        if event in {'socket.connect','socket.getaddrinfo','socket.sendto'}:
            state['network_attempts']+=1;raise RuntimeError('Network requests forbidden in zero-token component ablation')
    sys.addaudithook(audit)
    return state

def score_rows(dataset,rows,target):
    """Use frozen LoCoMo math; ES is separately named local macro coverage."""
    raw=read(ROOT/('data/locomo10.json' if dataset=='locomo' else 'data/evo_emo_graph_qa.json'))
    gold={(str(s['sample_id']),i):q for s in raw for i,q in enumerate(s['qa'])}
    if list(gold)!=[identity(r) for r in rows]:raise ValueError('QA row order changed')
    if dataset=='locomo':
        # Frozen upstream combines recall and answer scoring in one pure helper.
        # The empty placeholder is NOT an answer/prediction; discard its scores.
        # No generation is invoked; only frozen recall values are retained.
        from locomo_eval.vendor_runtime import load_official_modules
        evaluation,stats,_=load_official_modules();lookup={identity(r):r for r in rows};packed=[]
        for sample in raw:
            qas=[]
            for i,q in enumerate(sample['qa']):
                qas.append({**q,'unused_placeholder':'','unused_placeholder_context':lookup[(str(sample['sample_id']),i)]['context_ids']})
            with contextlib.redirect_stdout(io.StringIO()):
                _,_,values=evaluation.eval_question_answering(qas,'unused_placeholder')
            for q,value in zip(qas,values,strict=True):q.update(coverage_recall=round(value,3),present_marker=0)
            packed.append({'sample_id':sample['sample_id'],'qa':qas})
        temp=target/'recall_compatibility_input.json';write(temp,packed)
        with contextlib.redirect_stdout(io.StringIO()):
            stats.analyze_aggr_acc(str(ROOT/'data/locomo10.json'),str(temp),str(target/'recall_compatibility_stats.json'),'coverage','present_marker',rag=True)
        s=read(target/'recall_compatibility_stats.json')['coverage']
        mean=sum(s['recall_by_category'][c]*s['category_counts'][c] for c in s['category_counts'])/sum(s['category_counts'].values())
        # Store no dummy predictions/answer scores in the actual result.
        for sample in packed:
            for i,q in enumerate(sample['qa']):lookup[(str(sample['sample_id']),i)].update(recall_serialized=q['coverage_recall'],included_in_recall_sum=bool(q['evidence']))
        temp.unlink()  # condition-local disposable compatibility input, not old artifacts
        return {'metric':'recall_acc','mean':mean,'count':len(rows),'empty_evidence_count':sum(not q['evidence'] for q in gold.values()),'classification':'retrieval-only recomputation using frozen upstream recall/rounding/aggregation; not a fresh QA run'}
    dialogs={str(s['sample_id']):{str(t['dia_id']) for ts in s['conversation'].values() if isinstance(ts,list) for t in ts} for s in raw}
    values=[]
    for row in rows:
        q=gold[identity(row)];e=set(map(str,q['evidence']))&dialogs[row['sample_id']]
        eligible=q['capability'].lower()!='abstention' and bool(e)
        v=len(e.intersection(row['context_ids']))/len(e) if eligible else None
        row.update(recall_raw=v,included_in_recall_sum=eligible)
        if eligible:values.append(v)
    if len(values)!=1130:raise ValueError('ES direct-dialog denominator changed')
    return {'metric':'direct_evidence_macro_recall','mean':sum(values)/len(values),'count':len(values),'total_qa_count':len(rows),'classification':'local ES direct-dialog macro coverage; not official ES metric'}

def local(path):
    # Only rebase the deleted worktree prefix. Original hashes remain mandatory.
    return ROOT / Path(path).relative_to(ROOT / '.worktree/gpt6-luna-cross-dataset')
