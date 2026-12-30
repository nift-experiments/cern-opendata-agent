# Baseline — CERN Open Data Portal — agent-optimised metadata catalogue (agent)

- Upstream repository: https://github.com/cernopendata/opendata.cern.ch
- Pinned commit: `ffe2c2cb7c608aab92e1f24213e67efbff5f7f07`
- Upstream technology: Invenio/Python portal + JSON records/docs
- Licence/rights: Repository GPL-2.0; per-record dataset licences preserved; no data payloads mirrored.
- Source model: Compact flat record template, stripped breadcrumb/MathJax chrome on records, llms.txt and /data/records-index.json machine-readable index in addition to search JSON. Same scientific metadata and file references.
- Corpus counts: 31,671 routes (31,494 records, 81 docs, 93 facets).
- Nift version: v4.24.0 (certified release; binary SHA-256 `43f8c7767b05923360f1ea9abf7c6754eb75179188ad608fa379af79aa637b92`)

## Reproduction boundary

Generation/verification commands are listed in the repository README. Upstream source is acquired at the pinned commit and never modified. Outputs, generated contexts and local toolchains are gitignored. Where upstream generators are retained (Doxygen XML for C++, MkDocs baseline for CMS comparison), their role and measured cost are documented in the campaign report.

## Verification evidence

Round 2 extended verifier: 0 issues over 31,671 routes, 31,494 records, 467,233 file references, 22,695 DOIs, 25,382 licences, 81 docs and 93 facets; negative controls 16/16. Batch limitation as faithful.

## Benchmark evidence (temporary Linode Round 2 raw samples; R1 local in archive)

Round 2 Linode (raw samples, no 95% CI): cold 84.99-85.83 s (prepare 62.3-62.5 s + Nift build 23.2-23.5 s); settled no-change 0.745-1.026 s (0 rebuilt); doc edit 1.33-1.35 s; filter template approx 0.95 s; prepared-input full build 22.16 s at 130 MB RSS. Public 831.27 MB; generated 502.4 MB; search 13.02 MB. Adds llms.txt and data/records-index.json.
