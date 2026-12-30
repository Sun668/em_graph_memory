"""Read pinned ES task prompt and F1 functions without importing its GPU stack."""
import ast
import __future__
from pathlib import Path
import re
from functools import lru_cache

HERE=Path(__file__).resolve().parent


@lru_cache(maxsize=1)
def system_prompt():
    tree=ast.parse((HERE/'upstream_es/qa_experiment.py').read_text())
    klass=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name=='QaExperiment')
    method=next(x for x in klass.body if isinstance(x,ast.FunctionDef) and x.name=='_create_room')
    assignment=next(x for x in method.body if isinstance(x,ast.AnnAssign) and isinstance(x.target,ast.Name) and x.target.id=='system_prompt_str')
    value=ast.literal_eval(assignment.value)
    if len(value)>5000:raise ValueError('ES answer scaffold exceeds budget')
    return value


@lru_cache(maxsize=1)
def scorer():
    tree=ast.parse((HERE/'upstream_es/f1_score.py').read_text())
    klass=next(x for x in tree.body if isinstance(x,ast.ClassDef))
    funcs=[x for x in klass.body if isinstance(x,ast.FunctionDef) and x.name in ['compute','normalize_text']]
    module=ast.fix_missing_locations(ast.Module(body=funcs,type_ignores=[]))
    ns={'re':re}
    exec(compile(module,'pinned_es_f1','exec',flags=__future__.annotations.compiler_flag),ns)
    return type('PinnedESF1',(),{x.name:ns[x.name] for x in funcs})()


def f1(gold,prediction):
    gold=str(gold);prediction=str(prediction)
    metric=scorer()
    if not metric.normalize_text(gold).split():raise ValueError('Empty normalized gold; explicit audit required')
    # Upstream divides by zero on empty predictions. An empty answer scores zero.
    if not metric.normalize_text(prediction).split():return 0.0
    return float(metric.compute(gold,prediction)['f1_score'])


def clean_answer(answer):
    return re.sub(r'^\s*Answer\s*:\s*','',str(answer),flags=re.I).strip()
