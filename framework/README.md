# Compiler framework

Add `framework/bin` to PATH. Use `comp-bench pids` to list compilers, `bids -p llvm` to list LLVM instances, and `info -p llvm -i INSTANCE --format json` to read an instance and its test IDs. Run `comp-bench COMMAND --help` for command arguments.

| Command | Operation |
|---|---|
| `init` | Build a local compiler base image |
| `checkout` | Prepare the compiler at the base commit and apply the regression-test material |
| `compile` | Build the target compiler; `--coverage` selects instrumentation |
| `test` | Execute the selected oracle; `--test-id` selects its path and ordinary or differential mode |
| `get-test-coverage` | Run an instrumented test and write its source coverage as JSON |

For the GCC example in the root quick start, run:

```sh
comp-bench compile -w "$PWD/work/gcc-100137" --coverage
comp-bench get-test-coverage -w "$PWD/work/gcc-100137" --test-id ff70409d21bebab031a7e238 --output "$PWD/work/coverage.json"
```

For LLVM, use `-p llvm` with init and checkout. A differential test uses the buggy and fixed compiler builds. Its registry entry has `kind: diff`.
