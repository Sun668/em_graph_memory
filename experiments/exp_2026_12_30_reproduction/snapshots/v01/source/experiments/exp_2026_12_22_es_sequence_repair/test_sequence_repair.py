"""Numeric native turns and unchanged LoCoMo chronological behavior."""
from pathlib import Path
import sys
import json
from datetime import datetime

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'code'))
from em_graph.build.builder import build_memory_graph,memory_sort_key,_parse_memory_datetime
from em_graph.build.models import MemoryNode


def memory(did,session=1,date='2025-01-01'):
    return MemoryNode('memory:'+did,did,session,date,'person','text','text')


def test_native_turns_are_numeric_within_session():
    for prefix in ['p6_conv_18','esc858']:
        nodes=[memory(f'{prefix}:{n}') for n in [20,2,19,1,10,21]]
        assert [m.dia_id for m in sorted(nodes,key=memory_sort_key)]==[f'{prefix}:{n}' for n in [1,2,10,19,20,21]]


def test_locomo_order_and_timestamp_priority_unchanged():
    nodes=[memory('D2:20',2),memory('D2:2',2),memory('D1:19',1),memory('D1:2',1),memory('D3:1',3,'2024-01-01')]
    assert [m.dia_id for m in sorted(nodes,key=memory_sort_key)]==['D3:1','D1:2','D1:19','D2:2','D2:20']


def test_all_es_edges_match_source_turn_order():
    samples=json.loads((ROOT/'data/evo_emo_graph_qa.json').read_text())
    for sample in samples:
        conversation={'sample_id':sample['sample_id'],'conversation':sample['conversation']}
        graph=build_memory_graph(conversation)
        positions={str(t['dia_id']):i for turns in conversation['conversation'].values() if isinstance(turns,list) for i,t in enumerate(turns,1)}
        def expected_key(m):
            stamp=_parse_memory_datetime(m.date_time)
            return (0 if stamp else 1,stamp or datetime.max,m.session_num,positions[m.dia_id],m.dia_id)
        ordered=sorted(graph.memories.values(),key=expected_key)
        expected={(a.dia_id,b.dia_id) for a,b in zip(ordered,ordered[1:])}
        actual={(graph.memories[e.src_memory_id].dia_id,graph.memories[e.dst_memory_id].dia_id)
                for e in graph.memory_edges if e.edge_type.value=='next'}
        assert actual==expected
        if sample['sample_id']=='p6':assert ('p6_conv_18:19','p6_conv_18:20') in actual


def test_answer_requests_match_prior_protocol_digests():
    import importlib.util
    spec=importlib.util.spec_from_file_location('repair_runner',Path(__file__).with_name('run.py'))
    repair=importlib.util.module_from_spec(spec);spec.loader.exec_module(repair)
    for folder,model in [('gpt6_luna','gpt-6-luna'),('deepseek_v41','deepseek-flash')]:
        path=ROOT/f'experiments/exp_2026_12_22_{folder}_cross_dataset/es_answers.py'
        spec=importlib.util.spec_from_file_location('prior_answer_protocol_'+folder,path)
        old=importlib.util.module_from_spec(spec);spec.loader.exec_module(old)
        row={'question':'Which city?','context':'A conversation fragment.'}
        assert repair.digest(row,model)==old.digest(row)
