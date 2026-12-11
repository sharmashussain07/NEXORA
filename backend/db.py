import hashlib
import json
import sqlite3
import uuid
import re
import shutil
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .config import DB_PATH, RSS_FEEDS


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    con = sqlite3.connect(DB_PATH, timeout=5.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 5000")
    con.execute("PRAGMA journal_mode = WAL")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def _ensure_columns(con, table, columns):
    existing = {row["name"] for row in con.execute(f"PRAGMA table_info({table})")}
    for name, definition in columns.items():
        if name not in existing:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS inv(
                id INTEGER PRIMARY KEY,
                query TEXT,
                created TEXT
            );
            CREATE TABLE IF NOT EXISTS art(
                id INTEGER PRIMARY KEY,
                inv INT,
                url TEXT,
                title TEXT,
                text TEXT,
                published TEXT,
                collected TEXT,
                hash TEXT,
                links TEXT,
                synthetic INT,
                UNIQUE(inv,url)
            );

            CREATE TABLE IF NOT EXISTS sources(
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                domain TEXT NOT NULL,
                source_type TEXT NOT NULL DEFAULT 'unknown',
                base_url TEXT,
                access_policy TEXT,
                reliability_notes TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS articles(
                id TEXT PRIMARY KEY,
                investigation_id INTEGER NOT NULL,
                source_id TEXT,
                legacy_art_id INTEGER,
                canonical_url TEXT NOT NULL,
                title TEXT,
                text_excerpt TEXT,
                language TEXT,
                published_at TEXT,
                collected_at TEXT,
                content_hash TEXT,
                synthetic INTEGER NOT NULL DEFAULT 0,
                metadata TEXT,
                FOREIGN KEY(investigation_id) REFERENCES inv(id) ON DELETE CASCADE,
                FOREIGN KEY(source_id) REFERENCES sources(id),
                UNIQUE(investigation_id, canonical_url)
            );

            CREATE TABLE IF NOT EXISTS claims(
                id TEXT PRIMARY KEY,
                investigation_id INTEGER NOT NULL,
                claim_text TEXT NOT NULL,
                normalized_text TEXT,
                category TEXT,
                extraction_confidence REAL,
                context_excerpt TEXT,
                extractor TEXT,
                pipeline_version TEXT,
                synthetic INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY(investigation_id) REFERENCES inv(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS entities(
                id TEXT PRIMARY KEY,
                entity_type TEXT NOT NULL,
                canonical_name TEXT NOT NULL,
                aliases TEXT,
                external_reference TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS entity_mentions(
                id TEXT PRIMARY KEY,
                investigation_id INTEGER NOT NULL,
                entity_id TEXT NOT NULL,
                content_item_id TEXT,
                claim_id TEXT,
                text_span TEXT,
                start_offset INTEGER,
                end_offset INTEGER,
                extraction_confidence REAL,
                extractor TEXT,
                FOREIGN KEY(investigation_id) REFERENCES inv(id) ON DELETE CASCADE,
                FOREIGN KEY(entity_id) REFERENCES entities(id),
                FOREIGN KEY(content_item_id) REFERENCES articles(id),
                FOREIGN KEY(claim_id) REFERENCES claims(id)
            );

            CREATE TABLE IF NOT EXISTS relationships(
                id TEXT PRIMARY KEY,
                from_node_id TEXT NOT NULL,
                to_node_id TEXT NOT NULL,
                relationship_type TEXT NOT NULL,
                evidence_id TEXT,
                method TEXT,
                confidence REAL,
                inferred INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS evidence(
                id TEXT PRIMARY KEY,
                investigation_id INTEGER NOT NULL,
                content_item_id TEXT,
                source_url TEXT NOT NULL,
                excerpt TEXT,
                locator TEXT,
                collected_at TEXT NOT NULL,
                content_hash TEXT,
                provenance TEXT,
                synthetic INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(investigation_id) REFERENCES inv(id) ON DELETE CASCADE,
                FOREIGN KEY(content_item_id) REFERENCES articles(id)
            );

            CREATE TABLE IF NOT EXISTS findings(
                id TEXT PRIMARY KEY,
                investigation_id INTEGER NOT NULL,
                finding_type TEXT NOT NULL,
                description TEXT NOT NULL,
                indicator_score REAL,
                explanation TEXT,
                limitations TEXT,
                status TEXT NOT NULL DEFAULT 'open',
                evidence_ids TEXT,
                method TEXT,
                pipeline_version TEXT,
                synthetic INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(investigation_id) REFERENCES inv(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS audit_history(
                id TEXT PRIMARY KEY,
                investigation_id INTEGER,
                action TEXT NOT NULL,
                actor TEXT,
                details TEXT,
                pipeline_version TEXT,
                created_at TEXT NOT NULL,
                FOREIGN KEY(investigation_id) REFERENCES inv(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS embeddings(
                id TEXT PRIMARY KEY,
                object_type TEXT NOT NULL,
                object_id TEXT NOT NULL,
                model_name TEXT,
                vector_reference TEXT,
                pipeline_version TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(object_type, object_id)
            );

            CREATE TABLE IF NOT EXISTS rss_feeds(
                id TEXT PRIMARY KEY,
                url TEXT NOT NULL UNIQUE,
                name TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS investigation_sources(
                id TEXT PRIMARY KEY,
                investigation_id INTEGER NOT NULL,
                source_type TEXT NOT NULL,
                url TEXT NOT NULL,
                name TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(investigation_id) REFERENCES inv(id) ON DELETE CASCADE,
                UNIQUE(investigation_id, source_type, url)
            );

            CREATE TABLE IF NOT EXISTS collection_cache(
                cache_key TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                payload TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS social_posts(
                id TEXT PRIMARY KEY,
                investigation_id INTEGER NOT NULL,
                author_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                claim_id TEXT,
                article_id TEXT,
                text TEXT NOT NULL,
                published_at TEXT,
                source_url TEXT NOT NULL,
                evidence_id TEXT,
                provenance TEXT NOT NULL,
                synthetic INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY(investigation_id) REFERENCES inv(id) ON DELETE CASCADE,
                FOREIGN KEY(author_id) REFERENCES entities(id),
                FOREIGN KEY(account_id) REFERENCES entities(id),
                FOREIGN KEY(claim_id) REFERENCES claims(id),
                FOREIGN KEY(article_id) REFERENCES articles(id),
                FOREIGN KEY(evidence_id) REFERENCES evidence(id)
            );
            """
        )

        _ensure_columns(con, "inv", {
            "title": "TEXT",
            "seed_url": "TEXT",
            "date_from": "TEXT",
            "date_to": "TEXT",
            "status": "TEXT",
            "notes": "TEXT",
            "updated_at": "TEXT",
        })

        timestamp = now_iso()
        con.execute(
            """
            UPDATE inv
            SET title = COALESCE(title, query),
                status = COALESCE(status, 'draft'),
                updated_at = COALESCE(updated_at, created, ?)
            WHERE title IS NULL OR status IS NULL OR updated_at IS NULL
            """,
            (timestamp,),
        )

        migrate_existing_records(con)
        timestamp = now_iso()
        for feed_url in RSS_FEEDS:
            feed_id = "rss-" + hashlib.sha1(feed_url.encode()).hexdigest()[:16]
            con.execute(
                "INSERT OR IGNORE INTO rss_feeds(id,url,name,enabled,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (feed_id, feed_url, urlsplit(feed_url).netloc, 1, timestamp, timestamp),
            )


def migrate_existing_records(con):
    timestamp = now_iso()
    for row in con.execute("SELECT * FROM inv").fetchall():
        con.execute(
            "INSERT OR IGNORE INTO audit_history(id,investigation_id,action,actor,details,pipeline_version,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                "audit-migration-" + str(row["id"]),
                row["id"],
                "migration",
                "system",
                json.dumps({"message": "Investigation domain migration verified existing record"}),
                "phase1-v1",
                timestamp,
            ),
        )

    for row in con.execute("SELECT * FROM art").fetchall():
        parsed = urlsplit(row["url"] or "")
        domain = parsed.netloc.lower()
        if not domain:
            continue
        source_id = "src-" + hashlib.sha1(domain.encode()).hexdigest()[:16]
        con.execute(
            "INSERT OR IGNORE INTO sources(id,name,domain,source_type,base_url,access_policy,reliability_notes,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                source_id,
                domain,
                domain,
                "live" if not row["synthetic"] else "synthetic",
                parsed.scheme + "://" + domain if parsed.scheme else None,
                "public_url_ingestion",
                "Source metadata migrated from existing article record.",
                timestamp,
            ),
        )
        article_id = "art-" + hashlib.sha1(
            (str(row["inv"]) + "|" + (row["url"] or "")).encode()
        ).hexdigest()[:20]
        con.execute(
            """
            INSERT OR IGNORE INTO articles(
                id,investigation_id,source_id,legacy_art_id,canonical_url,title,text_excerpt,
                published_at,collected_at,content_hash,synthetic,metadata
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                article_id,
                row["inv"],
                source_id,
                row["id"],
                row["url"],
                row["title"],
                row["text"],
                row["published"],
                row["collected"],
                row["hash"],
                row["synthetic"],
                json.dumps({"links": json.loads(row["links"]) if row["links"] else []}),
            ),
        )

        article = con.execute(
            "SELECT id FROM articles WHERE investigation_id=? AND canonical_url=?",
            (row["inv"], row["url"]),
        ).fetchone()
        if article:
            evidence_id = "ev-" + hashlib.sha1(
                (str(row["inv"]) + "|" + (row["url"] or "")).encode()
            ).hexdigest()[:20]
            con.execute(
                "INSERT OR IGNORE INTO evidence("
                "id,investigation_id,content_item_id,source_url,excerpt,locator,collected_at,"
                "content_hash,provenance,synthetic"
                ") VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    evidence_id,
                    row["inv"],
                    article["id"],
                    row["url"],
                    (row["text"] or "")[:1000],
                    "stored_article_text",
                    row["collected"] or timestamp,
                    row["hash"],
                    "migrated from legacy art table",
                    row["synthetic"],
                ),
            )

        article_record = con.execute(
            "SELECT id FROM articles WHERE investigation_id=? AND canonical_url=?",
            (row["inv"], row["url"]),
        ).fetchone()
        if article_record:
            sync_extractions(
                con,
                row["inv"],
                article_record["id"],
                row["url"],
                row["title"] or "",
                row["text"] or "",
                row["collected"] or timestamp,
                row["synthetic"] or 0,
                evidence_id if "evidence_id" in locals() else None,
            )


def q(sql, args=()):
    with connect() as con:
        cur = con.execute(sql, args)
        if cur.description:
            return [dict(row) for row in cur.fetchall()]
        return cur.lastrowid


def canonical_url(url):
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    parts = urlsplit((url or "").strip())
    tracking = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
                "utm_id", "utm_source_platform", "fbclid", "gclid", "mc_cid", "mc_eid"}
    query = urlencode([
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in tracking
    ], doseq=True)
    path = parts.path.rstrip("/") or "/"
    netloc = parts.netloc.lower()
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ""))


def get_collection_cache(cache_key):
    rows = q(
        "SELECT payload FROM collection_cache WHERE cache_key=? AND expires_at>?",
        (cache_key, now_iso()),
    )
    if not rows:
        return None
    try:
        return json.loads(rows[0]["payload"])
    except json.JSONDecodeError:
        return None


def set_collection_cache(cache_key, source, payload, ttl_seconds):
    timestamp = now_iso()
    expires = datetime.now(timezone.utc).timestamp() + max(1, ttl_seconds)
    expires_at = datetime.fromtimestamp(expires, timezone.utc).isoformat(timespec="seconds")
    q(
        """
        INSERT OR REPLACE INTO collection_cache(cache_key,source,payload,expires_at,created_at)
        VALUES(?,?,?,?,?)
        """,
        (cache_key, source, json.dumps(payload), expires_at, timestamp),
    )


def save_collected_article(investigation_id, article):
    canonical = canonical_url(article.get("canonical_url") or article["url"])
    original_url = article.get("original_url") or article["url"]
    text = (article.get("text_excerpt") or article.get("text") or "").strip()
    if not canonical or not text:
        return {"saved": False, "duplicate": False, "reason": "Missing canonical URL or article text"}

    content_hash = article.get("content_hash") or hashlib.sha256(text.encode("utf-8")).hexdigest()
    with connect() as con:
        if con.execute(
            "SELECT 1 FROM articles WHERE investigation_id=? AND canonical_url=?",
            (investigation_id, canonical),
        ).fetchone():
            return {"saved": False, "duplicate": True, "reason": "Duplicate canonical URL"}
        if con.execute(
            "SELECT 1 FROM articles WHERE investigation_id=? AND content_hash=?",
            (investigation_id, content_hash),
        ).fetchone():
            return {"saved": False, "duplicate": True, "reason": "Duplicate content hash"}

    collected_at = article.get("collected_at") or now_iso()
    published_at = article.get("published_at")
    publisher = article.get("publisher") or urlsplit(canonical).netloc.lower()
    domain = urlsplit(canonical).netloc.lower()
    source_id = "src-" + hashlib.sha1(domain.encode()).hexdigest()[:16]
    source_type = "synthetic" if article.get("synthetic") else (article.get("source_type") or "public")
    q(
        "INSERT OR IGNORE INTO sources(id,name,domain,source_type,base_url,access_policy,reliability_notes,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (
            source_id,
            publisher,
            domain,
            source_type,
            (urlsplit(canonical).scheme + "://" + domain) if domain else None,
            "public_source_collection",
            "Publisher metadata recorded by a permitted public collector.",
            now_iso(),
        ),
    )

    art_hash = hashlib.sha1((str(investigation_id) + "|" + canonical).encode()).hexdigest()[:20]
    article_id = "art-" + art_hash
    author = article.get("author") or article.get("byline")
    if isinstance(author, (list, tuple)):
        author = ", ".join(str(item).strip() for item in author if str(item).strip())
    if article.get("synthetic") and author and not str(author).startswith("[DEMO AUTHOR]"):
        author = f"[DEMO AUTHOR] {author}"
    metadata = {
        "original_url": original_url,
        "publisher": publisher,
        "source": article.get("source") or source_type,
        "language": article.get("language"),
        "links": article.get("links") or [],
        "author": author,
        "account_url": article.get("account_url"),
    }
    with connect() as con:
        con.execute(
            """
            INSERT OR IGNORE INTO art(
                inv,url,title,text,published,collected,hash,links,synthetic
            ) VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (
                investigation_id,
                canonical,
                article.get("title") or "",
                text,
                published_at,
                collected_at,
                content_hash,
                json.dumps(article.get("links") or []),
                1 if article.get("synthetic") else 0,
            ),
        )
        legacy = con.execute(
            "SELECT id FROM art WHERE inv=? AND url=?",
            (investigation_id, canonical),
        ).fetchone()
        con.execute(
            """
            INSERT OR IGNORE INTO articles(
                id,investigation_id,source_id,legacy_art_id,canonical_url,title,text_excerpt,
                language,published_at,collected_at,content_hash,synthetic,metadata
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                article_id,
                investigation_id,
                source_id,
                legacy["id"] if legacy else None,
                canonical,
                article.get("title") or "",
                text,
                article.get("language"),
                published_at,
                collected_at,
                content_hash,
                1 if article.get("synthetic") else 0,
                json.dumps(metadata),
            ),
        )
        sync_extractions(
            con,
            investigation_id,
            article_id,
            canonical,
            article.get("title") or "",
            text,
            collected_at,
            1 if article.get("synthetic") else 0,
            author=metadata["author"],
            account_url=metadata["account_url"],
        )
    return {"saved": True, "duplicate": False, "article_id": article_id,
            "canonical_url": canonical, "content_hash": content_hash}


def backup_database(destination=None):
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if destination is None:
        backup_dir = DB_PATH.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        destination = backup_dir / f"vyron_{timestamp}.db"
    else:
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DB_PATH, destination)
    return str(destination)


def get_investigation(investigation_id):
    rows = q("SELECT * FROM inv WHERE id=?", (investigation_id,))
    return rows[0] if rows else None


def create_investigation(data):
    timestamp = now_iso()
    title = data.get("title") or data["query"]
    investigation_id = q(
        """
        INSERT INTO inv(query,created,title,seed_url,date_from,date_to,status,notes,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?)
        """,
        (
            data["query"],
            timestamp,
            title,
            data.get("seed_url"),
            data.get("date_from"),
            data.get("date_to"),
            "draft",
            data.get("notes"),
            timestamp,
        ),
    )
    add_audit(investigation_id, "created", "api", {
        "title": title,
        "query": data["query"],
    })
    return get_investigation(investigation_id)


def update_investigation(investigation_id, changes):
    clean = {key: value for key, value in changes.items() if value is not None}
    if not clean:
        return get_investigation(investigation_id)
    clean["updated_at"] = now_iso()
    columns = ", ".join(f"{key}=?" for key in clean)
    q(f"UPDATE inv SET {columns} WHERE id=?", (*clean.values(), investigation_id))
    add_audit(investigation_id, "updated", "api", clean)
    return get_investigation(investigation_id)


def list_investigations():
    return q("SELECT * FROM inv ORDER BY id DESC")


def add_audit(investigation_id, action, actor="api", details=None):
    audit_id = "audit-" + uuid.uuid4().hex
    q(
        "INSERT INTO audit_history(id,investigation_id,action,actor,details,pipeline_version,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (
            audit_id,
            investigation_id,
            action,
            actor,
            json.dumps(details or {}),
            "phase1-v1",
            now_iso(),
        ),
    )
    return audit_id


def get_audit_history(investigation_id):
    return q(
        "SELECT * FROM audit_history WHERE investigation_id=? ORDER BY created_at DESC, rowid DESC",
        (investigation_id,),
    )


def sync_derived_findings(investigation_id, findings):
    for index, finding in enumerate(findings):
        evidence_ids = []
        for url in finding.get("urls") or []:
            evidence = q(
                "SELECT id FROM evidence WHERE investigation_id=? AND source_url=? LIMIT 1",
                (investigation_id, url),
            )
            if evidence:
                evidence_ids.append(evidence[0]["id"])
        descriptor = (
            f"{finding.get('type')}|{finding.get('detail')}|"
            f"{json.dumps(finding.get('article_ids') or [])}"
        )
        finding_id = "finding-" + hashlib.sha1(
            (str(investigation_id) + "|" + descriptor).encode("utf-8")
        ).hexdigest()[:20]
        q(
            """
            INSERT OR REPLACE INTO findings(
                id,investigation_id,finding_type,description,indicator_score,
                explanation,limitations,status,evidence_ids,method,pipeline_version,
                synthetic,created_at,updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                finding_id,
                investigation_id,
                finding.get("type") or "Derived finding",
                finding.get("detail") or "",
                None,
                (
                    "Classification: "
                    f"{finding.get('finding_class') or 'interpretation'}; "
                    f"Evidence status: {finding.get('evidence_status') or 'unverified'}"
                ),
                finding.get("limits") or "",
                "open",
                json.dumps(evidence_ids),
                "Derived from actual graph and analysis records",
                "phase1-v1",
                0,
                now_iso(),
                now_iso(),
            ),
        )


def list_rss_feeds():
    return q("SELECT * FROM rss_feeds ORDER BY created_at")


def add_rss_feed(feed_url, name=None):
    canonical = canonical_url(feed_url)
    feed_id = "rss-" + hashlib.sha1(canonical.encode()).hexdigest()[:16]
    timestamp = now_iso()
    q(
        "INSERT OR IGNORE INTO rss_feeds(id,url,name,enabled,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?)",
        (feed_id, canonical, name or urlsplit(canonical).netloc, 1, timestamp, timestamp),
    )
    return q("SELECT * FROM rss_feeds WHERE id=?", (feed_id,))[0]


def get_embedding(object_type, object_id, model_name):
    rows = q(
        "SELECT * FROM embeddings WHERE object_type=? AND object_id=? AND model_name=?",
        (object_type, object_id, model_name),
    )
    if not rows:
        return None
    try:
        return json.loads(rows[0]["vector_reference"])
    except (json.JSONDecodeError, TypeError):
        return None


def list_embeddings(object_type, object_ids, model_name):
    object_ids = list(object_ids)
    if not object_ids:
        return {}
    placeholders = ",".join("?" for _ in object_ids)
    rows = q(
        f"SELECT object_id, vector_reference FROM embeddings "
        f"WHERE object_type=? AND model_name=? AND object_id IN ({placeholders})",
        (object_type, model_name, *object_ids),
    )
    vectors = {}
    for row in rows:
        try:
            vectors[row["object_id"]] = json.loads(row["vector_reference"])
        except (json.JSONDecodeError, TypeError):
            continue
    return vectors


def save_embedding(object_type, object_id, model_name, vector, pipeline_version="phase2-v1"):
    embedding_id = "emb-" + hashlib.sha1(
        (object_type + "|" + object_id + "|" + model_name).encode()
    ).hexdigest()[:20]
    q(
        "INSERT OR REPLACE INTO embeddings("
        "id,object_type,object_id,model_name,vector_reference,pipeline_version,created_at"
        ") VALUES(?,?,?,?,?,?,?)",
        (
            embedding_id,
            object_type,
            object_id,
            model_name,
            json.dumps(vector),
            pipeline_version,
            now_iso(),
        ),
    )
    return embedding_id


def list_social_posts(investigation_id):
    return q(
        """
        SELECT sp.*, author.canonical_name AS author_name,
               account.canonical_name AS account_name,
               article.legacy_art_id AS article_legacy_id
        FROM social_posts sp
        JOIN entities author ON author.id=sp.author_id
        JOIN entities account ON account.id=sp.account_id
        LEFT JOIN articles article ON article.id=sp.article_id
        WHERE sp.investigation_id=?
        ORDER BY sp.published_at, sp.id
        """,
        (investigation_id,),
    )


def add_investigation_source(investigation_id, source_type, url, name=None):
    canonical = canonical_url(url)
    source_id = "source-" + hashlib.sha1(
        (str(investigation_id) + "|" + source_type + "|" + canonical).encode()
    ).hexdigest()[:20]
    timestamp = now_iso()
    q(
        "INSERT OR REPLACE INTO investigation_sources("
        "id,investigation_id,source_type,url,name,enabled,created_at,updated_at"
        ") VALUES(?,?,?,?,?,?,?,?)",
        (
            source_id,
            investigation_id,
            source_type,
            canonical,
            name,
            1,
            timestamp,
            timestamp,
        ),
    )
    return q(
        "SELECT * FROM investigation_sources WHERE id=?",
        (source_id,),
    )[0]


def list_investigation_sources(investigation_id, source_type=None):
    if source_type:
        return q(
            "SELECT * FROM investigation_sources "
            "WHERE investigation_id=? AND source_type=? ORDER BY created_at",
            (investigation_id, source_type),
        )
    return q(
        "SELECT * FROM investigation_sources "
        "WHERE investigation_id=? ORDER BY created_at",
        (investigation_id,),
    )


def set_investigation_source_enabled(source_id, enabled):
    q(
        "UPDATE investigation_sources SET enabled=?,updated_at=? WHERE id=?",
        (1 if enabled else 0, now_iso(), source_id),
    )
    rows = q("SELECT * FROM investigation_sources WHERE id=?", (source_id,))
    return rows[0] if rows else None


def set_rss_feed_enabled(feed_id, enabled):
    q(
        "UPDATE rss_feeds SET enabled=?, updated_at=? WHERE id=?",
        (1 if enabled else 0, now_iso(), feed_id),
    )
    rows = q("SELECT * FROM rss_feeds WHERE id=?", (feed_id,))
    return rows[0] if rows else None


CLAIM_CUE = re.compile(
    r"\b(said|says|claim\w*|report\w*|announc\w*|confirm\w*|will|causes?|according)\b|\d",
    re.IGNORECASE,
)
NAME_PATTERN = re.compile(r"\b(?:[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+)+|[A-Z]{3,})\b")


def sync_extractions(con, investigation_id, article_id, source_url, title, text,
                     collected_at, synthetic, existing_evidence_id=None,
                     author=None, account_url=None):
    timestamp = now_iso()
    source_evidence_id = existing_evidence_id
    if not source_evidence_id:
        source_evidence_id = "ev-" + hashlib.sha1(
            (str(investigation_id) + "|" + source_url).encode()
        ).hexdigest()[:20]
        con.execute(
            "INSERT OR IGNORE INTO evidence("
            "id,investigation_id,content_item_id,source_url,excerpt,locator,collected_at,"
            "content_hash,provenance,synthetic"
            ") VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                source_evidence_id,
                investigation_id,
                article_id,
                source_url,
                text[:1000],
                "stored_article_text",
                collected_at or timestamp,
                hashlib.sha256(text.encode()).hexdigest(),
                "deterministic article ingestion",
                synthetic,
            ),
        )

    if author:
        author_id = "author-" + hashlib.sha1(str(author).lower().encode()).hexdigest()[:12]
        con.execute(
            "INSERT OR IGNORE INTO entities("
            "id,entity_type,canonical_name,aliases,external_reference,created_at"
            ") VALUES(?,?,?,?,?,?)",
            (author_id, "author", str(author), json.dumps([]), None, timestamp),
        )
        author_relationship_id = "rel-" + hashlib.sha1(
            ("AUTHORS|" + author_id + "|" + article_id).encode()
        ).hexdigest()[:20]
        con.execute(
            "INSERT OR IGNORE INTO relationships("
            "id,from_node_id,to_node_id,relationship_type,evidence_id,method,"
            "confidence,inferred,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                author_relationship_id,
                "author:" + author_id,
                "article:" + article_id,
                "AUTHORS",
                source_evidence_id,
                "Article byline metadata",
                1.0,
                0,
                timestamp,
            ),
        )
        if account_url:
            account_id = "account-" + hashlib.sha1(str(account_url).encode()).hexdigest()[:12]
            con.execute(
                "INSERT OR IGNORE INTO entities("
                "id,entity_type,canonical_name,aliases,external_reference,created_at"
                ") VALUES(?,?,?,?,?,?)",
                (account_id, "account", str(account_url), json.dumps([]),
                 str(account_url), timestamp),
            )
            account_relationship_id = "rel-" + hashlib.sha1(
                ("IDENTIFIED_AS|" + account_id + "|" + author_id).encode()
            ).hexdigest()[:20]
            con.execute(
                "INSERT OR IGNORE INTO relationships("
                "id,from_node_id,to_node_id,relationship_type,evidence_id,method,"
                "confidence,inferred,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    account_relationship_id,
                    "account:" + account_id,
                    "author:" + author_id,
                    "IDENTIFIED_AS",
                    source_evidence_id,
                    "Explicit public account URL in article author metadata",
                    1.0,
                    0,
                    timestamp,
                ),
            )

    publish_relationship_id = "rel-" + hashlib.sha1(
        ("PUBLISHED_ON|" + article_id).encode()
    ).hexdigest()[:20]
    con.execute(
        "INSERT OR IGNORE INTO relationships("
        "id,from_node_id,to_node_id,relationship_type,evidence_id,method,"
        "confidence,inferred,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?)",
        (
            publish_relationship_id,
            "article:" + article_id,
            "website:" + (urlsplit(source_url).netloc or "unknown"),
            "PUBLISHED_ON",
            source_evidence_id,
            "Article canonical URL host",
            1.0,
            0,
            timestamp,
        ),
    )

    sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", text)
        if 40 <= len(sentence.strip()) <= 300 and CLAIM_CUE.search(sentence)
    ]
    for sentence in sentences[:8]:
        claim_id = "claim-" + hashlib.sha1(
            (str(investigation_id) + "|" + sentence).encode()
        ).hexdigest()[:20]
        normalized = re.sub(r"\s+", " ", sentence.lower()).strip()
        con.execute(
            "INSERT OR IGNORE INTO claims("
            "id,investigation_id,claim_text,normalized_text,category,"
            "extraction_confidence,context_excerpt,extractor,pipeline_version,synthetic,created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                claim_id,
                investigation_id,
                sentence,
                normalized,
                "unclassified",
                0.6,
                sentence,
                "rule_sentence_with_cue",
                "phase1-v1",
                synthetic,
                timestamp,
            ),
        )
        relationship_id = "rel-" + hashlib.sha1(
            ("CONTAINS_CLAIM|" + article_id + "|" + claim_id).encode()
        ).hexdigest()[:20]
        con.execute(
            "INSERT OR IGNORE INTO relationships("
            "id,from_node_id,to_node_id,relationship_type,evidence_id,method,"
            "confidence,inferred,created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?)",
            (
                relationship_id,
                "article:" + article_id,
                "claim:" + claim_id,
                "CONTAINS_CLAIM",
                source_evidence_id,
                "Deterministic sentence rule",
                0.6,
                0,
                timestamp,
            ),
        )

    for name in re.findall(NAME_PATTERN, text)[:30]:
        name = name.strip()
        if not name:
            continue
        entity_id = "entity-" + hashlib.sha1(name.lower().encode()).hexdigest()[:20]
        con.execute(
            "INSERT OR IGNORE INTO entities("
            "id,entity_type,canonical_name,aliases,external_reference,created_at"
            ") VALUES(?,?,?,?,?,?)",
            (
                entity_id,
                "organization" if name.isupper() and len(name) >= 3 else "person_or_organization",
                name,
                json.dumps([]),
                None,
                timestamp,
            ),
        )
        start = text.find(name)
        mention_id = "mention-" + hashlib.sha1(
            (article_id + "|" + entity_id + "|" + str(start)).encode()
        ).hexdigest()[:20]
        con.execute(
            "INSERT OR IGNORE INTO entity_mentions("
            "id,investigation_id,entity_id,content_item_id,claim_id,text_span,"
            "start_offset,end_offset,extraction_confidence,extractor"
            ") VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                mention_id,
                investigation_id,
                entity_id,
                article_id,
                None,
                name,
                start,
                start + len(name),
                0.5,
                "capitalized_name_rule",
            ),
        )
        relationship_id = "rel-" + hashlib.sha1(
            ("MENTIONS_ENTITY|" + article_id + "|" + entity_id).encode()
        ).hexdigest()[:20]
        con.execute(
            "INSERT OR IGNORE INTO relationships("
            "id,from_node_id,to_node_id,relationship_type,evidence_id,method,"
            "confidence,inferred,created_at"
            ") VALUES(?,?,?,?,?,?,?,?,?)",
            (
                relationship_id,
                "article:" + article_id,
                "entity:" + entity_id,
                "MENTIONS_ENTITY",
                source_evidence_id,
                "Capitalized-name extraction rule",
                0.5,
                0,
                timestamp,
            ),
        )


def sync_article_from_legacy(investigation_id, legacy_art_id, article, collected_at, content_hash):
    with connect() as con:
        parsed = urlsplit(article["url"])
        domain = parsed.netloc.lower()
        source_id = "src-" + hashlib.sha1(domain.encode()).hexdigest()[:16]
        con.execute(
            "INSERT OR IGNORE INTO sources(id,name,domain,source_type,base_url,access_policy,reliability_notes,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                source_id,
                domain,
                domain,
                "synthetic" if article["synthetic"] else "live",
                parsed.scheme + "://" + domain if parsed.scheme else None,
                "public_url_ingestion",
                "Source metadata recorded during URL or discovery ingestion.",
                now_iso(),
            ),
        )
        article_id = "art-" + hashlib.sha1(
            (str(investigation_id) + "|" + article["url"]).encode()
        ).hexdigest()[:20]
        con.execute(
            """
            INSERT OR IGNORE INTO articles(
                id,investigation_id,source_id,legacy_art_id,canonical_url,title,text_excerpt,
                published_at,collected_at,content_hash,synthetic,metadata
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                article_id,
                investigation_id,
                source_id,
                legacy_art_id,
                article["url"],
                article["title"],
                article["text"],
                article["published"],
                collected_at,
                content_hash,
                article["synthetic"],
                json.dumps({"links": article["links"]}),
            ),
        )
        sync_extractions(
            con,
            investigation_id,
            article_id,
            article["url"],
            article["title"],
            article["text"],
            collected_at,
            article["synthetic"],
        )
