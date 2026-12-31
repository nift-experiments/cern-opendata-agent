# CERN Open Data Portal — agent-optimised metadata catalogue — Nift migration (agent)

**Operation Hadron Banana · unofficial Nift Labs experiment · primary Nift v4.25.0; v4.24.0 compatibility retained**  
_Nift binary SHA-256 `43f8c7767b05923360f1ea9abf7c6754eb75179188ad608fa379af79aa637b92`; no Nift core changes._  
Not affiliated with, authorised by, sponsored by or endorsed by CERN or the upstream project.

## Pinned inputs and licences

- Upstream: https://github.com/cernopendata/opendata.cern.ch @ `ffe2c2cb7c608aab92e1f24213e67efbff5f7f07`
- Stack: Invenio/Python portal + JSON records/docs
- Rights: Repository GPL-2.0; per-record dataset licences preserved; no data payloads mirrored.
- See `ATTRIBUTION.md`, `source/upstream.json`, `investigation/BASELINE.md` and `LICENSE`.

## Architecture

Compact flat record template, stripped breadcrumb/MathJax chrome on records, llms.txt and /data/records-index.json machine-readable index in addition to search JSON. Same scientific metadata and file references.

- Routes/corpus: 31,671 routes (31,494 records, 81 docs, 93 facets).
- Verification: Round 2 extended verifier: 0 issues over 31,671 routes, 31,494 records, 467,233 file references, 22,695 DOIs, 25,382 licences, 81 docs and 93 facets; negative controls 16/16. Batch limitation as faithful.
- Performance (agent, Round 2 Linode raw samples; no 95% CI; local Round 1 archive in campaign evidence): Round 2 Linode (raw samples, no 95% CI): cold 84.99-85.83 s (prepare 62.3-62.5 s + Nift build 23.2-23.5 s); settled no-change 0.745-1.026 s (0 rebuilt); doc edit 1.33-1.35 s; filter template approx 0.95 s; prepared-input full build 22.16 s at 130 MB RSS. Public 831.27 MB; generated 502.4 MB; search 13.02 MB. Adds llms.txt and data/records-index.json.

## Reproduce

```sh
pip install -r requirements.txt   # Python-Markdown/pymdownx/PyYAML/bs4/lxml as needed
Same commands as faithful with mode.json=agent.
```

Generated contexts and output trees are gitignored. Upstream source is fetched at the pinned revision; see `investigation/BASELINE.md`.

## Known limitations

- Round 2 benchmarks were measured on a temporary Linode g6-dedicated-4 as raw samples without 95% CI; Round 1 local measurements are archived. See campaign `evidence/round2/` and `HANDOVER.md`. Expanded ROOT Reference has one known TOC anchor; Open Data batch maintenance differs on 2-3 of 31,671 routes for batches >=10. No generated output is committed.
- This is an experimental migration of the stated scope, not a claim of complete upstream replacement (see `investigation/KNOWN-DIVERGENCES.md`).
- No official CERN endorsement or production deployment is implied.

## Licence

Experiment tooling/templates Apache-2.0. Upstream content and scientific data remain under upstream terms/notices.

## Round 3
See `ROUND3.md` and `verification/` for Round 3 exact-reconciliation, zero-defect verification and Linode raw-sample results. Live report: https://lab.nift.dev/sites/cern/.


## Round 5

See [ROUND5.md](ROUND5.md) for Round 5 performance, exact 1–25,000 operation certification, task runner and browser results.

## Round 5.1

See [ROUND5.1.md](ROUND5.1.md) for the Round 5.1 performance, task-graph and verification changes.

## Round 6

See [ROUND6.md](ROUND6.md) for the Round 6 optimisation, adaptive maintenance and certification work.
