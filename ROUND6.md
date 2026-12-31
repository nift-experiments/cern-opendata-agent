# Round 6 — Optimisation and final certification

Round 6 retains Nift v4.25.0 and the Round 5.1 architecture, and adds measured engineering improvements:

- Open Data preparation: early-return compiled URL rewriting, shared per-record filter fragments, parallel document conversion, fresh-output direct writes with atomic fallback, explicit CLI shutdown, reusable Markdown instances, and preservation of the source hash across maintenance for fast template preparation.
- Open Data publication: evaluated released Nift VM template engine and 16 build threads. The experiment was reverted to the default legacy engine and four threads because cold disk-backed and no-change publication regressed on same-host checks. Cold publication remains dominated by 31,671-output filesystem work and is documented in the Nift core handover.
- Open Data verification: exhaustive independent verification rewritten to avoid whole-page unescaping, redundant link stat calls and quadratic filter member scans; complete certification falls to roughly 35 s on four workers with identical assertions and worker scaling recorded.
- Adaptive maintenance: planner selects targeted incremental, batched incremental reconstruction or complete clean reconstruction with machine-readable estimates, strategy and rationale; 25k auto uses batched reconstruction and is measured near 26-28 s on the benchmark host. Forced clean reconstruction and standalone independent/cumulative strategy comparisons are recorded in campaign evidence.
- Search: corpus-derived hot single/pair/triple/punctuation/phrase/DOI-prefix plans, parallel materialisation, and faster build tokenisation. Semantic parity is preserved for all 168 queries across repeated sustained runs; multi-term plan latency and uncached throughput improve substantially. Index build remains ~8 s with ~1,633 expressions; the trade-off is documented.
- ROOT Reference: negative-control mutation validity fixed, expanded to nine controls including documentation, inheritance, cross-reference, anchors and search entries, all 9/9 detected; search index and entry verification added; verifier reuses XML maps across controls.
- ROOT web/CMS: cached YAML context, navigation-change invalidation, faster smart typography, shared search entries from render workers, and reduced no-change overhead.
- Task graphs retain digest-based verification caching; repeated paired benchmarks and invalidation controls are recorded in campaign `evidence/round6/`.

This is an unofficial Nift Labs engineering campaign; upstream CERN data and rights remain with their owners.
