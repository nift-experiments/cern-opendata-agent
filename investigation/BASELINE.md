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

0 issues after exhaustive full-corpus verification; 14/14 fixture negative controls detected.

## Benchmark evidence (local workstation; not Linode-certified)

Cold build measured 38.17 s on local host (prepare 27.14 s + Nift build 11.02 s); optimized incremental plan shared with faithful (no-change ~0.8 s, doc edit ~1.2 s). Public payload reduced slightly vs faithful; agent adds llms.txt and data/records-index.json.
