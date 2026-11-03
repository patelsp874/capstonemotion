# Final review record

Three independent reviewers were dispatched with the prescribed blind, edge-case and acceptance boundaries. Each delivered concrete findings before the account usage limit interrupted its final report. This is not a completed independent clean-review verdict. The main agent reproduced the findings and applied the fixes below; executable regressions and the local demo were checked afterward.

All confirmed findings were implementation patches within the approved design:

| Finding | Resolution and evidence |
|---|---|
| An explicitly ignored Manufacturer Name field could be reread as brand metadata. | Explicit map decisions take precedence over inferred metadata columns; catalog regression verifies no brand/form is learned. |
| Approved renames/removals could leave parent model tags or reviewed aliases under obsolete IDs. | Replacement mapping translates compatible classifier rows and reviewed support together, restricts the new namespace, and removes obsolete support. An actual tiny DistilBERT replacement test checks the saved head, dictionary and aliases. Unrecognized model labels cannot become arbitrary accepted roles. |
| High model scores could hide conflicting reviewed attribute identities. | Cross-attribute reviewed conflicts remain review candidates with alternatives even with a 0.99 model score. |
| Runtime units/Boolean/operator vocabulary was captured from the source config. | Imported lookups now resolve from request/category context. Independent-runtime tests cover custom volts and negation without leakage. |
| A wordpiece model span could silently expand to a different serving token. | Exact character boundaries remain review evidence, with an explicit warning and catalog fallback available. |
| Mixed-reading roles could be assigned the primary category. | Model roles retain their source family through merging and canonical response conversion. |
| Repeated runtime activation retained all previous model weights. | LRU caches bound model weights to four checkpoints and engines to eight; model-cache regression verifies eviction. |
| Unresolved routing discarded uncertainty evidence and model warnings. | Separate unresolved evidence fields feed canonical review candidates while preserving the old empty assertions/roles contract. |

The reviewed-phrase punctuation-width hypothesis was not reproduced: lookup keys preserve the tokenizer's punctuation tokens and their spaces. No speculative change was made for it.

Validation: 117 active tests pass, one optional local-input test skips. The raw historical suite has the same seven failures as the untouched original. The 34-query release report records engineering behavior, not accuracy. Remaining extraction and evaluation limits are in [evidence.md](evidence.md).
