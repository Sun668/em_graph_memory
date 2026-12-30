"""Offline reproduction from paired, text-free retrieval ranks and grades."""
from collections import Counter
from fractions import Fraction
from pathlib import Path
import csv
import json
import numpy as np
from paired import paired

HERE = Path(__file__).resolve().parent
AUDIT = HERE.parent / 'exp_2026_12_30_ablation_significance'


def read(path):
    return json.loads(path.read_text())


def rows(name):
    with (HERE / (name+'.csv')).open(newline='') as stream:
        return list(csv.DictReader(stream))


def check(x, y):
    np.testing.assert_allclose(x, y, rtol=0, atol=1e-11)


def primary():
    data = rows('primary')
    assert len(data)==1986
    group = np.array([int(r['cluster']) for r in data])
    a, b = (np.array([float(r[c]) for r in data]) for c in ('dense','complete'))
    ref = read(HERE/'primary_expected.json')
    check([a.mean(),b.mean(),(b-a).mean()], [ref[k] for k in ('a_mean','b_mean','mean_difference')])
    rng = np.random.default_rng(20260727)
    ids = np.unique(group)
    assert len(ids)==10
    # Historical comparison consumed one full bootstrap stream before recall.
    # Advance by drawing the same indices without loading any answer text.
    for step in range(2):
        means = []
        for start in range(0,10000,256):
            draw = rng.integers(0,len(data),(min(256,10000-start),len(data)))
            if step:
                means.extend((b-a)[draw].mean(axis=1))
        indices = rng.choice(ids,(10000,len(ids)),replace=True)
    sums = np.array([(b-a)[group==i].sum() for i in ids])
    sizes = np.bincount(group)
    clustered = sums[indices].sum(axis=1)/sizes[indices].sum(axis=1)
    for key, vals in [('paired_qa_bootstrap',means),('conversation_cluster_bootstrap',clustered)]:
        check(np.quantile(vals,[.025,.975]),ref[key]['confidence_interval_95'])
    print('Primary paired recall and both intervals verified')


def recall(data, key, k, locomo):
    output = []
    for r in data:
        n = int(r['evidence_n'])
        ranks = [int(s) for s in r[key].split()]
        assert all(1<=x<=(50 if key in ('dense','complete') else 25) for x in ranks)
        assert len(ranks)<=n
        if n:
            value = Fraction(sum(x<=k for x in ranks),n)
            output.append(Fraction(str(round(float(value),3))) if locomo else value)
        elif locomo:
            output.append(Fraction(0))
    return output


def main():
    if not __debug__:
        raise RuntimeError('Use Python without -O')
    primary()
    tables = read(AUDIT/'tables.json')
    tests = read(AUDIT/'result.json')['tests']
    grades = read(HERE/'judge_intervals.json')
    p_values = []
    for ds in ('locomo','es'):
        locomo = ds=='locomo'
        for model in ('luna','deepseek'):
            name = ds+'_'+model
            data = rows(name)
            n = 1986 if locomo else 1427
            assert len(data)==len({(r['cluster'],r['ordinal']) for r in data})==n
            groups = [r['cluster'] for r in data if locomo or int(r['evidence_n'])]
            assert len(groups)==(1986 if locomo else 1130)
            for k in (5,10,25,50):
                for key in ('dense','complete'):
                    vals = recall(data,key,k,locomo)
                    check(float(sum(vals)/len(groups)),tables['recall_fraction'][ds][model][str(k)][key])
            metrics = {}
            for key,expected in tables['ablation_recall_percent'][name].items():
                metrics[key] = recall(data,key,25,locomo)
                check(float(sum(metrics[key])/len(groups))*100,expected)
            for t in tests:
                if t['group']!=name:
                    continue
                delta = [x-y for x,y in zip(metrics[t['left']],metrics[t['right']],strict=True)]
                fit = paired(delta,groups)
                for key in ('cluster_sums','scale','cluster_sizes','extreme','permutations','p','delta_pp','qa_ci95','cluster_ci95'):
                    check(fit[key],t[key])
                p_values.append((fit['p'],t['holm']))
            for key in ('dense','complete'):
                counts = Counter(r['judge_'+key] for r in data)
                ref = tables['judge_top25'][ds][model+'_'+key]
                assert counts==ref['score_counts'] and ref['count']==n
                check((counts['1']+2*counts['2'])/n,ref['mean_0_2'])
            diff = np.array([int(r['judge_complete'])-int(r['judge_dense']) for r in data])
            group = np.array([int(r['cluster']) for r in data])
            sizes = np.bincount(group)
            sums = np.bincount(group,weights=diff)
            idx = np.random.default_rng(20261222).integers(0,len(sizes),(3000,len(sizes)))
            means = sums[idx].sum(axis=1)/sizes[idx].sum(axis=1)
            check(np.percentile(means,[2.5,97.5]), grades[ds][model]['cluster_bootstrap_95_interval'])
            check(diff.mean(),grades[ds][model]['mean_difference_0_2'])
            print(name, 'budgets, ablations and grades verified')
    assert len(p_values)==20
    level = 0
    for i,(p,expected) in enumerate(sorted(p_values)):
        level = min(1.,max(level,(20-i)*p))
        check(level,expected)
    assert sum(v<=.05 for _,v in p_values)==12
    print('PASS: 20 paired tests, 12 Holm rejections')


if __name__=='__main__':
    main()
