from protocol import ROOT, PIN, MODELS, prep_path, read, sha, local, frozen_check, EMGraph, block_network
from speaker import EntityCache, remove_injected

def check(ds, model):
    name = MODELS[model][0]
    prep = prep_path(ds, model)
    original = ROOT/'experiments/exp_2026_12_22_recall_budget/snapshots'/f'{ds}_{model}_complete_top25'
    old = read(original/'parameters.json')
    ref = ROOT/'outputs/recall_budget_v01'/original.name
    audit = read(original/'result.json')
    assert read(ref/'validation.json') == audit and audit['status']=='pass'
    assert sha(ref/'result.json') == audit['result_sha256']
    assert sha(original/'parameters.json') == read(ref/'run_config.json')['parameter_snapshot_sha256']
    for path,h in old['source']['files'].items():
        if path.startswith('code/'):
            file = PIN.parent/path if path.startswith('code/em_graph/') else ROOT/path
            assert sha(file)==h, file
    for path,h in old['caches']['input_hashes'].items():
        assert sha(ROOT/path)==h, path
    manifest = read(prep/'result.json')
    cache = EntityCache(str(local(manifest['cache_root'])/'entities/conversation_entities.json'))
    total = 0
    for r in manifest['graphs']:
        graph = EMGraph.load_from_file(str(local(r['graphs']['B']['path'])))
        total += remove_injected(graph,cache,name)
    print(ds, model, 'verified inputs, automatic links',total)

if __name__=='__main__':
    block_network()
    print('vendor',frozen_check())
    for ds in ['locomo','es']:
        for model in MODELS:
            check(ds, model)
