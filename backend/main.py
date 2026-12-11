import hashlib, json
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from . import core
from . import db
from . import collectors
from .models import InvestigationCreate, InvestigationUpdate

ROOT = Path(__file__).resolve().parent.parent
app = FastAPI(title="NEXORA")

q = db.q
now = db.now_iso
db.init_db()


@app.get("/health")
def health():
    return {"status": "ok", "database": "initialized"}


@app.get("/ready")
def readiness():
    try:
        db.q("SELECT 1")
        semantic = core.semantic_status()
        return {
            "status": "ready",
            "database": "ok",
            "semantic_model": {
                "loaded": semantic["loaded"],
                "load_on_demand": True,
            },
        }
    except Exception as exc:
        raise HTTPException(503, f"Readiness check failed: {type(exc).__name__}")

def save(inv, a):
    collected = now()
    content_hash = hashlib.sha256(a["text"].encode()).hexdigest()
    normalized = dict(a)
    normalized["text_excerpt"] = a.get("text_excerpt") or a["text"]
    normalized["published_at"] = a.get("published_at") or a.get("published")
    normalized["collected_at"] = collected
    normalized["original_url"] = a.get("original_url") or a["url"]
    normalized["canonical_url"] = db.canonical_url(a.get("canonical_url") or a["url"])
    normalized["content_hash"] = content_hash
    return db.save_collected_article(inv, normalized)

def load(inv):
    if not q("SELECT 1 FROM inv WHERE id=?", (inv,)):
        raise HTTPException(404, "Investigation not found")
    articles = q("SELECT * FROM art WHERE inv=?", (inv,))
    article_records = {
        row["canonical_url"]: row
        for row in q(
            "SELECT id, canonical_url, metadata FROM articles WHERE investigation_id=?",
            (inv,),
        )
    }
    claim_rows = q(
        "SELECT id, claim_text FROM claims WHERE investigation_id=?",
        (inv,),
    )
    claim_ids = {row["claim_text"]: row["id"] for row in claim_rows}
    vectors = db.list_embeddings(
        "claim", (row["id"] for row in claim_rows), core.SEMANTIC_MODEL
    )
    loaded = []
    for article in articles:
        record = article_records.get(article["url"], {})
        try:
            metadata = json.loads(record.get("metadata") or "{}")
        except (json.JSONDecodeError, TypeError):
            metadata = {}
        loaded.append({
            **article,
            "links": json.loads(article["links"]) if article["links"] else [],
            "metadata": metadata,
            "claim_ids_by_text": claim_ids,
            "claim_embeddings": {
                text: vectors[claim_id]
                for text, claim_id in claim_ids.items()
                if claim_id in vectors
            },
        })
    return loaded


def analysis(inv, articles=None):
    articles = articles if articles is not None else load(inv)
    return core.analyse(articles, db.list_social_posts(inv))


def ensure_claim_embeddings(inv, claim_ids=None):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    claims = db.q(
        "SELECT id, claim_text FROM claims WHERE investigation_id=? ORDER BY created_at, id",
        (inv,),
    )
    if claim_ids is not None:
        requested = set(claim_ids)
        claims = [claim for claim in claims if claim["id"] in requested]
        if len(claims) != len(requested):
            raise HTTPException(404, "One or more claims were not found in this investigation")
    existing = db.list_embeddings(
        "claim", (claim["id"] for claim in claims), core.SEMANTIC_MODEL
    )
    missing = [claim for claim in claims if claim["id"] not in existing]
    vectors = (
        core.generate_embeddings([claim["claim_text"] for claim in missing])
        if missing else []
    )
    if vectors is not None:
        for claim, vector in zip(missing, vectors):
            db.save_embedding("claim", claim["id"], core.SEMANTIC_MODEL, vector)
    return {
        "model": core.SEMANTIC_MODEL,
        "available": vectors is not None or not missing,
        "claims_processed": len(claims),
        "embeddings_generated": len(vectors) if vectors is not None else 0,
        "embeddings_reused": len(existing),
        "error": core.semantic_status()["error"] if missing and vectors is None else None,
    }

class Url(BaseModel):
    url: str = Field(max_length=2000)


class UrlBatch(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=25)


class RssFeedCreate(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    name: str | None = Field(default=None, max_length=200)


class RssFeedUpdate(BaseModel):
    enabled: bool

class ClaimComparison(BaseModel):
    left_claim: str = Field(min_length=1, max_length=1000)
    right_claim: str = Field(min_length=1, max_length=1000)


class StoredClaimComparison(BaseModel):
    left_claim_id: str = Field(min_length=1, max_length=100)
    right_claim_id: str = Field(min_length=1, max_length=100)


@app.post("/api/investigations")
def create(body: InvestigationCreate):
    investigation = db.create_investigation(body.model_dump())
    return {"id": investigation["id"], **investigation}

@app.get("/api/investigations")
def listing():
    return db.list_investigations()


@app.get("/api/investigations/{inv}")
def open_investigation(inv: int):
    investigation = db.get_investigation(inv)
    if not investigation:
        raise HTTPException(404, "Investigation not found")
    arts = load(inv)
    articles = q(
        "SELECT * FROM articles WHERE investigation_id=? ORDER BY collected_at DESC, id",
        (inv,),
    )
    claims = q("SELECT * FROM claims WHERE investigation_id=? ORDER BY created_at DESC", (inv,))
    entities = q(
        """
        SELECT e.*, COUNT(m.id) AS mention_count
        FROM entities e
        LEFT JOIN entity_mentions m ON m.entity_id=e.id
        WHERE m.investigation_id=?
        GROUP BY e.id
        ORDER BY mention_count DESC, e.canonical_name
        """,
        (inv,),
    )
    findings = q("SELECT * FROM findings WHERE investigation_id=? ORDER BY created_at DESC", (inv,))
    graph_analysis = analysis(inv, arts)
    db.sync_derived_findings(inv, graph_analysis["findings"])
    findings = q("SELECT * FROM findings WHERE investigation_id=? ORDER BY created_at DESC", (inv,))
    return {
        "investigation": investigation,
        "status": investigation["status"],
        "articles": arts,
        "article_records": articles,
        "claims": claims,
        "entities": entities,
        "findings": findings,
        "audit": db.get_audit_history(inv),
        **graph_analysis,
        "social_posts": db.list_social_posts(inv),
    }


@app.patch("/api/investigations/{inv}")
def update_investigation(inv: int, body: InvestigationUpdate):
    investigation = db.get_investigation(inv)
    if not investigation:
        raise HTTPException(404, "Investigation not found")
    return db.update_investigation(inv, body.model_dump(exclude_unset=True))

@app.post("/api/investigations/{inv}/collect")
async def collect(inv: int):
    await run_in_threadpool(load, inv)
    investigation = db.get_investigation(inv)
    query = investigation["query"]
    db.update_investigation(inv, {"status": "collecting"})
    db.add_audit(inv, "collection_started", "api", {
        "query": query,
        "sources": ["gdelt", "rss"],
    })
    errors = []
    saved = 0
    duplicates = 0
    source_results = {
        "gdelt": {"found": 0, "saved": 0, "duplicates": 0, "errors": []},
        "rss": {"found": 0, "entries_found": 0, "entries_matched": 0, "saved": 0, "duplicates": 0, "errors": []},
    }
    gdelt = collectors.GdeltCollector()
    try:
        gdelt_result = await run_in_threadpool(
            gdelt.search,
            query,
            limit=collectors.COLLECTION_MAX_RESULTS,
            date_from=investigation.get("date_from"),
            date_to=investigation.get("date_to"),
        )
    except Exception as exc:
        gdelt_result = {
            "articles": [],
            "from_cache": False,
            "errors": [f"GDELT collection failed: {type(exc).__name__}: {exc}"],
        }
    gdelt_errors = gdelt_result["errors"]
    source_results["gdelt"]["found"] = len(gdelt_result["articles"])
    source_results["gdelt"]["errors"] = gdelt_errors
    errors.extend([f"GDELT: {error}" for error in gdelt_errors])
    urls = [article["canonical_url"] for article in gdelt_result["articles"]]
    for article in gdelt_result["articles"]:
        url = article["canonical_url"]
        try:
            ingested = {
                **article,
                "text": article.get("text_excerpt") or article.get("title") or "",
                "text_excerpt": article.get("text_excerpt") or article.get("title") or "",
            }
            try:
                fetched = await run_in_threadpool(core.ingest, url)
                ingested.update({
                    key: fetched.get(key)
                    for key in (
                        "title", "text", "text_excerpt", "published",
                        "published_at", "publisher", "author", "account_url",
                        "links",
                    )
                    if fetched.get(key)
                })
            except Exception as fetch_exc:
                ingested["ingestion_warning"] = (
                    f"Article body unavailable; retained GDELT metadata: "
                    f"{type(fetch_exc).__name__}: {fetch_exc}"
                )
            ingested["publisher"] = ingested.get("publisher") or article.get("publisher")
            ingested["published_at"] = ingested.get("published_at") or article.get("published_at")
            ingested["collected_at"] = db.now_iso()
            result = await run_in_threadpool(save, inv, ingested)
            if result["saved"]:
                saved += 1
                source_results["gdelt"]["saved"] += 1
            elif result["duplicate"]:
                duplicates += 1
                source_results["gdelt"]["duplicates"] += 1
        except Exception as exc:
            message = f"GDELT article {url}: {type(exc).__name__}: {exc}"
            errors.append(message)
            source_results["gdelt"]["errors"].append(message)

    rss_urls = [
        row["url"] for row in db.list_rss_feeds()
        if row["enabled"] == 1
    ]
    rss_urls.extend(
        row["url"]
        for row in db.list_investigation_sources(inv, "rss")
        if row["enabled"] == 1
    )
    rss_urls = list(dict.fromkeys(rss_urls))
    rss_article_count = 0
    if rss_urls:
        rss_result = await run_in_threadpool(
            collectors.RssCollector().collect,
            rss_urls,
            query=query,
        )
        source_results["rss"]["entries_found"] = rss_result["entries_found"]
        source_results["rss"]["entries_matched"] = rss_result["entries_matched"]
        source_results["rss"]["found"] = rss_result["entries_matched"]
        source_results["rss"]["errors"] = rss_result["errors"]
        errors.extend([f"RSS: {error}" for error in rss_result["errors"]])
        rss_article_count = len(rss_result["articles"])
        for article in rss_result["articles"]:
            try:
                result = await run_in_threadpool(save, inv, article)
                if result["saved"]:
                    saved += 1
                    source_results["rss"]["saved"] += 1
                elif result["duplicate"]:
                    duplicates += 1
                    source_results["rss"]["duplicates"] += 1
            except Exception as exc:
                message = f"RSS article {article.get('original_url') or article.get('url')}: {type(exc).__name__}: {exc}"
                errors.append(message)
                source_results["rss"]["errors"].append(message)

    if (saved or duplicates) and errors:
        collection_status = "partial"
    elif saved or duplicates:
        collection_status = "active"
    elif errors:
        collection_status = "collection_failed"
    else:
        collection_status = "active"
    db.update_investigation(inv, {"status": collection_status})
    db.add_audit(inv, "collection_completed", "api", {
        "found": len(urls),
        "errors": errors,
        "saved": saved,
        "duplicates": duplicates,
        "sources": ["gdelt", "rss"],
        "source_results": source_results,
        "rss_query_filter": query,
        "gdelt_from_cache": gdelt_result["from_cache"],
    })
    return {
        "found": len(urls),
        "rss_entries": rss_article_count,
        "saved": saved,
        "duplicates": duplicates,
        "from_cache": gdelt_result["from_cache"],
        "errors": errors,
        "source_results": source_results,
        "rss_query_filter": {
            "query": query,
            "behavior": "Only RSS entries containing at least one query term in title or description are saved.",
            "entries_found": source_results["rss"]["entries_found"],
            "entries_matched": source_results["rss"]["entries_matched"],
        },
        "status": collection_status,
        "sources": {
            "gdelt": len(urls),
            "rss": rss_article_count,
        },
    }

@app.post("/api/investigations/{inv}/ingest-url")
async def ingest_url(inv: int, body: Url):
    await run_in_threadpool(load, inv)
    try:
        article = await run_in_threadpool(core.ingest, body.url)
        result = await run_in_threadpool(save, inv, article)
    except Exception as e:
        db.add_audit(inv, "url_ingestion_failed", "api", {"url": body.url, "error": str(e)})
        raise HTTPException(400, str(e))
    db.update_investigation(inv, {"status": "active"})
    action = "duplicate_url_ignored" if result["duplicate"] else "url_ingested"
    db.add_audit(inv, action, "api", {"url": body.url, **result})
    return {"ok": True, **result}


@app.post("/api/investigations/{inv}/ingest-urls")
async def ingest_url_batch(inv: int, body: UrlBatch):
    await run_in_threadpool(load, inv)
    results = []
    saved = 0
    duplicates = 0
    errors = []
    for url in body.urls:
        try:
            article = await run_in_threadpool(core.ingest, url)
            result = await run_in_threadpool(save, inv, article)
            db.add_audit(inv, "duplicate_url_ignored" if result["duplicate"] else "url_ingested", "api", {
                "url": url,
                **result,
            })
            if result["saved"]:
                saved += 1
            elif result["duplicate"]:
                duplicates += 1
            results.append({"url": url, **result})
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            db.add_audit(inv, "url_ingestion_failed", "api", {"url": url, "error": message})
            errors.append({"url": url, "error": message})
            results.append({"url": url, "saved": False, "duplicate": False, "error": message})
    db.update_investigation(inv, {"status": "active" if saved or duplicates else "failed"})
    return {
        "saved": saved,
        "duplicates": duplicates,
        "errors": errors,
        "results": results,
    }


@app.get("/api/rss-feeds")
def rss_feeds():
    return db.list_rss_feeds()


@app.post("/api/rss-feeds")
def add_rss_feed(body: RssFeedCreate):
    try:
        core.check_public(body.url)
        return db.add_rss_feed(body.url, body.name)
    except Exception as exc:
        raise HTTPException(400, f"Invalid RSS/Atom feed URL: {exc}")


@app.patch("/api/rss-feeds/{feed_id}")
def update_rss_feed(feed_id: str, body: RssFeedUpdate):
    feed = db.set_rss_feed_enabled(feed_id, body.enabled)
    if not feed:
        raise HTTPException(404, "RSS feed not found")
    return feed


@app.get("/api/investigations/{inv}/sources")
def investigation_sources(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    return db.list_investigation_sources(inv)


@app.post("/api/investigations/{inv}/rss-feeds")
def add_investigation_rss_feed(inv: int, body: RssFeedCreate):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    try:
        core.check_public(body.url)
        return db.add_investigation_source(inv, "rss", body.url, body.name)
    except Exception as exc:
        raise HTTPException(400, f"Invalid RSS/Atom feed URL: {exc}")


@app.patch("/api/investigations/{inv}/sources/{source_id}")
def update_investigation_source(inv: int, source_id: str, body: RssFeedUpdate):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    feed = db.set_investigation_source_enabled(source_id, body.enabled)
    if not feed or feed["investigation_id"] != inv:
        raise HTTPException(404, "Investigation source not found")
    return feed

@app.post("/api/demo")
def demo():
    inv = create(InvestigationCreate(
        title="SYNTHETIC DEMO: North Lake water rumour",
        query="SYNTHETIC DEMO: city water rumour",
        notes="Synthetic demonstration records. Not live evidence.",
    ))["id"]
    t = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)
    for i, (site, tail) in enumerate([("daily", "on Monday"), ("herald", "this week"), ("wire", "on Monday morning")]):
        save(inv, dict(url=f"https://{site}.example/water", title=f"[SYNTHETIC] {site} report", synthetic=1,
            published=(t + timedelta(minutes=15 * i)).isoformat(), links=["https://source.example/post"],
            author=f"Synthetic Reporter {i + 1}",
            text=f"Residents claim the North Lake reservoir will be closed for 10 days {tail}. "
                 "Metro Water Board said no closure has been scheduled."))

    for index in range(1, 11):
        post_id = f"post-synthetic-{inv}-{index}"
        author_id = f"author-synthetic-{inv}-{index}"
        account_id = f"account-synthetic-{inv}-{index}"
        timestamp = (t + timedelta(minutes=index * 5)).isoformat()
        for entity_id, entity_type, name in (
            (author_id, "author", f"[DEMO AUTHOR] Synthetic Reporter {index}"),
            (account_id, "account", f"[DEMO ACCOUNT] synthetic_account_{index}"),
        ):
            db.q(
                "INSERT OR IGNORE INTO entities(id,entity_type,canonical_name,aliases,"
                "external_reference,created_at) VALUES(?,?,?,?,?,?)",
                (entity_id, entity_type, name, json.dumps([]),
                 None, timestamp),
            )
        evidence_id = f"ev-synthetic-post-{inv}-{index}"
        post_url = f"https://example.invalid/demo-post-{index}"
        db.q(
            "INSERT OR IGNORE INTO evidence(id,investigation_id,content_item_id,source_url,"
            "excerpt,locator,collected_at,content_hash,provenance,synthetic) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (evidence_id, inv, None, post_url,
             f"[DEMO DATA] Post {index}: North Lake reservoir closure claim", "synthetic_demo",
             timestamp, hashlib.sha256(post_id.encode()).hexdigest(),
             "clearly labelled demonstration data", 1),
        )
        article = q(
            "SELECT id, legacy_art_id FROM articles WHERE investigation_id=? ORDER BY id LIMIT 1",
            (inv,),
        )[0]
        claim_rows = q(
            "SELECT id FROM claims WHERE investigation_id=? AND claim_text LIKE ? "
            "ORDER BY id LIMIT 1",
            (inv, "%North Lake reservoir will be closed%"),
        )
        claim_id = claim_rows[0]["id"] if claim_rows else None
        post_text = (
            f"[DEMO DATA] Synthetic post {index}: Residents discuss the North Lake "
            "reservoir closure claim."
        )
        db.q(
            "INSERT OR IGNORE INTO social_posts("
            "id,investigation_id,author_id,account_id,claim_id,article_id,text,"
            "published_at,source_url,evidence_id,provenance,synthetic,created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                post_id, inv, author_id, account_id, claim_id, article["id"],
                post_text, timestamp, post_url, evidence_id,
                "Synthetic demonstration data; not a public account or real person",
                1, timestamp,
            ),
        )
        relationships = [
            (f"rel-{post_id}-author", author_id, account_id, "USES_ACCOUNT"),
            (f"rel-{post_id}-post", account_id, post_id, "POSTED"),
        ]
        if claim_id:
            relationships.append(
                (f"rel-{post_id}-claim", post_id, "claim:" + claim_id, "ASSERTS_CLAIM")
            )
        relationships.append(
            (f"rel-{post_id}-article", post_id, "article:" + str(article["id"]), "REFERENCES_ARTICLE")
        )
        for relationship_id, from_id, to_id, relationship_type in relationships:
            db.q(
                "INSERT OR IGNORE INTO relationships("
                "id,from_node_id,to_node_id,relationship_type,evidence_id,method,"
                "confidence,inferred,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    relationship_id, from_id, to_id, relationship_type, evidence_id,
                    "Synthetic demo record with explicit evidence provenance",
                    1.0, 0, timestamp,
                ),
            )
    return {"id": inv}


@app.get("/api/investigations/{inv}/articles")
def investigation_articles(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    return q(
        "SELECT * FROM articles WHERE investigation_id=? ORDER BY collected_at DESC, id",
        (inv,),
    )


@app.get("/api/investigations/{inv}/claims")
def investigation_claims(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    return q(
        "SELECT * FROM claims WHERE investigation_id=? ORDER BY created_at DESC",
        (inv,),
    )


@app.get("/api/investigations/{inv}/entities")
def investigation_entities(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    return q(
        """
        SELECT e.*, COUNT(m.id) AS mention_count
        FROM entities e
        LEFT JOIN entity_mentions m ON m.entity_id=e.id
        WHERE m.investigation_id=?
        GROUP BY e.id
        ORDER BY mention_count DESC, e.canonical_name
        """,
        (inv,),
    )


@app.get("/api/investigations/{inv}/relationships")
def investigation_relationships(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    evidence_ids = {
        row["id"]
        for row in q(
            "SELECT id FROM evidence WHERE investigation_id=?",
            (inv,),
        )
    }
    if not evidence_ids:
        return []
    placeholders = ",".join("?" for _ in evidence_ids)
    return q(
        f"SELECT * FROM relationships WHERE evidence_id IN ({placeholders}) "
        "ORDER BY created_at",
        tuple(evidence_ids),
    )


@app.get("/api/investigations/{inv}/graph")
def investigation_graph(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    arts = load(inv)
    graph = analysis(inv, arts)
    db.sync_derived_findings(inv, graph["findings"])
    return {
        "nodes": graph["nodes"],
        "edges": graph["edges"],
        "findings": graph["findings"],
        "communities": graph["communities"],
    }


@app.post("/api/claims/compare")
async def compare_claims(body: ClaimComparison):
    vectors = await run_in_threadpool(
        core.generate_embeddings,
        [body.left_claim, body.right_claim],
    )
    semantic_score = None
    if vectors:
        semantic_score = core.cosine_similarity(vectors[0], vectors[1])
    tfidf = core.similarity([body.left_claim, body.right_claim])
    tfidf_score = tfidf(0, 1)
    return core.classify_claim_pair(
        body.left_claim,
        body.right_claim,
        semantic_score,
        tfidf_score,
    )


@app.post("/api/investigations/{inv}/claims/embeddings")
async def generate_claim_embeddings(inv: int):
    return await run_in_threadpool(ensure_claim_embeddings, inv)


@app.post("/api/investigations/{inv}/claims/compare")
async def compare_stored_claims(inv: int, body: StoredClaimComparison):
    claim_ids = {body.left_claim_id, body.right_claim_id}
    await run_in_threadpool(ensure_claim_embeddings, inv, claim_ids)
    claims_by_id = {
        row["id"]: row
        for row in db.q(
            "SELECT id, claim_text FROM claims WHERE investigation_id=? AND id IN (?,?)",
            (inv, body.left_claim_id, body.right_claim_id),
        )
    }
    if any(claim_id not in claims_by_id for claim_id in claim_ids):
        raise HTTPException(404, "One or both claims were not found in this investigation")
    vectors = db.list_embeddings("claim", claim_ids, core.SEMANTIC_MODEL)
    semantic_score = None
    if body.left_claim_id in vectors and body.right_claim_id in vectors:
        semantic_score = core.cosine_similarity(
            vectors[body.left_claim_id], vectors[body.right_claim_id]
        )
    pair_similarity = core.similarity([
        claims_by_id[body.left_claim_id]["claim_text"],
        claims_by_id[body.right_claim_id]["claim_text"],
    ])
    tfidf_score = pair_similarity(0, 1)
    return {
        **core.classify_claim_pair(
            claims_by_id[body.left_claim_id]["claim_text"],
            claims_by_id[body.right_claim_id]["claim_text"],
            semantic_score,
            tfidf_score,
        ),
        "left_claim": claims_by_id[body.left_claim_id],
        "right_claim": claims_by_id[body.right_claim_id],
    }


@app.get("/api/investigations/{inv}/communities")
def investigation_communities(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    graph = analysis(inv)
    return {
        "algorithm": "networkx-louvain",
        "seed": 42,
        "communities": graph["communities"],
        "nodes": graph["nodes"],
        "edges": graph["edges"],
    }


@app.get("/api/investigations/{inv}/temporal-null-model")
def investigation_temporal_null_model(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    return core.temporal_null_model(load(inv))


@app.get("/api/investigations/{inv}/coordination-indicators")
def investigation_coordination_indicators(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    return core.coordination_indicators(load(inv))


@app.get("/api/investigations/{inv}/timeline")
def investigation_timeline(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    articles = load(inv)
    timeline = []
    for article in articles:
        timestamp = article.get("published_at") or article.get("published")
        metadata = article.get("metadata") or {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except (json.JSONDecodeError, TypeError):
                metadata = {}
        extracted_claims = [
            claim["claim_text"]
            for claim in db.q(
                """
                SELECT c.claim_text
                FROM claims c
                JOIN relationships r ON r.to_node_id='claim:' || c.id
                JOIN evidence e ON e.id=r.evidence_id
                WHERE c.investigation_id=? AND e.source_url=?
                ORDER BY c.created_at,c.id
                """,
                (inv, article["url"]),
            )
        ]
        timeline.append({
            "timestamp": timestamp,
            "article_id": article["id"],
            "title": article["title"],
            "url": article["url"],
            "publisher": metadata.get("publisher") or urlsplit(article["url"]).netloc,
            "claims": extracted_claims,
            "synthetic": bool(article.get("synthetic")),
            "source_type": "synthetic" if article.get("synthetic") else "public_source_record",
        })
    timeline.sort(key=lambda item: item["timestamp"] or "")
    return {
        "investigation_id": inv,
        "items": timeline,
        "dated_items": sum(bool(item["timestamp"]) for item in timeline),
        "undated_items": sum(not bool(item["timestamp"]) for item in timeline),
        "disclaimer": "Timestamps describe source records; they do not establish coordination or causality.",
    }


@app.get("/api/investigations/{inv}/social-posts")
def investigation_social_posts(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    return db.list_social_posts(inv)


@app.get("/api/evaluation/report")
def evaluation_report():
    from evaluation.evaluate_similarity import evaluate

    return evaluate()


@app.get("/api/semantic/status")
def semantic_status():
    return core.semantic_status()


@app.get("/api/investigations/{inv}/findings")
def investigation_findings(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    graph = analysis(inv, load(inv))
    db.sync_derived_findings(inv, graph["findings"])
    return q("SELECT * FROM findings WHERE investigation_id=? ORDER BY created_at DESC", (inv,))


@app.get("/api/evidence/{evidence_id}")
def get_evidence(evidence_id: str):
    evidence = q("SELECT * FROM evidence WHERE id=?", (evidence_id,))
    if not evidence:
        raise HTTPException(404, "Evidence not found")
    return evidence[0]


@app.get("/api/investigations/{inv}/audit")
def investigation_audit(inv: int):
    if not db.get_investigation(inv):
        raise HTTPException(404, "Investigation not found")
    return db.get_audit_history(inv)

@app.get("/api/investigations/{inv}/export", response_class=PlainTextResponse)
def export(inv: int):
    investigation = db.get_investigation(inv)
    if not investigation:
        raise HTTPException(404, "Investigation not found")
    arts = load(inv)
    r = analysis(inv, arts)
    db.sync_derived_findings(inv, r["findings"])
    semantic = core.semantic_status()
    temporal = core.temporal_null_model(arts)
    coordination = core.coordination_indicators(arts)
    claims = db.q(
        "SELECT id, claim_text, synthetic FROM claims WHERE investigation_id=? ORDER BY created_at, id",
        (inv,),
    )
    real_articles = sum(1 for article in arts if not article.get("synthetic"))
    synthetic_articles = sum(1 for article in arts if article.get("synthetic"))
    publishers = set()
    publisher_counts = {}
    for article in arts:
        metadata = article.get("metadata") or {}
        if isinstance(metadata, dict) and metadata.get("publisher"):
            publisher = str(metadata["publisher"])
            publishers.add(publisher)
            publisher_counts[publisher] = publisher_counts.get(publisher, 0) + 1
    entities = q(
        """
        SELECT e.canonical_name,e.entity_type,
               COUNT(DISTINCT m.claim_id) AS claim_mentions
        FROM entities e
        LEFT JOIN entity_mentions m ON m.entity_id=e.id
        WHERE m.investigation_id=?
        GROUP BY e.id,e.canonical_name,e.entity_type
        ORDER BY claim_mentions DESC,e.canonical_name
        """,
        (inv,),
    )
    audit = db.get_audit_history(inv)
    collection_audits = [
        item for item in audit
        if item["action"] == "collection_completed"
    ]

    lines = [
        f"# NEXORA report, investigation {inv}",
        f"Generated {now()}",
        "",
        "## Investigation overview",
        f"- Title: {investigation['title']}",
        f"- Query: {investigation['query']}",
        f"- Status: {investigation['status']}",
        f"- Date range: {investigation.get('date_from') or 'not specified'} to {investigation.get('date_to') or 'not specified'}",
        f"- Notes: {investigation.get('notes') or 'none'}",
        "",
        "## Collection statistics",
        f"- Collected article records: {len(arts)}",
        f"- Real public article records: {real_articles}",
        f"- Synthetic article records: {synthetic_articles}",
        f"- Publishers represented: {len(publishers)}",
        f"- Extracted claims: {len(claims)}",
        f"- Graph nodes: {len(r['nodes'])}",
        f"- Graph relationships: {len(r['edges'])}",
        f"- Structural Louvain communities: {len(r['communities'])}",
        f"- Evidence records: {len(db.q('SELECT id FROM evidence WHERE investigation_id=?', (inv,)))}",
        "",
        "## Data sources",
    ]
    lines += [f"- {publisher}" for publisher in sorted(publishers)]
    if not publishers:
        lines += ["- No publisher metadata was recorded."]
    if publisher_counts:
        lines += ["", "## Publisher distribution"]
        for publisher, count in sorted(publisher_counts.items(), key=lambda item: (-item[1], item[0])):
            lines += [f"- {publisher}: {count} article(s)"]
    lines += ["", "## Collection audit"]
    if collection_audits:
        latest_collection = collection_audits[0]
        lines += [f"- Latest collection audit: {latest_collection['created_at']}"]
        try:
            collection_details = json.loads(latest_collection["details"])
            lines += [
                f"- Saved: {collection_details.get('saved', 0)}",
                f"- Duplicates: {collection_details.get('duplicates', 0)}",
                f"- GDELT found: {(collection_details.get('source_results') or {}).get('gdelt', {}).get('found', 0)}",
                f"- RSS entries: {(collection_details.get('source_results') or {}).get('rss', {}).get('found', 0)}",
                f"- Errors: {collection_details.get('errors') or 'none'}",
            ]
        except (json.JSONDecodeError, TypeError):
            lines += ["- Collection audit details could not be decoded."]
    else:
        lines += ["- No collection completion audit is recorded."]

    lines += [
        "",
        "## AI and baseline analysis",
        "- Claim extraction: rule-based English extraction.",
        "- TF-IDF cosine: available baseline using stored claim text.",
        f"- Sentence Transformer model: {semantic['model']}",
        f"- Sentence Transformer availability: {'available' if semantic['available'] else 'unavailable'}",
    ]
    if not semantic["available"]:
        lines += [f"- Model status detail: {semantic['error']}"]
    lines += [
        "- Semantic similarity is a comparison signal, not proof of agreement, truth, or falsity.",
        "",
        "## Extracted claims",
    ]
    lines += [
        (
            f"- {claim['claim_text']}\n"
            f"  Claim ID: {claim['id']}\n"
            f"  Extraction: rule_sentence_with_cue, confidence 0.6\n"
            f"  Source relationships: "
            + ", ".join(
                [
                    relationship["source_url"]
                    for relationship in db.q(
                        """
                        SELECT e.source_url
                        FROM relationships r
                        JOIN evidence e ON e.id=r.evidence_id
                        WHERE r.relationship_type='CONTAINS_CLAIM'
                          AND r.to_node_id=?
                        ORDER BY e.source_url
                        """,
                        (f"claim:{claim['id']}",),
                    )
                ]
                or ["not recorded"]
            )
        )
        for claim in claims
    ]

    lines += [
        "",
        "## Community and temporal analysis",
        f"- Louvain algorithm: networkx-louvain; seed 42.",
        f"- Structural communities: {len(r['communities'])}.",
        "- Communities are structural graph clusters, not labels of coordination or wrongdoing.",
        f"- Dated articles: {temporal['dated_articles']}",
        f"- Undated articles: {temporal['undated_articles']}",
        f"- Linked article pairs: {temporal['related_article_pairs']}",
        f"- Observed clustering: {temporal['observed_clustering']}",
        f"- Exactly 1,000 timestamp shuffles: seed 42.",
        f"- Empirical p-value: {temporal['empirical_p_value']}",
        f"- Observed percentile: {temporal['observed_percentile']}%",
        "- Temporal alternative explanations: breaking news, shared sources, wire distribution, official announcements, topic, publisher and weekday effects.",
        "",
        "## Timeline",
    ]
    dated_articles = sorted(
        [
            article for article in arts
            if article.get("published_at") or article.get("published")
        ],
        key=lambda item: item.get("published_at") or item.get("published") or "",
    )
    for article in dated_articles:
        lines += [
            f"- {article.get('published_at') or article.get('published') or 'Timestamp unavailable'} | "
            f"{article['title']} | {article['url']} | "
            f"publisher: {(article.get('metadata') or {}).get('publisher') or 'not recorded'}"
        ]
    lines += [
        "",
        "## Cross-source coordination indicators",
        f"- Disclaimer: {coordination['disclaimer']}",
        f"- Repeated claim signals: {len(coordination['repeated_claims'])}",
        f"- Shared entity signals: {len(coordination['shared_entities'])}",
        f"- Publication-window signals: {len(coordination['publication_windows'])}",
    ]
    for signal in coordination["repeated_claims"]:
        lines += [
            f"- Repeated claim signal: {signal['claim']}",
            f"  Articles: {', '.join(str(value) for value in signal['article_ids'])}",
            f"  Sources: {', '.join(signal['source_urls'])}",
        ]
    for signal in coordination["shared_entities"]:
        lines += [
            f"- Shared entity: {signal['entity']}",
            f"  Articles: {', '.join(str(value) for value in signal['article_ids'])}",
            f"  Sources: {', '.join(signal['source_urls'])}",
        ]
    for signal in coordination["publication_windows"]:
        lines += [
            f"- Publication-window signal: {signal['anchor_timestamp']}",
            f"  Articles: {', '.join(str(value) for value in signal['article_ids'])}",
            f"  Sources: {', '.join(signal['source_urls'])}",
        ]
    lines += [
        "",
        "## Similarity findings",
    ]
    for f in r["findings"]:
        lines += [
            f"- {f['type']}: {f['detail']}",
            f"  Limits: {f['limits']}",
            f"  Sources: {', '.join(f['urls'])}",
        ]
    if not r["findings"]:
        lines += ["- No similarity or relationship findings were produced for the available records."]

    lines += [
        "",
        "## Entity analysis",
    ]
    if entities:
        for entity in entities:
            lines += [
                f"- {entity['canonical_name']} | type: {entity['entity_type']} | "
                f"associated claim mentions: {entity['claim_mentions']}"
            ]
    else:
        lines += ["- No entities were extracted for this investigation."]

    lines += [
        "",
        "## Communities",
    ]
    for community in r["communities"]:
        lines += [
            f"- Community {community['community']}: {community['size']} nodes; "
            f"{len(community['members'])} member identifiers."
        ]

    lines += [
        "",
        "## Evidence",
    ]
    lines += [f"- {a['title']} | {a['url']} | published {a['published'] or 'unknown'} | collected {a['collected']}" for a in arts]
    lines += [
        "",
        "## Limitations",
        "- Findings are investigative leads, not verdicts of truth or coordination.",
        "- Claim extraction is rule-based and may miss or misclassify claims.",
        "- Graph relationships do not establish truth, intent, misinformation or coordination.",
        "- Temporal null-model results do not control for all real-world confounders.",
    ]
    return "\n".join(lines)

app.mount("/", StaticFiles(directory=ROOT / "frontend", html=True))
