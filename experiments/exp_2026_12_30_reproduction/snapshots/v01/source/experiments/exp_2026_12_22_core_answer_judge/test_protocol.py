"""Integrity of the simple user rule and absence of hidden source/label inputs."""
from pathlib import Path
import json
import sys
import pytest
sys.path.insert(0,str(Path(__file__).parent))
from protocol import RUBRIC,messages,request,parse,fixtures


def test_one_simple_rubric_and_three_fields_only():
    t={'question':'Q','reference_answer':'R','candidate_answer':'A','method':'DO_NOT_SEND','source_text':'DO_NOT_SEND','answer_model':'DO_NOT_SEND','stratum':'DO_NOT_SEND'}
    assert json.loads(messages(t)[1]['content'])=={'question':'Q','reference_answer':'R','candidate_answer':'A'}
    assert 'Ignore extra or unrequested information' in RUBRIC and len(RUBRIC)<1000
    assert request(t,'sol')['reasoning_effort']=='none' and request(t,'sol')['max_completion_tokens']==128


@pytest.mark.parametrize('score',[0,1,2])
def test_numeric_scores_are_never_rewritten(score):
    assert parse(json.dumps({'score':score,'reason':'core answer match'}))['score']==score


@pytest.mark.parametrize('bad',['{"score":true,"reason":"x"}','{"score":3,"reason":"x"}','{"score":null,"reason":"x"}','Score: 2','{"score":2,"reason":""}'])
def test_invalid_responses_do_not_become_zero(bad):
    with pytest.raises((ValueError,TypeError)):parse(bad)


def test_fixture_contract_ignores_extra_and_preserves_partial_credit():
    f={r['task_id']:r for r in fixtures()}
    assert f['fixture_extra']['expected_score']==2
    assert f['fixture_partial']['expected_score']==1
    assert f['fixture_list_extra']['expected_score']==2
    assert f['fixture_refusal']['expected_score']==2
    assert parse('{"type":"json_object","score":2,"reason":"matched"}')=={'score':2,'reason':'matched'}
