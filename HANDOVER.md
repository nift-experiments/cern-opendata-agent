# HANDOVER — CERN Open Data Portal — agent-optimised metadata catalogue (agent)

## Status: verified migration complete for declared scope

- Pinned upstream: https://github.com/cernopendata/opendata.cern.ch @ `ffe2c2cb7c608aab92e1f24213e67efbff5f7f07`.
- Nift: certified v4.24.0, binary SHA-256 `43f8c7767b05923360f1ea9abf7c6754eb75179188ad608fa379af79aa637b92`, no core modifications.
- Verification: 0 issues after exhaustive full-corpus verification; 14/14 fixture negative controls detected.
- Performance (local host, NOT Linode-certified): Cold build measured 38.17 s on local host (prepare 27.14 s + Nift build 11.02 s); optimized incremental plan shared with faithful (no-change ~0.8 s, doc edit ~1.2 s). Public payload reduced slightly vs faithful; agent adds llms.txt and data/records-index.json.
- Evidence files: `verification/` (committed reports) and campaign `evidence/provenance.json`, `evidence/benchmarks_*.json`, `evidence/incremental_tests.json`.

## Entry points

- Preparation/publication scripts are under `scripts/` (see README reproduce commands).
- `mode.json` distinguishes faithful vs agent-optimised repository.
- `source/upstream.json` records pinned revision and scope.

## Current limitations / handover notes

- All published timings in this campaign are local exploratory measurements. No Linode instance was provisioned; estimated Linode expenditure for this campaign is US$0.00. A future round should repeat the benchmark matrix on a Linode per campaign protocol.
- Generated output and upstream source can be recreated from the pinned revision; large outputs are gitignored.
- See `investigation/KNOWN-DIVERGENCES.md` for explicit scope boundaries and divergences.
- Do not modify Nift core; report any core issue with a minimal reproduction separately.
