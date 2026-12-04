# Analysis

Run `python3 analysis/run_all.py` from the repository root. Outputs are written to `results/`. Each ranking is joined to its applicable test and the faulty files of its instance.

| Paper result | Script | Output |
|---|---|---|
| Dataset statistics: compiler, fix component, test oracle and language | `dataset_stats.py` | `results/dataset_stats_5201.json` |
| Experimental subset sizes and applicability, including 5,808 Mutation, 1,156 Configure and 999 History tests | `run_all.py` | `results/subsets.json` |
| Instance overlap figure; 1,920 instances outside the three subsets | `run_all.py`, `overlap.py` | `results/subset-overlap.svg` |
| Isolation accuracy on GCC, LLVM and their combination; Top-1/5/10/20, MFR, MAR and misses | `run_all.py` | `results/accuracy.json` |
| Mutation oracle comparisons, all-tie rankings and head-to-head results | `analysis_extra.py` | `results/analysis-extra.json` |
| Effectiveness on the common Mutation and Configure tests | `common_subset.py` | `results/common-subset.json` |
| Pairwise Mann–Whitney U comparisons of first ranks | `pairwise_tests.py` | `results/pairwise-{all,gcc,llvm}.json` |
| Top-20 and MFR by compiler component | `rq3_components.py` | `results/rq3-components.json` |
| Appendix: hits on a common denominator of 12,990 tests | `run_all.py` | `results/common-denominator.json` |

Top-N uses the entire applicable test set as its denominator. A file in a tied group receives the midpoint of the group's occupied positions. First rank and average rank are calculated on the faulty files that occur in the ranking; MFR and MAR average over tests with at least one such file. For repeated methods the analysis takes the mean available suspiciousness for each candidate file before assigning positions. LocSeq uses the LLVM Configure subset. BASIC and DualTrack each have one-hour and five-hour configurations.
