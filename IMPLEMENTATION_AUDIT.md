# NEXORA implementation audit

## Existing architecture

- FastAPI backend with SQLite persistence, Pydantic request models, and static frontend delivery.
- Cytoscape.js graph interface, GDELT/RSS collection, public URL ingestion, canonical URL and content-hash duplicate detection.
- Legacy `inv` and `art` tables remain in place alongside structured source, article, claim, entity, relationship, evidence, finding, audit, and embedding tables.

## Working functionality

- Investigation create/list/open/update, partial-source collection, RSS/Atom parsing, public URL ingestion, synthetic demo, report export, evidence records, graph, findings, and audit history.
- Rule-based claim and name extraction and TF-IDF claim similarity.
- Database migrations and backup support.

## Incomplete areas replaced or upgraded

- Added lazy `sentence-transformers/all-MiniLM-L6-v2` inference, persistent claim embeddings, cache reuse, cosine comparison, TF-IDF comparison, and explicit unavailable-model status.
- Added NetworkX Louvain detection with fixed seed 42, community member sizes, and graph relationships.
- Added a linked-article temporal statistic and exactly 1,000 reproducible timestamp shuffles with empirical p-value, percentile, and null distribution.
- Added byline/account metadata relationships persisted against source evidence, plus 10 per-investigation synthetic posts, authors, accounts, and article/claim links.
- Added separate train/development/held-out test CSVs and reproducible reports containing computed metrics and confusion matrices.
- Connected the frontend controls to comparison, embedding, community, temporal, and evaluation APIs; added social evidence, counter-evidence, and article/post timelines.

## Technical limitations

- Sentence-Transformer inference requires the dependency and first-use model download. If unavailable, the UI and API show no semantic score; TF-IDF remains a separately identified baseline.
- Claim extraction is an English-oriented rule and cue system, not a general NLP claim parser.
- Louvain requires a NetworkX release with `louvain_communities`.
- The temporal test is descriptive exchangeability testing and does not control for news cycles, source selection, weekday effects, or topic evolution.
- The 40-pair dataset is intentionally small and must not be interpreted as broad real-world generalization.
- Semantic similarity can indicate meaning proximity but does not establish agreement, truth, provenance, or coordination.
