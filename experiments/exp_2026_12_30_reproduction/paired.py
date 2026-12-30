"""Paired analysis used for the post-hoc component family."""
import math
import numpy as np

SEED = 20261230


def paired(diffs, clusters):
    ids = list(dict.fromkeys(clusters))
    totals = [sum(x for x,k in zip(diffs,clusters) if k==sid) for sid in ids]
    sizes = np.array([clusters.count(k) for k in ids])
    scale = math.lcm(*(x.denominator for x in totals))
    units = [int(x*scale) for x in totals]
    assert sum(map(abs,units)) < 2**61
    null = np.zeros(1,dtype=np.int64)
    for u in units:
        null = np.concatenate([null+u,null-u])
    extreme = int(np.sum(abs(null)>=abs(sum(units))))
    means = np.array(diffs,float)*100
    rng = np.random.default_rng(SEED)
    qa = np.concatenate([rng.choice(means,(100,len(means))).mean(axis=1) for _ in range(100)])
    draw = rng.integers(len(ids),size=(10000,len(ids)))
    boot = np.array(totals,float)[draw].sum(axis=1)*100/sizes[draw].sum(axis=1)
    ci = lambda x: np.quantile(x,[.025,.975]).tolist()
    return dict(n=len(means),clusters=len(ids),delta_pp=float(means.mean()),
                qa_ci95=ci(qa),cluster_ci95=ci(boot),scale=scale,cluster_sums=units,
                cluster_sizes=sizes.tolist(),extreme=extreme,permutations=len(null),
                p=extreme/len(null))
