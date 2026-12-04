# Clang mutation tools

Each directory in `srcfile/` implements a Clang-based mutation or position-selection tool. The example uses the compiled programs from `exefile/` and the C fragments in `testFile/`. Install CMake, a C++ compiler, LLVM and Clang development packages, including the clang-cpp shared library. Configure with the paths to the LLVM and Clang CMake package directories supplied by your installation.

```sh
cmake -S examples/mutator -B build/mutator -DLLVM_DIR="$(llvm-config --cmakedir)" \
  -DClang_DIR="$(llvm-config --prefix)/lib/cmake/clang"
cmake --build build/mutator --parallel 2
cmake --install build/mutator --prefix "$PWD/examples/mutator"
```

The operators originate from ETEM. [Publication](https://doi.org/10.1145/3691620.3695074)
