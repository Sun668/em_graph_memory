"""Recompute and audit all matched graph recalls; fail before any live query API."""
import argparse
from datetime import date
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

from driver import ROOT, EXP, OUT, BASE, read, write, sha, runner
sys.path.insert(0,str(ROOT/'experiments/exp_2026_10_17_point_time_first_memory'))
from point_time_context import ROUTE_RE, replace_relative_time, treatment_context
from em_graph import EMGraph, QueryEmbeddingArtifact
from em_graph.cache import EMGraphArtifactStore, QuestionEntityCache
from em_graph.build.config import ENTITY_EXTRACT_VERSION
from em_graph.build.replace_pronouns import normalize_dialog_text
from em_graph.recall.service import format_recalled_context
from common.llm import observe_model_usage


class NoLiveExtractor:
    def extract(self, text):
        raise RuntimeError('Query entity cache miss; no live extraction allowed during matched retrieval')


def reader_time(graph, row, *, dataset, all_questions=False):
    if not all_questions and not ROUTE_RE.search(row['question']):
        return row['context'],0
    if dataset=='locomo':
        return treatment_context(graph,list(row['context_ids']))
    by_id={m.dia_id:m for m in graph.memories.values()}
    original=by_id[row['context_ids'][0]]
    anchor=date.fromisoformat(str(original.date_time))
    readable=f'{anchor.day} {anchor.strftime("%B")}, {anchor.year}'
    copied=SimpleNamespace(**vars(original))
    copied.date_time=readable
    copied.text_normalized=normalize_dialog_text(original.text,dialog_time=readable)
    changed,count=replace_relative_time(copied)
    if not count:return row['context'],0
    first=f'{original.date_time}: {original.speaker} said, "{changed}"'
    if str(original.blip_caption or '').strip():first+=' and shared '+str(original.blip_caption).strip()
    suffix='\n'+format_recalled_context(graph,row['context_ids'][1:])
    context=first+suffix
    if not row['context'].endswith(suffix) or not context.endswith(suffix):
        raise RuntimeError('Non-first evidence text changed')
    return context,count


def main():
    p=argparse.ArgumentParser();p.add_argument('--dataset',choices=['locomo','es'],required=True)
    p.add_argument('--run-id',required=True);args=p.parse_args()
    prep=OUT/args.dataset/'preparation';manifest=read(prep/'result.json')
    if manifest['status']!='pass':raise RuntimeError('Fresh preparation did not pass')
    params=EXP/'snapshots'/args.run_id/'parameters.json'
    if read(params)['status']!='frozen':raise RuntimeError('Retrieval parameter snapshot not frozen')
    target=OUT/args.dataset/'retrieval'
    if target.exists():raise FileExistsError(target)
    target.mkdir(parents=True)
    graph_samples=read(prep/'graph_inputs.json');questions={s['sample_id']:s['qa'] for s in read(prep/'questions.json')}
    rg=runner();store=EMGraphArtifactStore.from_env(manifest['cache_root'])
    qcache=QuestionEntityCache(str(store.question_entity_cache_path()),namespace=f'{ENTITY_EXTRACT_VERSION}::deepseek-flash')
    for sample in graph_samples:
        for i,q in enumerate(questions[sample['sample_id']]):
            if qcache.get(sample['sample_id'],i,q['question']) is None:raise RuntimeError('Incomplete question keys')
    results={};graphs={}
    def no_live(event):raise RuntimeError('Unexpected live model request during frozen retrieval')
    with observe_model_usage(no_live,stage='frozen_retrieval'):
        for variant in ['A','B_embed','B']:
            query=QueryEmbeddingArtifact.load(prep/'query_vectors.npz')
            rows=[]
            for sample in graph_samples:
                sid=sample['sample_id'];profile=rg.VARIANTS[variant]['graph']
                profiled=rg._profiled_sample(sample,profile)
                identity=rg._graph_identity(profiled,'deepseek-flash',memory_only=profile['memory_only'],graph_profile=profile)
                graph=EMGraph.load_from_file(str(store.graph_path(sid,identity=identity)))
                recall=rg._load_recall(sample,variant=variant,extract_model='deepseek-flash',
                    embedding_model='text-embedding-3-small',embedding_normalization='l2_float32_v1',embedding_runtime=None,
                    store=store,recall_parameters=rg.VARIANTS[variant]['recall'],query_cache=query,
                    strict_query_cache=True,use_text_cache=False,question_extractor=NoLiveExtractor(),question_cache=qcache)
                if variant=='B':graphs[sid]=graph
                for i,q in enumerate(questions[sid]):
                    recalled=recall.recall(sample,i,q['question'],25)
                    ids=list(recalled.context_ids)
                    if len(ids)!=25 or len(set(ids))!=25:raise RuntimeError('Top25 integrity failed')
                    rows.append({'sample_id':sid,'qa_index':i,'question':q['question'],
                                 'context_ids':ids,'context':recalled.context})
            usage=query.usage(qa_count=len(rows),required_lookup_count=len(rows))
            if usage['cache_misses'] or usage['live_embedding_requests']:raise RuntimeError('Query integrity failed')
            result={'schema':'deepseek_flash_frozen_retrieval_v1','status':'pass','variant':variant,
                    'rows':rows,'query_usage':usage,'query_artifact':query.identity(prep/'query_vectors.npz'),
                    'parameter_snapshot_sha256':sha(params),'graph_constraint':'pass','top_k':25}
            write(target/(variant+'.json'),result);results[variant]=result
        for a,b in zip(results['A']['rows'],results['B_embed']['rows'],strict=True):
            if a['context_ids']!=b['context_ids'] or a['context']!=b['context']:
                raise RuntimeError('Dense control does not match graph dense-only recall')
        modes=['time_routed']+(['time_all_first_sensitivity'] if args.dataset=='es' else [])
        for mode in modes:
            rows=[];changes=0;substitutions=0
            for original in results['B']['rows']:
                context,n=reader_time(graphs[original['sample_id']],original,dataset=args.dataset,
                    all_questions=mode=='time_all_first_sensitivity')
                if context!=original['context']:changes+=1
                substitutions+=n
                rows.append({**original,'context':context,'time_substitutions':n})
            write(target/(mode+'.json'),{'schema':'deepseek_flash_time_retrieval_v1','status':'pass',
                'rows':rows,'changed_rows':changes,'substitutions':substitutions,
                'ordered_ids_identical_to_graph':True,'time_rule':mode,
                'date_adapter':'reader-only ISO to English anchor' if args.dataset=='es' else 'existing LoCoMo anchors',
                'query_artifact_sha256':manifest['query_artifact']['sha256']})
    report={'schema':'deepseek_flash_retrieval_audit_v1','status':'pass','dataset':args.dataset,
            'qa_count':len(results['A']['rows']),'dense_parity_rows':len(results['A']['rows']),
            'old_retrieval_outputs_reused':False,'new_retrieval_api_calls':0,
            'conversation_only_graphs':True,'query_artifact_sha256':manifest['query_artifact']['sha256'],
            'time':{m:{k:v for k,v in read(target/(m+'.json')).items() if k!='rows'} for m in modes}}
    write(target/'validation.json',report)
    write(EXP/'snapshots'/args.run_id/'result.json',report)
    (EXP/'snapshots'/args.run_id/'NOTES.md').write_text('All ordered dense-control IDs and text match the graph dense-only control. Graph recall recomputed from new GPT-6 entities and new vectors. No answer F1/Judge observed. Gold never read.\n')
    print({k:v for k,v in report.items() if k!='time'},flush=True)
    for mode in modes:print(mode,report['time'][mode]['changed_rows'],'changed rows',flush=True)


if __name__=='__main__':main()
