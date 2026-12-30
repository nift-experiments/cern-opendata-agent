# CERN Open Data Portal — agent-optimised metadata catalogue — Nift migration (agent)

**Operation Hadron Banana · unofficial Nift Labs experiment · certified Nift v4.24.0**  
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
- Verification: 0 issues after exhaustive full-corpus verification; 14/14 fixture negative controls detected.
- Performance (agent, local workstation, **not Linode-certified**): Cold build measured 38.17 s on local host (prepare 27.14 s + Nift build 11.02 s); optimized incremental plan shared with faithful (no-change ~0.8 s, doc edit ~1.2 s). Public payload reduced slightly vs faithful; agent adds llms.txt and data/records-index.json.

## Reproduce

```sh
pip install -r requirements.txt   # Python-Markdown/pymdownx/PyYAML/bs4/lxml as needed
Same commands as faithful with mode.json=agent.
```

Generated contexts and output trees are gitignored. Upstream source is fetched at the pinned revision; see `investigation/BASELINE.md`.

## Known limitations

- Benchmarks were measured on a local Linux workstation, not a dedicated Linode; they are exploratory comparisons, not statistically certified Linode publication results. See campaign `evidence/provenance.json` and `HANDOVER.md`.
- This is an experimental migration of the stated scope, not a claim of complete upstream replacement (see `investigation/KNOWN-DIVERGENCES.md`).
- No official CERN endorsement or production deployment is implied.

## Licence

Experiment tooling/templates Apache-2.0. Upstream content and scientific data remain under upstream terms/notices.
