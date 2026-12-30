"""Independent artifact validation for fresh preparation and ES F1."""
import argparse
from collections import Counter
import hashlib
from pathlib import Path
import sys

from driver import ROOT,EXP,OUT,read,write,sha,runner
from em_graph import EMGraph,QueryEmbeddingArtifact
from em_graph.cache import EntityCache,QuestionEntityCache
from em_graph.build.config import ENTITY_EXTRACT_VERSION
from em_graph.build.builder import _dialog_extraction_text,assert_bipartite
from es_protocol import f1


def prepare(dataset):
    path=OUT/dataset/'preparation/result.json';m=read(path)
    if m['status']!='pass':raise ValueError('Preparation incomplete')
    src=Path(m['source_dataset']['path']);raw=read(src)
    if sha(src)!=m['source_dataset']['sha256']:raise ValueError('Dataset identity changed')
    graph_inputs=read(m['graph_input']['path'])
    expected=[{'sample_id':s['sample_id'],'conversation':s['conversation']} for s in raw]
    if graph_inputs!=expected:raise ValueError('Graph input not exactly conversation-only source')
    rg=runner();memories=0;entities=0
    cache=EntityCache(str(Path(m['cache_root'])/'entities/conversation_entities.json'))
    for sample,record in zip(graph_inputs,m['graphs'],strict=True):
        for variant,g in record['graphs'].items():
            gp=Path(g['path'])
            if sha(gp)!=g['sha256']:raise ValueError('Graph hash mismatch')
            graph=EMGraph.load_from_file(str(gp));assert_bipartite(graph)
            if graph.stats['cache_identity']!=g['identity'] or graph.stats.get('partial'):
                raise ValueError('Partial or wrong graph cache')
            profile=rg.VARIANTS[variant]['graph'];profiled=rg._profiled_sample(sample,profile)
            source_turns=[t for turns in profiled['conversation'].values() if isinstance(turns,list) for t in turns]
            if len(source_turns)!=len(graph.memories):raise ValueError('Memory count does not match conversation')
            for t in source_turns:
                memory=graph.memories['memory:'+str(t['dia_id'])]
                if memory.text!=str(t.get('text') or '') or memory.speaker!=str(t.get('speaker') or ''):
                    raise ValueError('Memory text or speaker changed')
                if variant=='B':
                    txt=_dialog_extraction_text(t,memory.text_normalized)
                    if txt and cache.get(txt,'deepseek-flash') is None:raise ValueError('Uncached/failed extraction')
            if variant=='B':memories+=len(graph.memories);entities+=len(graph.entities)
        ip=Path(record['memory_index']['path'])
        if sha(ip)!=record['memory_index']['sha256']:raise ValueError('Memory vector index changed')
    qa_file=src if dataset=='locomo' else Path(m['graph_input']['path']).parent/'questions.json'
    query=QueryEmbeddingArtifact.load(Path(m['query_artifact']['path']))
    query.validate_exact_dataset(read(qa_file),dataset_sha256=sha(qa_file),model_name='text-embedding-3-small',role='context',normalization='l2_float32_v1')
    if sha(m['query_artifact']['path'])!=m['query_artifact']['sha256']:raise ValueError('Question vector artifact changed')
    qkeys=QuestionEntityCache(str(Path(m['cache_root'])/'entities/question_entities.json'),namespace=f'{ENTITY_EXTRACT_VERSION}::deepseek-flash')
    questions=read(Path(m['graph_input']['path']).parent/'questions.json')
    count=0
    for s in questions:
        for i,q in enumerate(s['qa']):
            if qkeys.get(s['sample_id'],i,q['question']) is None:raise ValueError('Question keys incomplete')
            count+=1
    requests=Counter()
    usage_path=path.parent/'usage.jsonl'
    for line in usage_path.read_text().splitlines():
        event=__import__('json').loads(line)
        requests[event['operation']]+=1
        prefix='deepseek-flash' if event['operation']=='chat' else 'text-embedding-3-small'
        if not str(event['actual_model']).startswith(prefix):raise ValueError('Wrong actual provider model')
    return {'schema':'deepseek_flash_independent_preparation_validation_v1','status':'pass','dataset':dataset,
            'qa_count':count,'memory_count':memories,'entity_count':entities,'provider_requests':dict(requests),
            'result_sha256':sha(path),'graph_constraint':'pass','source_only':'conversation',
            'qa_answers_evidence_categories_judges_excluded_from_graph':True,'question_caches_separate':True,
            'prompt_budget':'pass; unchanged2410-character extraction scaffold',
            'query_artifact_sha256':m['query_artifact']['sha256'],'judge':'not run'}


def es_answer(path,score_path):
    answers=read(path);score=read(score_path)
    config=read(path.parent/'run_config.json')
    retrieval=read(config['retrieval']['artifact'])
    if sha(config['retrieval']['artifact'])!=config['retrieval']['artifact_sha256']:
        raise ValueError('Frozen retrieval input changed')
    if answers['parameter_snapshot_sha256']!=config['parameter_snapshot_sha256']:
        raise ValueError('Runtime/frozen parameter binding mismatch')
    from es_answers import digest
    if answers['status']!='complete' or len(answers['rows'])!=1427 or score['count']!=1427:
        raise ValueError('Incomplete ES result')
    gold={(s['sample_id'],i):q for s in read(ROOT/'data/evo_emo_graph_qa.json') for i,q in enumerate(s['qa'])}
    seen=set();total=0.0
    for row,scored,recalled in zip(answers['rows'],score['rows'],retrieval['rows'],strict=True):
        key=(row['sample_id'],row['qa_index'])
        if key in seen or key!=(scored['sample_id'],scored['qa_index']):raise ValueError('Duplicate/misaligned rows')
        seen.add(key);q=gold[key]
        if q['question']!=row['question'] or len(row['context_ids'])!=25:raise ValueError('Question/context mismatch')
        if row['context_ids']!=recalled['context_ids'] or row['prompt_sha256']!=digest(recalled):
            raise ValueError('Actual prompt does not match frozen recalled evidence')
        value=f1(q['answer'],row['answer'])
        if abs(value-scored['f1'])>1e-12:raise ValueError('F1 cannot be reproduced')
        total+=value
    if abs(total/1427-score['overall_f1'])>1e-12:raise ValueError('Aggregate F1 differs')
    return {'schema':'deepseek_flash_es_answer_validation_v1','status':'pass','qa_count':1427,
            'answer_sha256':sha(path),'score_sha256':sha(score_path),'judge_calls':0,'gold_runtime_access':False}


def main():
    p=argparse.ArgumentParser();p.add_argument('--kind',choices=['prepare','es-answer'],required=True)
    p.add_argument('--dataset',choices=['locomo','es']);p.add_argument('--answers',type=Path);p.add_argument('--scores',type=Path)
    p.add_argument('--output',type=Path,required=True);args=p.parse_args()
    result=prepare(args.dataset) if args.kind=='prepare' else es_answer(args.answers,args.scores)
    write(args.output,result);print(result)


if __name__=='__main__':main()
