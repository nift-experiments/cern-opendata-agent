# Round 5 — Precision, Performance and Final Certification

Official Nift **v4.25.0** is now the primary runtime; v4.24.0 remains as a compatibility configuration (`.nift/config.v424.json`). The declarative task graph is in `.nift/config.v425.json` and active `.nift/config.json` (also `scripts/enable_v425_tasks.sh` / `scripts/enable_v424_config.sh`). Tasks expose clean, incremental, verification, recovery and repository-specific maintenance operations.

All code changes and verification were rerun on the isolated Round 5 Linode g6-dedicated-4 host (4 vCPU/8 GB); raw evidence is in the campaign `evidence/round5/` archive and in `benchmarks/`/`verification/`. The canonical report is generated from `r5-manifest.json`.

## Published results

- Complete cold source-to-site: **36.95 s faithful / 37.88 s agent** (preparation 23.84/24.27 s; native Nift build 13.11/13.61 s).
- Settled no-change: 0.91/0.93 s; single-record maintain: 1.10/1.17 s; doc edit: 1.24/1.31 s.
- Corrected exact 1–25,000 operation reconciliation: both faithful and agent cumulative and independent matrices pass with zero differences against clean rebuilds; 25,000 cumulative 32.93 s faithful / 33.93 s agent. The historical nominal 25k batch was actually 18,889 operations and is excluded.
- Record/filter template rebuilds: filter template (93 pages) 6.01 s; record template (31,494 pages) 14.03 s.
- Search: exact ID/DOI 0.02/0.02 ms; common term 0.06 ms; uncached mixed throughput peaks 1533.5 QPS; cached profile 77020 QPS reported separately. Python/native parity 168/168 deterministic queries.
- State integrity: digest-sealed metadata/dependency/raw state; recovery/corruption controls 20/20 pass; mutation families all pass/fail-clear.

## Honest gaps

Cold &lt;20 s / prepared build &lt;5 s, no-change &lt;0.4 s and single maintain &lt;0.5 s targets remain missed on this host. Search precomputed top-k adds about 6.0 s to index build time and is a deliberate trade-off.

## Variant

This repository is the agent-optimised variant. Verification and benchmark evidence for both variants is retained in `verification/` and the campaign archive.
