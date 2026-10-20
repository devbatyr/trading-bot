# Experiments

One file = one experiment: a `ScannerConfig` (`shared/src/shared/scanner_config.py`) as JSON; keys not listed keep the E00 defaults, `id` / `description` / `hypothesis` are labels only. Unknown keys are an error.

1. Write the hypothesis in `docs/research/experiments.md` BEFORE the run, copy `E00.json` to `experiments/E<NN>.json` and change only the fields under test.
2. Run (this server: `--workers 2` only; replay needs the cache in `REPLAY_DATA_DIR`): `python -m signal_generator.replay run --from 2026-01-01 --to 2026-08-31 --config experiments/E01.json --workers 2 --run-id E01-v1`
3. Evaluate: `python scripts/analysis/readiness.py --run-id E01-v1` - prints the monthly table, the economics, the readiness criterion and a ready journal row; writes `<REPLAY_DATA_DIR>/runs/E01-v1/readiness.json`.
4. Months 2026-09 and 2026-10 are a holdout: replay up to `--to 2026-08-31`; `readiness.py` hides them unless `--include-holdout` is given (do that once per final candidate, not for tuning).
5. Paste the printed row into the journal table and fill the detailed entry (template in `docs/research/experiments.md`).
