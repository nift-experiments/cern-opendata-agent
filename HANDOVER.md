# HANDOVER — CERN Open Data Portal — agent-optimised metadata catalogue (agent)

## Status: verified migration complete for declared scope

- Pinned upstream: https://github.com/cernopendata/opendata.cern.ch @ `ffe2c2cb7c608aab92e1f24213e67efbff5f7f07`.
- Nift: certified v4.24.0, binary SHA-256 `43f8c7767b05923360f1ea9abf7c6754eb75179188ad608fa379af79aa637b92`, no core modifications.
- Verification: Round 2 extended verifier: 0 issues over 31,671 routes, 31,494 records, 467,233 file references, 22,695 DOIs, 25,382 licences, 81 docs and 93 facets; negative controls 16/16. Batch limitation as faithful.
- Performance (Linode Round 2 raw samples; no 95% CI): Round 2 Linode (raw samples, no 95% CI): cold 84.99-85.83 s (prepare 62.3-62.5 s + Nift build 23.2-23.5 s); settled no-change 0.745-1.026 s (0 rebuilt); doc edit 1.33-1.35 s; filter template approx 0.95 s; prepared-input full build 22.16 s at 130 MB RSS. Public 831.27 MB; generated 502.4 MB; search 13.02 MB. Adds llms.txt and data/records-index.json.
- Evidence files: `verification/` (committed reports) and campaign `evidence/provenance.json`, `evidence/benchmarks_*.json`, `evidence/incremental_tests.json`.

## Entry points

- Preparation/publication scripts are under `scripts/` (see README reproduce commands).
- `mode.json` distinguishes faithful vs agent-optimised repository.
- `source/upstream.json` records pinned revision and scope.

## Current limitations / handover notes

- Round 2 timings are raw samples on one temporary Linode g6-dedicated-4 (no 95% confidence certification); Round 1 local measurements are retained in campaign evidence. The Linode was deleted and cleanup verified; see campaign PROGRESS/HANDOVER for exact cost. A future round can add ABBA repetitions and confidence intervals.
- Generated output and upstream source can be recreated from the pinned revision; large outputs are gitignored.
- See `investigation/KNOWN-DIVERGENCES.md` for explicit scope boundaries and divergences.
- Do not modify Nift core; report any core issue with a minimal reproduction separately.

## Round 3
See `ROUND3.md` and `verification/` for Round 3 exact-reconciliation, zero-defect verification and Linode raw-sample results. Live report: https://lab.nift.dev/sites/cern/.
