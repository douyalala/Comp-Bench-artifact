# RecBi

The example uses an A2C policy to select C/C++ mutations, runs the selected test through Comp-Bench and ranks compiler files using failing and passing coverage. Install Python packages `numpy` and `torch` and build the [mutation tools](../mutator/README.md). Start with the GCC Docker image prepared by `framework/bin/comp-bench init -p gcc`.

From the artifact root, run:

```sh
python3 -m examples.RecBi --project gcc --instance-id gcc-100137 \
  --test-id ff70409d21bebab031a7e238 --work-dir "$PWD/work" \
  --output-dir "$PWD/work/recbi-bounds" --loops 1
```

The output includes `final_ranking.csv`. The action definitions are in `ini_actions.txt`; `--help` lists the search parameters. Choose a separate output directory per seed.
