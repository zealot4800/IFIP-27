# Knowledge base for the LLM pipeline

All text here was written for this project in our own words from the
standards and documentation named in each entry's `source` line (RFC 2328,
RFC 4271, RFC 826, IEEE 802.1Q/802.1D/802.1AB, OpenFlow 1.3, FRR, Open
vSwitch, iproute2, tc, iptables). Nothing is quoted, so it can be released
with the dataset.

| File | Partition | Entries |
|---|---|---|
| `sources/spec.md` | Protocol specifications, one chunk per section | 23 |
| `sources/impl.md` | FRR / OVS / OpenFlow / iproute2 / tc / iptables behaviour | 18 |
| `sources/runbooks.md` | Runbooks: 18 fault types, normal, 22 symptom entries, 2 guidance entries | 43 |
| `sources/xlinks.json` | Cross-layer links: symptom key to candidate causes (graph edges, not text) | 41 |
| case memory | Development-split incidents, built by `python -m rca kb build --cases-from ...` | one per incident |

Entry format: a line `@@ id: <id>`, then `key: value` header lines
(`title`, `layer`, `protocol`, `states`, `signals`, `causes`, `kind`,
`source`), a blank line, and the body. `layer`/`protocol` drive stage 1 of
retrieval, `causes` drives stage 2 (through `xlinks.json`), `signals` ties an
entry to evidence record signals. Edit or add entries freely; rebuild the
index afterwards (`python -m rca kb build ...`), and check them with
`python -m rca kb show`.

Symptom keys (the left side of `xlinks.json`) are computed from the evidence
records by `symptoms()` in `rca/knowledge/symptoms.py`.
