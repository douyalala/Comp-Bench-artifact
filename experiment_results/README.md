# File rankings

Open `{gcc,llvm}/METHOD/round-N.jsonl.gz` with any gzip reader. Each JSON line contains a stable `test_id` and a `ranking` array. Each pair gives a compiler source path and a decimal suspiciousness score. Higher scores indicate greater suspiciousness; equal scores form a tie group. The complete applicable set comes from the corresponding dataset selection.

| Subset | Configurations |
|---|---|
| Mutation | DiWi, RecBi, ETEM, LLM4CBI, with five round shards per compiler |
| Configure | ODFL, MultiConf, CompSCAN; LocSeq on LLVM |
| History | BASIC, BASIC-5h |
| History and Configure | DualTrack, DualTrack-5h |

For example, `gzip -cd gcc/BASIC/round-1.jsonl.gz | head -1` displays the candidate list for one test when run in this directory.
