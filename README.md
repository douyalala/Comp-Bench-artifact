# Comp-Bench

Comp-Bench is a benchmark for isolating compiler bugs. The released dataset contains 5,201 GCC and LLVM bugs with 12,990 regression tests. Each instance links a public compiler revision, a fix, test material and faulty source files. The empirical study evaluates ten isolation techniques on subsets defined by their input requirements.

## Reproduce the paper tables

From this directory, run the following with Python 3.10 or later. The analysis uses the Python standard library, the supplied dataset and the compressed file rankings. Allow about 1 GiB of temporary disk space.

```sh
python3 analysis/run_all.py
```

The main accuracy table is in `results/accuracy.json`. The appendix uses all 12,990 tests as its denominator. Across twelve configurations, 1,312 distinct tests have a Top-5 hit and 2,506 have a Top-20 hit. [Paper results and scripts](analysis/README.md)

## Run a regression test

The CLI reads the semantic release. The following example selects a GCC bounds-warning test. Image preparation requires Docker, Git, network access to the public repositories and space for compiler builds. The test exercises the buggy revision, so a failing oracle is the expected observation.

```sh
export PATH="$PWD/framework/bin:$PATH"
comp-bench info -p gcc -i gcc-100137 --format json
comp-bench init -p gcc
comp-bench checkout -p gcc -i gcc-100137 -w "$PWD/work"
comp-bench compile -w "$PWD/work/gcc-100137"
comp-bench test -w "$PWD/work/gcc-100137" --test-id ff70409d21bebab031a7e238
```

| Directory | Contents |
|---|---|
| [dataset](dataset/README.md) | Collection records, semantic decisions and method applicability layers |
| [framework](framework/README.md) | Unified compiler checkout, build, test and coverage CLI |
| [environments](environments/README.md) | Docker build recipes for GCC and LLVM |
| [experiment_results](experiment_results/README.md) | Per-test file rankings for the ten techniques and the two extended-budget configurations |
| [analysis](analysis/README.md) | Scripts for dataset statistics, subset overlap, isolation accuracy and statistical comparisons |
| [examples](examples/README.md) | RecBi integration and Clang-based mutation tools |
| [prompts](prompts/README.md) | LLVM differential-test conversion prompt |

The compiler sources and patches originate from the GCC and LLVM projects; the bug descriptions originate from their public issue trackers. [GCC licensing](https://gcc.gnu.org/onlinedocs/gcc/Copying.html) · [LLVM licensing](https://llvm.org/docs/DeveloperPolicy.html#copyright-license-and-patents)
