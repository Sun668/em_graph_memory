"""One isolated, snapshot-bound retrieval-only condition. No model API allowed."""
import argparse
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import time
from protocol import ROOT,EXP,read,write,sha,identity,frozen_check,block_network,EMGraph,MemoryEmbeddingIndex,QueryEmbeddingArtifact,EMGraphArtifactStore,ReadOnlyQuestionCache,NoLiveExtractor,EMGraphRecall,memory_search_text,text_digest,assert_bipartite,score_rows,PREFLIGHT


from protocol import local
from speaker import remove_injected, EntityCache

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--parameters',type=Path,required=True);args=parser.parse_args()
    params=read(args.parameters);out=Path(params['caches']['condition_dir']);run_id=params['run_id']
    if params['status']!='frozen' or out.exists():raise RuntimeError('Unfrozen parameters or nonempty output')
    if os.environ.get('RESEARCH_PARAMETER_SNAPSHOT')!=str(args.parameters.resolve()) or os.environ.get('RESEARCH_CONDITION_DIR')!=str(out):raise ValueError('Literal execution bindings missing')
    if subprocess.check_output(['git','status','--porcelain'],cwd=ROOT,text=True).strip():raise RuntimeError('Committed clean source required')
    before=frozen_check()
    for path,digest in params['source']['files'].items():
        if sha(ROOT/path)!=digest:raise ValueError('Source drift: '+path)
    for path,digest in params['caches']['input_hashes'].items():
        if sha(ROOT/path)!=digest:raise ValueError('Input drift: '+path)
    command=[sys.executable,str(PREFLIGHT),'--project-root',str(ROOT),'--profile',str(EXP/'profile.json'),'--parameter-snapshot',str(args.parameters),'--condition-dir',str(out)]
    check=subprocess.run(command,text=True,capture_output=True,check=True)
    preflight=__import__('json').loads(check.stdout)
    if preflight['status']!='pass':raise ValueError('Read-only preflight failed')
    state=block_network();started=time.time();out.mkdir(parents=True)
    write(out/'preflight.json',preflight);write(out/'run_config.json',{**params,'parameter_snapshot_sha256':sha(args.parameters),'runtime_source_commit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),'start_state':{'output_directory_absent':True,'existing_entries':[]},'resume':False})
    prep=Path(params['caches']['preparation']);manifest=read(prep/'result.json');samples=read(prep/'graph_inputs.json');questions=read(prep/'questions.json')
    if any(set(s)!={'sample_id','conversation'} for s in samples) or any(set(q)!={'question'} for s in questions for q in s['qa']):raise ValueError('Graph/query input separation failed')
    query=QueryEmbeddingArtifact.load(prep/'query_vectors.npz');qi=params['caches']['query_artifact']
    dataset=params['dataset']
    if sha(ROOT/dataset['path'])!=dataset['sha256']:raise ValueError('Raw dataset mismatch')
    expected=dataset['sha256']
    if dataset['name']=='es':
        expected=sha(prep/'questions.json')
        if expected!=dataset['questions_sha256']:raise ValueError('Question file mismatch')
        if not run_id.startswith('es_v02_'):raise ValueError('ES v01 superseded')
    if sha(prep/'query_vectors.npz')!=qi['sha256'] or qi['dataset_sha256']!=expected:raise ValueError('Query binding mismatch')
    query.validate_exact_dataset(questions,dataset_sha256=qi['dataset_sha256'],model_name='text-embedding-3-small',role='context',normalization='l2_float32_v1')
    query.vectors.setflags(write=False)
    store=EMGraphArtifactStore.from_env(str(local(manifest['cache_root'])));cache=ReadOnlyQuestionCache(store.question_entity_cache_path(),'v4::'+params['models']['extraction'])
    for sample in questions:
        for i,q in enumerate(sample['qa']):cache.get(sample['sample_id'],i,q['question'])
    cache.hits=0;by_id={s['sample_id']:s for s in questions};records={s['sample_id']:s for s in manifest['graphs']};rows=[];index_calls=0;removed=0
    method=params['retrieval']['method']
    if method=='no_speaker':entities=EntityCache(str(local(manifest['cache_root'])/'entities/conversation_entities.json'))
    for sample in samples:
        sid=sample['sample_id'];record=records[sid];variant='B'
        graph=EMGraph.load_from_file(str(local(record['graphs'][variant]['path'])));assert_bipartite(graph)
        if method=='no_speaker':
            removed+=remove_injected(graph,entities,params['models']['extraction'])
            assert_bipartite(graph)
        index=MemoryEmbeddingIndex.load(str(local(record['memory_index']['path'])))
        if index is None:raise ValueError('Unsupported existing index: '+sid)
        memories=sorted(graph.memories.values(),key=lambda m:m.id)
        if not index.matches(model_name='text-embedding-3-small',normalization='l2_float32_v1',memory_ids=[m.id for m in memories],text_digests=[text_digest(memory_search_text(m) or m.dia_id) for m in memories]):raise ValueError('Memory index mismatches graph: '+sid)
        index._query_cache=query;index.strict_query_cache=True;index.use_text_cache=False
        settings={k:v for k,v in params['retrieval'].items() if k not in ['method','top_k']}
        recall=EMGraphRecall(graph,index,extractor=NoLiveExtractor(),question_cache=cache,**settings)
        for i,q in enumerate(by_id[sid]['qa']):
            if time.time()-started>params['resources']['per_condition_minutes']*60:raise TimeoutError('Per-condition resource ceiling')
            recalled=recall.recall({'sample_id':sid},i,q['question'],params['retrieval']['top_k']);ids=list(recalled.context_ids)
            if len(ids)!=params['retrieval']['top_k'] or len(set(ids))!=len(ids):raise ValueError('Incorrect top-k output')
            rows.append({'sample_id':sid,'qa_index':i,'question':q['question'],'context_ids':ids})
        index_calls+=index.embedding_usage()['request_count']
        write(out/'progress.json',{'sample_id':sid,'rows':len(rows),'stage':'retrieval','new_api_requests':0})
    usage=query.usage(qa_count=len(rows),required_lookup_count=0 if method=='entity' else len(rows))
    if usage['status']!='pass' or usage['live_embedding_requests'] or index_calls or state['network_attempts']:raise ValueError('Unexpected model/embedding request')
    metric=score_rows(params['dataset']['name'],rows,out)
    result={'schema':'component_ablation_condition_v1','status':'complete','run_id':run_id,'dataset':params['dataset']['name'],'model':params['models']['extraction'],'method':params['retrieval']['method'],'top_k':params['retrieval']['top_k'],'rows':rows,'metric':metric,'removed_speaker_edges':removed,'query_usage':usage,'question_entity_cache_hits':cache.hits,'query_artifact':qi,'parameter_snapshot_sha256':sha(args.parameters),'runtime_seconds':time.time()-started,'new_api_requests':0,'new_tokens':0,'network_attempts':state['network_attempts'],'graph_constraint':'pass; only conversation graphs loaded; QA annotations used offline after retrieval','prompt_budget':{'new_scaffold_chars':0,'inherited_extraction_scaffold_chars':2410,'limit_chars':5000}}
    for path,digest in params['caches']['input_hashes'].items():
        if sha(ROOT/path)!=digest:raise ValueError('Input changed during run: '+path)
    if frozen_check()!=before:raise ValueError('Frozen package changed')
    write(out/'result.json',result);write(out/'progress.json',{'stage':'complete','rows':len(rows),'new_api_requests':0})
    print(run_id,len(rows),'rows; retrieval complete; zero model requests',flush=True)

if __name__=='__main__':main()
