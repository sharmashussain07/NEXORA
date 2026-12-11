# NEXORA 2.0

NEXORA is a local digital-footprint investigation workspace for collecting public articles and examining claim, source, author, account, reference, and publication-time relationships. It keeps human review and traceable evidence central: similarity, graph structure, and temporal patterns are investigative signals, not proof of truth, intent, or coordination.

## Features

- Investigations, public URL ingestion, GDELT search, RSS/Atom collection, canonical URL handling, duplicate detection, evidence records, audit history, and Markdown export.
- Rule-based English claim extraction and a TF-IDF baseline.
- Pretrained `sentence-transformers/all-MiniLM-L6-v2` embeddings, cosine comparison, saved-claim comparison, and persistent vectors in SQLite. Existing vectors are reused. Model loading/inference failures are reported; unavailable embeddings are never represented as semantic scores.
- Same, paraphrase/similarity, opposing, and unrelated/undetermined comparisons where the scores and contradiction cues support them. High similarity alone does not mean claims agree.
- NetworkX Louvain communities, reproducible seed 42, member/relationship inspection, and color-coded Cytoscape graph. A cluster is not a misinformation or coordination label.
- Temporal linked-article clustering compared against exactly 1,000 reproducible timestamp shuffles, with empirical p-value, percentile, and null distribution.
- Public bylines and explicit author account references when provided by source metadata. Synthetic demo social posts, authors, and accounts are marked as DEMO DATA and are not real identities.
- Evidence and counter-evidence links, source references, investigation timeline, alternative explanations, and evaluation reports.
- A 40-pair balanced dataset separated into train, development, and held-out test splits. Evaluation results are computed by the script; Sentence Transformer metrics remain unavailable rather than fabricated if the model cannot load.

## Architecture and technology

- **Backend:** Python, FastAPI, Pydantic, SQLite, HTTPX, NetworkX, Sentence Transformers, NumPy, scikit-learn, and Matplotlib.
- **Frontend:** native HTML, CSS, ES modules, and Cytoscape.js; served by FastAPI from `frontend/`. No separate JavaScript build or package manager is required.
- **Persistence:** existing legacy `inv` / `art` records remain supported alongside the structured articles, claims, entities, relationships, evidence, audit, embeddings, and social-post tables. Safe `CREATE TABLE IF NOT EXISTS` / column updates run at startup.
- **Evaluation:** `evaluation/data/train.csv`, `dev.csv`, `test.csv`; generated reports are written under `evaluation/reports/`.

## Install and run in VS Code

Open the `nexora` folder in VS Code. In the integrated PowerShell terminal:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python -m backend.migrate
python -m uvicorn backend.main:app --reload
```

Open <http://127.0.0.1:8000>. The existing frontend is served by the backend. The first request that needs embeddings downloads the pretrained MiniLM model from Hugging Face and may take longer; subsequent in-process calls reuse the loaded model. No LLM API key is required. Do not commit `.env`, the database, or backups.

### Configuration and database

Copy `.env.example` to `.env` for optional local settings. Environment variables take precedence. Supported collection settings:

```text
VYRON_DB_PATH=vyron.db
VYRON_GDELT_URL=https://api.gdeltproject.org/api/v2/doc/doc
VYRON_HTTP_TIMEOUT=20
VYRON_COLLECTION_CACHE_TTL=300
VYRON_COLLECTION_MAX_RESULTS=8
VYRON_COLLECTION_REQUEST_INTERVAL=1.0
VYRON_GDELT_MAX_RETRIES=3
VYRON_RSS_FEEDS=https://example.org/feed.xml
```

The default SQLite file is `vyron.db` in the project directory. `python -m backend.migrate` makes a timestamped backup before applying schema updates. Existing investigation and article records are retained.

## API

FastAPI's interactive endpoint documentation is available at <http://127.0.0.1:8000/docs>.

| Method | Path | Purpose |
|---|---|---|
| `GET`, `POST` | `/api/investigations` | List or create an investigation |
| `GET`, `PATCH` | `/api/investigations/{id}` | Read or update an investigation |
| `POST` | `/api/investigations/{id}/collect` | Collect from GDELT and enabled feeds |
| `POST` | `/api/investigations/{id}/ingest-url` | Ingest a public article URL |
| `GET` | `/api/investigations/{id}/graph` | Investigation nodes, relationships, findings, and communities |
| `GET` | `/api/investigations/{id}/communities` | Recompute Louvain communities and return members/edges |
| `POST` | `/api/claims/compare` | Compare two supplied claims; reports model availability and TF-IDF baseline |
| `POST` | `/api/investigations/{id}/claims/embeddings` | Generate missing claim embeddings and reuse saved vectors |
| `POST` | `/api/investigations/{id}/claims/compare` | Compare extracted claims by stored IDs |
| `GET` | `/api/semantic/status` | Check model availability and comparison thresholds |
| `GET` | `/api/investigations/{id}/temporal-null-model` | Run the 1,000-shuffle temporal test |
| `GET` | `/api/investigations/{id}/social-posts` | Read evidence-linked social-post records |
| `GET` | `/api/evaluation/report` | Run and return the held-out claim evaluation |
| `GET` | `/api/investigations/{id}/export` | Export a Markdown investigation report |
| `POST` | `/api/demo` | Create clearly labelled synthetic demonstration records |

Other existing article, claim, entity, findings, relationship, audit, RSS feed, and evidence endpoints are preserved.

## Claim evaluation

Run the evaluation from the project directory:

```powershell
python -m evaluation.evaluate_similarity
```

The script validates that the three split files are disjoint and contain exactly 40 pairs (10 per label); it fits the TF-IDF vocabulary on train data, reserves development data, and computes metrics against the 16-pair held-out test split. Thresholds are fixed in code and are not tuned on the test set. It writes `results.json`, `comparison_report.md`, and confusion-matrix PNGs in `evaluation/reports/`. If MiniLM is unavailable, real TF-IDF results are still generated and semantic metrics are explicitly null/unavailable.

These hand-authored pairs form a small implementation check, not evidence of broad real-world generalization. Precision, recall, F1, accuracy, and confusion matrices measure only this held-out sample.

## Testing

From the project directory:

```powershell
python -m unittest discover -s tests -v
python -m compileall -q backend evaluation tests
node --check frontend\app.js
node --check frontend\api.js
```

The backend tests use temporary SQLite databases and include embedding persistence/reuse, semantic comparison behavior, Louvain clustering, all 1,000 temporal shuffles, author/account provenance, synthetic social relationships, split integrity, evaluation metrics, and API routes.

## Evidence, uncertainty, and limitations

- Article text, timestamps, public bylines, explicit account metadata, external references, and synthetic markers are retained with source/evidence records. An author/account connection is created only when the byline or explicit account reference is present.
- Opposing-claim cues are heuristic, not a fact-check. Similarity does not establish agreement. Missing embeddings are returned as unavailable rather than replaced with TF-IDF values.
- Temporal tests use timestamp exchangeability among articles connected by shared extracted claims or references. Results do not control for breaking news, shared public sources, wire-service distribution, official announcements, topic, publisher, or weekday effects.
- Communities are graph structure only. They are not labelled as malicious, misinformation, or coordinated.
- Claim and entity extraction are simple English-oriented rules; they may miss claims or misidentify names.
- Public collection follows the project's URL validation and robots checks; source coverage and metadata quality vary. Run locally and do not expose the development server to untrusted networks.
