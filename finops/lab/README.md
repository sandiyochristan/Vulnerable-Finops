# Synthetic scenario runner

This local CLI groups implemented scenarios from `../dvap` and `../knowledge`; it is not a network control center or an implementation of the complete requested scenario catalog. Both child suites use temporary, discarded synthetic state and do not connect to real banks or finance systems. The DVAP case runs actual FinOps and vendored DVAP applications via child-process test clients; the knowledge case exercises the local document store. The harnesses and demo identities do not provide isolation from hostile local users.

From the workspace root, install the component dependencies described in the backend and DVAP READMEs, then:

```sh
python finops/lab/scenario_runner.py list
python finops/lab/scenario_runner.py all --output finops/test-results/lab-secure.json
python finops/lab/scenario_runner.py all --compare --allow-vulnerable --output finops/test-results/lab-comparison.json
```

Without both `--compare` and `--allow-vulnerable`, the deliberately vulnerable cases do not run. A `--compare` request without the explicit opt-in fails. A requested output file is overwritten. Each report includes `schema_version`, `synthetic_only`, overall status and each child suite's original machine-readable evidence. This is a CLI orchestration layer: it does not merge identity systems, alter live configuration, make a secure deployment, or prove actual agent prompt injection. See the individual component READMEs for exact scenarios, preconditions and limitations.

Run unit checks with `cd finops/lab && python -m unittest -v`. A local execution of both modes is recorded under `../test-results/`; these results are not AWS, browser, or network-isolation tests.
