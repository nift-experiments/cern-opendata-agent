# Known divergences and scope limits

- Declared upstream scope is the pinned revision `ffe2c2cb7c608aab92e1f24213e67efbff5f7f07`; later upstream changes are out of scope.
- Generated HTML routes are reproduced in Nift output layout; deployment path mapping is documented in the campaign report when it differs from upstream hosting (e.g. reference guide under `/reference/` instead of `/doc/master/`).
- Local verification checks content, symbol, link/anchor, search, sitemap and metadata parity. It is not a comprehensive WCAG certification and does not guarantee pixel-identical upstream theme rendering.
- Upstream content/licence limits: Repository GPL-2.0; per-record dataset licences preserved; no data payloads mirrored.
- Benchmark provenance: timings are local workstation exploratory measurements, not Linode-certified benchmarks; see campaign report limitations.
- Any legacy upstream broken links or out-of-scope docs are redirected/handled explicitly in scripts and documented in campaign evidence; see repository verification reports and campaign `evidence/feasibility-matrix.json`.
