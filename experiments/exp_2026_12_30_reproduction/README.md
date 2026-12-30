# Reproducing the reported evidence statistics

The offline entry point needs Python 3.10+ and NumPy. From the repository root run

```sh
python3 -B experiments/exp_2026_12_30_reproduction/replay.py
python3 -B experiments/exp_2026_12_30_ablation_significance/verify.py
```

No API calls, model downloads or credentials are needed. Use the default Python assertion settings. The first command exits on any mismatch. The second independently enumerates paired probabilities using subset sums.

## Release map

| Input | Recomputed output |
|---|---|
| primary.csv | The 1,986 paired contributions for the original dense and complete Top-25 systems, both means, their difference, and both 95% intervals |
| locomo_*.csv and es_*.csv | Dense and complete evidence coverage at 5, 10, 25 and 50 turns, six graph conditions per model and dataset at 25 turns, and the distributions and means of 13,652 existing core-answer grades |
| Paired cluster and question indices in those files | Four Judge differences and 95% intervals, 20 component contrasts, question and cluster intervals, exact probabilities and Holm decisions |

Each row has a zero-based cluster number and question ordinal. No text, real names, individual answers, provider responses or API keys are included in the new data. Retrieval columns list one-based ranks of annotated evidence within the saved results. A blank list means no covered evidence. Full-list prefix equality was checked on export for every budget. The dense and graph-storage vector controls matched in their original ordering.

The LoCoMo denominator includes four empty annotation rows as zero contributions. Nonempty rows use the stored three-decimal rule. ES-MemEval excludes rows with no eligible direct evidence from Recall only, yielding 1,130 of 1,427. The two Judge columns include all rows. They use the local 0/1/2 core-answer rubric, not an official benchmark metric. The original top-25 comparison is paired after the fact. The original reading-stage time conversion preserved all retrieved IDs. Its 10,000 paired and cluster bootstrap draws use seed 20260727 and preserve the original RNG draw order. Judge intervals use 3,000 cluster resamples with seed 20261222. The component analysis uses 10,000 draws with seed 20261230. Exact two-sided sign flips operate on 10 conversation or 18 user clusters. Holm adjustment covers all 20 tests together. The intervals are unadjusted.

## Methods and rerun boundary

The two supplementary models were gpt-6-luna and DeepSeek-V4.1-Flash-1214 (December 22 API alias deepseek-flash). They extracted entities from conversations and separately from questions. The graphs exclude all QA-derived and scoring information. Memory nodes connect to typed entities and to chronological neighbors. Top-25 ranking uses entity/semantic weights 0.3/0.7, temporal scale 0.5, relative threshold 0.5, 20 matches per key, Who-only factor 0.25 and degree discount. Shared text-embedding-3-small vectors use 1,536 dimensions and L2 normalization. The same respective models generated dense and full answers. Only these answers were graded by gpt-6-sol. No answers were generated in the component or budget sweeps. See the adjacent ablation_significance package for contrast definitions.

The settings directory contains model, prompt, retrieval, randomness, generation and launch records for 96 stages. The command strings are provenance with a portable root placeholder. The snapshots/v01/source directory contains the relevant extraction, retrieval, reader, query handling, ES sequence repair and judging implementations from the original study. Source was selected from 4cdef3d6 and 27d4c911. The two machine-specific preflight paths are parameterized as RESEARCH_PREFLIGHT. The original evaluator is unchanged under the repository root code/locomo_eval. The supplementary snapshot preserves the historical tokenizer independently of the current library.

A new hosted generation run needs the original data, fresh isolated outputs, provider access, the upstream ES modules identified by source.json, and new parameter bindings and preflight tooling. The command records are not a turnkey service launcher. The ES dataset is available from [ES-MemEval](https://github.com/slptongji/ES-MemEval). Raw input SHA-256 is f30698e87fddaeff51270a666c654da604f487a3456ec60d2b6ae08a6fecd420. The repository's experiments/shared/evo_emo_adapter.py produces the adapted input a81824fdbfc9e94ee9c2e510b8d9f45a6430d0cfe84d324cfaf2ea5a74686ed9. Do not substitute the 1,209-question evaluation. The release replays statistics from ranks and scores, not inference from raw dialog. Model aliases may change. Source hashes identify the original run files and do not imply that the files are redistributed.
