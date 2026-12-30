# December 2026 retrieval and ablation results

The supplementary extraction and answering models were **DeepSeek-V4.1-Flash-1214** and **gpt-6-luna**. The December 22 experiments requested and received the API name `deepseek-flash`. The [December 14 DeepSeek release note](https://api-docs.deepseek.com/updates/) identifies the version served under this alias at experiment time. The alias can change. Retain the separate historical `deepseek-v4-flash` designation for the earlier model comparison.

## Scope

- `tables.json` contains the Top-25 results and budget curves for Tables 6–7 and Figures 5–6, plus the six retrieval conditions underlying Table 8. Budget values are fractions and ablation values are percentages. The signed changes in `tests.csv` are percentage points.
- LoCoMo uses 1,986 questions, with the four empty-evidence rows contributing zero to the numerator. ES-MemEval uses the 1,130 eligible direct-evidence questions out of 1,427. This is local macro coverage.
- Graphs use conversation turns, speakers, time anchors, dialogue IDs and available captions. They exclude questions, answers, reference evidence, categories, predictions and judge output. Retrieval uses typed entity links, one-hop temporal adjacency and shared normalized 1,536-dimensional text-embedding-3-small vectors. Entity and semantic weights are 0.3 and 0.7, temporal scale 0.5, relative entity threshold 0.5, 20 matches per key and Who-only dampening 0.25, with degree discount enabled. Dense fill completes the budget.
- The local gpt-6-sol judge scored core correctness from 0 to 2 on the existing dense and complete Top-25 answers only. The 13,652 grades cover all questions. No ablation answers or ablation Judge scores were produced.
- `noseq` disables temporal expansion. `gate_seq` retains entity gating and adjacency with semantic ranking alone. `gate` additionally disables adjacency. `entity` disables semantic scoring including fill ranking. `no_speaker` removes automatic speaker links while retaining explicit mentions. All contrasts use complete minus variant except gate_seq minus gate.

## Offline verification

Run `python3 verify.py` in this directory. The standard-library check recomputes two-sided exact cluster sign-flip counts from the integer cluster contributions in `result.json` and checks Holm adjustment across 20 comparisons. Clusters are 10 conversations or 18 users. At familywise 0.05, 12 contrasts pass. Confidence intervals in the CSV are unadjusted paired bootstrap percentiles, with 10,000 draws and seed 20261230. These are post-hoc retrieval comparisons only.

Source revisions in graph_memory were 27d4c911 for retrieval, ecc7bb95 for analysis, and ceff0279 for model naming. This is an aggregate verification package. Recreating individual answers, query vectors, bootstrap draws or graphs requires additional source artifacts. No private conversation logs, credentials or model caches are included. Historical tags are unchanged.
