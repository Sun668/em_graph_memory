"""Independent counts by subset sums and explicit Holm step-down."""
from collections import Counter
import json, math
from pathlib import Path

base=Path(__file__).parent
tests=json.loads((base/'result.json').read_text())['tests']
assert len(tests)==20
for i,t in enumerate(sorted(tests,key=lambda r:r['p'])):
    sums=Counter({0:1})
    for u in t['cluster_sums']:
        sums.update({x+u:n for x,n in sums.items()})
    total=sum(t['cluster_sums'])
    assert sum(sums.values())==t['permutations']
    count=sum(n for x,n in sums.items() if abs(total-2*x)>=abs(total))
    assert t['extreme']==count and t['p']==count/t['permutations']
    assert math.isclose(100*total/t['scale']/sum(t['cluster_sizes']),t['delta_pp'])
    raw=sorted(x['p'] for x in tests)
    assert t['holm']==min(1,max((20-j)*raw[j] for j in range(i+1)))
    assert t['reject']==all(raw[j]<=.05/(20-j) for j in range(i+1))
print('Independent checks passed',len(tests),'rejected',sum(t['reject'] for t in tests))
