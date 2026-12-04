# Compiler environments

The `gcc/` and `llvm/` directories contain Ubuntu 22.04 Docker recipes, compiler build scripts and regression-test drivers. Shared checkout and coverage helpers are in `scripts/`.

From the artifact root, run `framework/bin/comp-bench init -p gcc` or `framework/bin/comp-bench init -p llvm`. The command uses the artifact root as the Docker build context and builds the local image for that compiler. Supply `--repo-path /path/to/clone` to initialize from a local compiler checkout. The image holds the compiler source tree and build dependencies. Build and run the regression tests through the framework CLI.
