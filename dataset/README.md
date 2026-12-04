# Dataset

Use `1-semantic/` for the released benchmark. GCC uses ordinary regression tests. LLVM supports ordinary and differential tests. A test is the unit of method execution. One instance can contribute several tests and can belong to several experimental subsets.

| Directory | Instances | Tests | Selection criterion |
|---|---:|---:|---|
| `0-raw/original/` | 5,418 collected records | | Public bug reports linked to fixes and test patches |
| `0-raw/canonical/` | 5,386 records | | Canonical compiler bug identities; documented LLVM PR-to-issue mappings are in `0-raw/llvm-aliases.json` |
| `1-semantic/` | 5,201 | 12,990 | The retained test exercises the defect described by the report and addressed by the fix |
| `2.1-gcov/` | 4,259 | 9,300 | At least one coverage-eligible target, subject to instrumented-build and baseline admission checks |
| `2.1.1-c-cpp-mutation/` | 2,798 | 5,808 | Coverage-eligible instance and a C/C++ test with an identifiable single mutation seed; header-only fix targets are excluded |
| `2.1.2-optimization/` | 987 | 1,156 | Coverage-eligible test with passing and failing compiler configurations |
| `2.2-history-regression/` | 822 | 999 | A passing historical revision and a failing revision for the same test |
| `2.2.1-dualtrack/` | 414 | 465 | Test meets the history and configuration criteria, including LLVM pipeline or bisection evidence |

Mutation and Configure descend independently from the coverage layer. History descends directly from the semantic release. DualTrack takes inputs from History and Configure. The overlap figure counts common **instances**. Selection for DualTrack compares **test identities**.

## Reading a layer

| File or field | Meaning |
|---|---|
| `gcc.jsonl`, `llvm.jsonl` | One bug record per line. Each contains the compiler repository, instance identity, base commit, report, source and test patches, faulty file paths and retained test paths |
| `selection.json` | The layer's retained tests in `entries`. Join to rankings on `test_id`; use `instance_id` to join to the bug record |
| `kind`, `path`, `original_index` | Ordinary or differential test, repository-relative path and zero-based position in its original test catalog |
| `*-decisions.jsonl` | Classification per test, including identity, inclusion flag and decision code. A child audit can refer to exclusions inherited from its parent |
| `reviews` | Semantic verdicts by recorded review role. The final decision is stored separately in `decision` |
| `*-targets.jsonl` | Coverage-layer classification of faulty source paths, with a category and a static trackability decision |
| `witnesses.jsonl` | Configure-layer test IDs, configuration edits and their pass/fail outcomes |
| `good_commit`, `bad_commit` | Verified historical endpoints in the History and DualTrack selections |

A semantic decision is pass, fail or uncertain. Only pass enters the benchmark. Later layers distinguish observed outcomes, bounded searches and applicability policy. For example, `search_exhausted` records the outcome of a bounded search, `policy_excluded` records a selection decision, and `baseline_unavailable` records an unavailable baseline. Admission to the coverage layer alone makes no assertion about an individual test's coverage hits.
