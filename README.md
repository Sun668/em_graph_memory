# Entity–Memory graph reproduction

This repository distributes experiment code, necessary verification materials and versioned releases. Manuscripts and submission files are maintained separately.

## v1.0.11

Check out the tag and verify its file hashes from the repository root. The numerical replay only needs Python 3.10+ and NumPy.

```sh
git checkout v1.0.11
shasum -a 256 -c SYNC_SHA256SUMS.txt
python3 -B experiments/exp_2026_12_30_reproduction/replay.py
python3 -B experiments/exp_2026_12_30_ablation_significance/verify.py
```

The [offline replay](experiments/exp_2026_12_30_reproduction/README.md) covers the primary paired Recall, the supplementary budget sweep, core-answer Judge statistics and the post-hoc component comparisons. [Definitions and aggregate targets](experiments/exp_2026_12_30_ablation_significance/README.md) identify the roles of gpt-6-luna, DeepSeek-V4.1-Flash-1214 and gpt-6-sol. Existing grades and evidence ranks are sufficient for these checks. Generating new answers or rebuilding graphs is a separate operation requiring additional inputs and services.

## Implementation and historical experiments

- code/ contains the current graph library, shared clients and pinned LoCoMo evaluator.
- data/locomo10.json is the original LoCoMo input.
- experiments/exp_2026_07_27_locomo_stack_refactor/ contains the formal runner and source snapshots.
- experiments/exp_2026_10_09_public_reproduction_release/ documents ES-MemEval, category and HippoRAG 2 checks.
- experiments/exp_2026_10_17_point_time_all10/ records the first-evidence time treatment. Use the original v1.0.10 release for its implementation. The treatment corresponds to the complete reader. Raw mode preserves earlier behavior.
- outputs/ retains selected historical audit and result artifacts.

Historical releases remain pinned to their original tags. The current branch may change after a release.
