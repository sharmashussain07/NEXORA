import hashlib, ipaddress, json, math, re, socket
from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode
from urllib.robotparser import RobotFileParser
import httpx
import threading
import networkx as nx
import numpy as np
import random

UA = "NexoraBot/0.1 (research prototype)"
THRESHOLD = 0.45
TFIDF_OPPOSITION_THRESHOLD = 0.10
TFIDF_SIMILARITY_THRESHOLD = 0.45
SEMANTIC_THRESHOLD = 0.72
SEMANTIC_OPPOSITION_THRESHOLD = 0.45
SEMANTIC_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
_semantic_model = None
_semantic_lock = threading.Lock()
_semantic_error = None

OPPOSING_TERMS = (
    ("closed", "open"), ("safe", "unsafe"), ("true", "false"),
    ("confirmed", "denied"), ("will", "will not"), ("scheduled", "cancelled"),
    ("allowed", "banned"), ("present", "absent"), ("increase", "decrease"),
)
NEGATION_RE = re.compile(r"\b(?:not|never|no|neither|nor|denied|rejects?|opposes?|cancelled|false|untrue)\b", re.I)

def preprocess_claim(text):
    text = re.sub(r"\s+", " ", str(text or "").strip())
    return re.sub(r"[^\w\s'%-]", "", text).lower()

def canonical(url):
    p = urlsplit(url.strip())
    tracking = {"fbclid", "gclid", "utm_source", "utm_medium", "utm_campaign",
                "utm_term", "utm_content", "utm_id", "utm_source_platform", "mc_cid", "mc_eid"}
    q = urlencode([
        (k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
        if k.lower() not in tracking
    ], doseq=True)
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/") or "/", q, ""))

def check_public(url):
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username:
        raise ValueError("Only public http(s) URLs are allowed")
    for info in socket.getaddrinfo(p.hostname, p.port or 443):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("Private or local addresses are blocked")

def get(url):
    for _ in range(5):
        check_public(url)
        timeout = httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=5.0)
        with httpx.stream(
            "GET",
            url,
            headers={"User-Agent": UA},
            timeout=timeout,
            follow_redirects=True,
        ) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers["location"]); continue
            r.raise_for_status()
            content_type = (r.headers.get("content-type") or "").lower()
            if content_type and "text/html" not in content_type and "text/plain" not in content_type:
                raise ValueError("Unsupported article content type")
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > 2_000_000: raise ValueError("Page is too large")
            return url, body.decode(r.encoding or "utf-8", "replace")
    raise ValueError("Too many redirects")

def allowed(url):
    robots = RobotFileParser()
    try:
        robots.parse(get(urljoin(url, "/robots.txt"))[1].splitlines())
    except httpx.HTTPStatusError as e:
        return e.response.status_code in (404, 410)
    return robots.can_fetch(UA, url)

class Page(HTMLParser):
    def __init__(self, base):
        super().__init__()
        self.base, self.title, self.published = base, "", None
        self.publisher, self.description, self.author = None, None, None
        self.account_url = None
        self.parts, self.links, self.p, self.t = [], [], 0, False
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "p": self.p = 1
        elif tag == "title": self.t = True
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            content = (a.get("content") or "").strip()
            if key in ("article:published_time", "date", "pubdate", "publishdate"):
                self.published = self.published or content
            elif key in ("og:site_name", "application-name"):
                self.publisher = self.publisher or content
            elif key in ("author", "article:author"):
                if content.startswith(("http://", "https://")):
                    self.account_url = self.account_url or canonical(content)
                else:
                    self.author = self.author or content
            elif key in ("description", "og:description"):
                self.description = self.description or content
        elif tag == "link" and "author" in (a.get("rel") or "").lower().split():
            href = urljoin(self.base, a.get("href") or "")
            if href.startswith(("http://", "https://")):
                self.account_url = self.account_url or canonical(href)
        elif tag == "a" and self.p and a.get("href"):
            u = urljoin(self.base, a["href"])
            if u.startswith("http") and urlsplit(u).netloc != urlsplit(self.base).netloc:
                self.links.append(canonical(u))
    def handle_endtag(self, tag):
        if tag == "p": self.p = 0; self.parts.append("\n")
        elif tag == "title": self.t = False
    def handle_data(self, d):
        if self.t: self.title += d
        elif self.p: self.parts.append(d)

def ingest(url):
    url = canonical(url)
    if not allowed(url): raise ValueError("robots.txt does not permit fetching this page")
    final, html = get(url)
    page = Page(final); page.feed(html)
    text = "".join(page.parts).strip()[:20000]
    if len(text) < 100: raise ValueError("No readable article text found")
    return dict(
        url=canonical(final),
        original_url=url,
        canonical_url=canonical(final),
        title=page.title.strip()[:200],
        text=text,
        text_excerpt=text,
        published=page.published,
        published_at=page.published,
        publisher=page.publisher or urlsplit(canonical(final)).netloc,
        author=page.author,
        account_url=page.account_url,
        links=page.links[:50],
        synthetic=0,
        source_type="url",
    )

def discover(query, limit=8):
    r = httpx.get("https://api.gdeltproject.org/api/v2/doc/doc", timeout=20,
                  params={"query": query, "mode": "ArtList", "format": "json", "maxrecords": limit})
    r.raise_for_status()
    return [a["url"] for a in r.json().get("articles", [])]

def get_semantic_model():
    global _semantic_model, _semantic_error
    if _semantic_model is not None:
        return _semantic_model
    with _semantic_lock:
        if _semantic_model is not None:
            return _semantic_model
        try:
            from sentence_transformers import SentenceTransformer
            _semantic_model = SentenceTransformer(SEMANTIC_MODEL)
        except Exception as exc:
            _semantic_error = f"{type(exc).__name__}: {exc}"
            _semantic_model = False
    return _semantic_model

def semantic_status():
    model_loaded = _semantic_model if _semantic_model not in (None, False) else None
    loaded = model_loaded is not None
    available = loaded
    if not loaded and _semantic_error:
        available = False
    return {
        "model": SEMANTIC_MODEL,
        "available": available,
        "loaded": loaded,
        "load_on_demand": True,
        "error": None if loaded else _semantic_error,
        "tfidf_threshold": TFIDF_SIMILARITY_THRESHOLD,
        "tfidf_opposition_threshold": TFIDF_OPPOSITION_THRESHOLD,
        "semantic_threshold": SEMANTIC_THRESHOLD,
        "semantic_opposition_threshold": SEMANTIC_OPPOSITION_THRESHOLD,
    }

def generate_embeddings(texts):
    global _semantic_error
    texts = [preprocess_claim(text) for text in texts]
    if not texts:
        return []
    model = get_semantic_model()
    if not model:
        return None
    try:
        vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        return [vector.tolist() if hasattr(vector, "tolist") else list(vector) for vector in vectors]
    except Exception as exc:
        _semantic_error = f"{type(exc).__name__}: {exc}"
        return None

def cosine_similarity(a, b):
    if np is not None:
        va, vb = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        denominator = float(np.linalg.norm(va) * np.linalg.norm(vb))
        return 0.0 if denominator == 0 else float(np.dot(va, vb) / denominator)
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1
    nb = math.sqrt(sum(y * y for y in b)) or 1
    return dot / (na * nb)

def classify_claim_pair(left, right, semantic_score=None, tfidf_score=None):
    normalized_left = preprocess_claim(left)
    normalized_right = preprocess_claim(right)
    if normalized_left == normalized_right:
        return {
            "relation": "same",
            "semantic_similarity": (
                None if semantic_score is None else round(float(semantic_score), 4)
            ),
            "tfidf_similarity": None if tfidf_score is None else round(float(tfidf_score), 4),
            "opposition_markers": False,
            "model_available": semantic_score is not None,
        }
    left_negated = bool(NEGATION_RE.search(left))
    right_negated = bool(NEGATION_RE.search(right))
    opposition_markers = left_negated != right_negated
    left_terms = set(re.findall(r"[a-z0-9]+", normalized_left))
    right_terms = set(re.findall(r"[a-z0-9]+", normalized_right))
    explicit_contradiction = False
    for positive, negative in OPPOSING_TERMS:
        positive_terms = set(positive.split())
        negative_terms = set(negative.split())
        if ((positive_terms.issubset(left_terms) and negative_terms.issubset(right_terms))
                or (negative_terms.issubset(left_terms) and positive_terms.issubset(right_terms))):
            opposition_markers = True
            explicit_contradiction = True
            break
    content_overlap = (left_terms & right_terms) - {
        "a", "an", "the", "is", "are", "was", "were", "be", "been",
        "will", "not", "no", "never", "this", "that", "for", "to", "of",
    }
    if opposition_markers and (
        (semantic_score is not None and semantic_score >= SEMANTIC_OPPOSITION_THRESHOLD)
        or (tfidf_score is not None and tfidf_score >= TFIDF_OPPOSITION_THRESHOLD)
        or content_overlap
        or explicit_contradiction
    ):
        relation = "opposing"
    elif semantic_score is not None:
        if semantic_score >= 0.90:
            relation = "same"
        elif semantic_score >= SEMANTIC_THRESHOLD:
            relation = "paraphrase"
        elif semantic_score >= 0.58:
            relation = "similar"
        else:
            relation = "unrelated"
    elif tfidf_score is not None and tfidf_score >= TFIDF_SIMILARITY_THRESHOLD:
        relation = "similar"
    else:
        relation = "undetermined"
    return {
        "relation": relation,
        "semantic_similarity": None if semantic_score is None else round(float(semantic_score), 4),
        "tfidf_similarity": None if tfidf_score is None else round(float(tfidf_score), 4),
        "opposition_markers": opposition_markers,
        "model_available": semantic_score is not None,
    }

def coordination_indicators(articles):
    claim_groups = {}
    for article in articles:
        for claim in claims(article.get("text", "")):
            normalized = preprocess_claim(claim)
            if len(normalized) < 20:
                continue
            claim_groups.setdefault(normalized, []).append(article)

    repeated_claims = []
    for claim_text, linked_articles in claim_groups.items():
        distinct_articles = {article["id"]: article for article in linked_articles}
        if len(distinct_articles) < 2:
            continue
        repeated_claims.append({
            "claim": claim_text,
            "article_ids": sorted(distinct_articles),
            "source_urls": sorted({article["url"] for article in distinct_articles.values()}),
            "publishers": sorted({
                str((article.get("metadata") or {}).get("publisher") or "")
                for article in distinct_articles.values()
                if (article.get("metadata") or {}).get("publisher")
            }),
            "signal": "Repeated cross-source claim",
            "interpretation": "Investigative signal only; repetition does not establish coordination.",
        })

    publishers = {}
    for article in articles:
        metadata = article.get("metadata") or {}
        publisher = metadata.get("publisher")
        if publisher:
            publishers.setdefault(str(publisher), []).append(article)

    shared_entities = []
    entity_articles = {}
    for article in articles:
        for name, _ in Counter(NAME.findall(article.get("text", ""))).items():
            entity_articles.setdefault(name, set()).add(article["id"])
    for name, article_ids in entity_articles.items():
        if len(article_ids) >= 2:
            article_records = {article["id"]: article for article in articles if article["id"] in article_ids}
            shared_entities.append({
                "entity": name,
                "article_ids": sorted(article_ids),
                "source_urls": sorted({article["url"] for article in article_records.values()}),
                "signal": "Shared extracted entity",
                "interpretation": "An association for review; it does not establish coordination.",
            })

    publication_windows = []
    dated = [
        (timestamp, article)
        for article in articles
        for timestamp in [when(article.get("published_at") or article.get("published"))]
        if timestamp is not None
    ]
    dated.sort(key=lambda item: item[0])
    for timestamp, article in dated:
        nearby = [
            other
            for other_timestamp, other in dated
            if abs((other_timestamp - timestamp).total_seconds()) <= 3600
            and other["id"] != article["id"]
        ]
        if len(nearby) >= 2:
            ids = sorted({article["id"], *[other["id"] for other in nearby]})
            publication_windows.append({
                "anchor_timestamp": timestamp.isoformat(),
                "article_ids": ids,
                "source_urls": sorted({
                    record["url"]
                    for record in articles
                    if record["id"] in ids
                }),
                "signal": "Three or more publications within one hour",
                "interpretation": "Timing pattern for review, not evidence of coordination.",
            })
            break

    return {
        "status": "analyzed",
        "disclaimer": "These are investigative signals, not proof of coordination or misinformation.",
        "repeated_claims": repeated_claims,
        "shared_entities": shared_entities,
        "publication_windows": publication_windows,
        "publisher_activity": [
            {
                "publisher": publisher,
                "article_count": len(records),
                "source_urls": sorted({article["url"] for article in records}),
            }
            for publisher, records in sorted(publishers.items())
        ],
    }


def temporal_null_model(articles, randomizations=1000, seed=42, window_hours=1.0):
    if randomizations != 1000:
        raise ValueError("The temporal null model requires exactly 1,000 randomizations.")
    timestamps = [
        when(article.get("published_at") or article.get("published"))
        for article in articles
    ]
    claims_by_article = [
        {preprocess_claim(claim) for claim in claims(article.get("text", ""))}
        for article in articles
    ]
    references_by_article = [set(article.get("links") or []) for article in articles]

    related_pairs = []
    for left in range(len(articles)):
        if timestamps[left] is None:
            continue
        for right in range(left + 1, len(articles)):
            if timestamps[right] is None:
                continue
            shared_claim = bool(claims_by_article[left] & claims_by_article[right])
            shared_reference = bool(references_by_article[left] & references_by_article[right])
            if shared_claim or shared_reference:
                related_pairs.append((left, right))

    window_seconds = window_hours * 3600

    def clustering(values):
        if not related_pairs:
            return 0.0
        close_pairs = sum(
            abs((values[left] - values[right]).total_seconds()) <= window_seconds
            for left, right in related_pairs
        )
        return close_pairs / len(related_pairs)

    dated_indices = [i for i, timestamp in enumerate(timestamps) if timestamp is not None]
    dated_values = [timestamps[i] for i in dated_indices]
    observed = clustering(timestamps)
    rng = random.Random(seed)
    null_distribution = []
    for _ in range(1000):
        shuffled = rng.sample(dated_values, len(dated_values))
        randomized = list(timestamps)
        for article_index, timestamp in zip(dated_indices, shuffled):
            randomized[article_index] = timestamp
        null_distribution.append(round(clustering(randomized), 8))

    extreme = sum(score >= observed for score in null_distribution)
    empirical_p_value = (extreme + 1) / (1000 + 1)
    percentile = 100 * sum(score <= observed for score in null_distribution) / 1000
    return {
        "observed_clustering": round(observed, 8),
        "null_distribution": null_distribution,
        "randomizations": len(null_distribution),
        "seed": seed,
        "empirical_p_value": round(empirical_p_value, 6),
        "observed_percentile": round(percentile, 2),
        "dated_articles": len(dated_indices),
        "undated_articles": len(articles) - len(dated_indices),
        "related_article_pairs": len(related_pairs),
        "window_hours": window_hours,
        "null_hypothesis": (
            "Given the observed linked-article structure and observed timestamps, "
            "publication timestamps are exchangeable across dated articles."
        ),
        "randomization": (
            "Exactly 1,000 reproducible shuffles assign the observed timestamps "
            "to the fixed set of article pairs linked by shared claims or references."
        ),
        "limitations": (
            "This exchangeability test does not control for breaking news, shared "
            "public sources, wire-service distribution, official announcements, "
            "topic, publisher, or weekday effects."
        ),
    }


def detect_communities(nodes, edges, seed=42):
    graph = nx.Graph()
    graph.add_nodes_from(node["id"] for node in nodes)
    graph.add_edges_from(
        (edge["source"], edge["target"])
        for edge in edges
        if edge["source"] != edge["target"]
    )
    if not graph:
        return [], graph
    communities = nx.community.louvain_communities(graph, seed=seed, weight=None)
    records = []
    for community_id, members in enumerate(communities):
        records.append({
            "community": community_id,
            "size": len(members),
            "members": sorted(members),
        })
    return records, graph

CUE = re.compile(r"\b(said|says|claim\w*|report\w*|announc\w*|confirm\w*|will|causes?|according)\b|\d", re.I)
NAME = re.compile(r"\b(?:[A-Z][a-z]+(?:[ \t]+[A-Z][a-z]+)+|[A-Z]{3,})\b")

def claims(text):
    s = (x.strip() for x in re.split(r"(?<=[.!?])\s+|\n+", text))
    return [x for x in s if 40 <= len(x) <= 300 and CUE.search(x)][:8]

def similarity(texts):
    docs = [Counter(re.findall(r"[a-z0-9]+", t.lower())) for t in texts]
    df = Counter(w for d in docs for w in d)
    vecs = []
    for d in docs:
        v = {w: c * (math.log((1 + len(docs)) / (1 + df[w])) + 1) for w, c in d.items()}
        n = math.sqrt(sum(x * x for x in v.values())) or 1
        vecs.append({w: x / n for w, x in v.items()})
    return lambda i, j: sum(x * vecs[j].get(w, 0) for w, x in vecs[i].items())

def when(s):
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (AttributeError, ValueError):
        return None

def analyse(articles, social_posts=None):
    nodes, edges, found, findings, refs = {}, [], [], [], {}
    def node(i, kind, label, **extra):
        nodes[i] = dict(id=i, type=kind, label=label, **extra)
    def edge(s, t, kind, a, excerpt, method, inferred=False):
        edges.append(dict(id=f"e{len(edges)}", source=s, target=t, type=kind, excerpt=excerpt,
                          url=a["url"], method=method, inferred=inferred, synthetic=a["synthetic"]))
    for a in articles:
        aid, host = f"a{a['id']}", urlsplit(a["url"]).netloc
        node(aid, "article", a["title"], article_id=a["id"], url=a["url"]); node("w" + host, "website", host)
        edge(aid, "w" + host, "PUBLISHED_ON", a, a["url"], "URL host")
        metadata = a.get("metadata")
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except Exception:
                metadata = {}
        metadata = metadata or {}
        author = metadata.get("author")
        if author:
            author_id = "author-" + hashlib.sha1(str(author).lower().encode()).hexdigest()[:12]
            node(author_id, "author", str(author), synthetic=bool(a["synthetic"]))
            edge(author_id, aid, "AUTHORS", a, str(author), "Article byline metadata", False)
            account_url = metadata.get("account_url")
            if account_url:
                account_id = "account-" + hashlib.sha1(str(account_url).encode()).hexdigest()[:12]
                node(account_id, "account", str(account_url), synthetic=bool(a["synthetic"]))
                edge(account_id, author_id, "IDENTIFIED_AS", a, str(account_url), "Public account reference in article metadata", False)
        for c in claims(a["text"]):
            cid = "c" + hashlib.sha1(f"{a['id']}{c}".encode()).hexdigest()[:10]
            stored_id = a.get("claim_ids_by_text", {}).get(c)
            vector = a.get("claim_embeddings", {}).get(c)
            node(cid, "claim", c[:70], claim_id=stored_id)
            found.append((cid, c, a, vector))
            edge(aid, cid, "CONTAINS_CLAIM", a, c, "sentence rule (unverified)")
        for name, _ in Counter(NAME.findall(a["text"])).most_common(8):
            m = a["text"].find(name); eid = "n" + name
            node(eid, "entity", name)
            edge(aid, eid, "MENTIONS_ENTITY", a, a["text"][max(0, m - 60):m + 90], "capitalised-name rule")
        for u in set(a["links"]):
            refs.setdefault(u, []).append(a)
    for u, items in refs.items():
        if len(items) > 1:
            node("r" + u, "reference", u)
            for a in items: edge(f"a{a['id']}", "r" + u, "REFERENCES", a, u, "link in article")
            findings.append(dict(type="Shared reference", detail=f"{len(items)} articles link to {u}",
                limits="A common source is normal in news and is not evidence of coordination.",
                urls=[a["url"] for a in items],
                article_ids=[a["id"] for a in items],
                claim_ids=[],
                finding_class="observation",
                evidence_status="supported"))
    sim = similarity([claim for _, claim, _, _ in found])
    for i, (ci, c, a, left_vector) in enumerate(found):
        for j in range(i + 1, len(found)):
            cj, d, b, right_vector = found[j]
            score = sim(i, j) if a["id"] != b["id"] else 0
            semantic_score = (
                cosine_similarity(left_vector, right_vector)
                if left_vector is not None and right_vector is not None
                else None
            )
            classification = classify_claim_pair(c, d, semantic_score, score)
            if classification["relation"] in (
                "opposing", "paraphrase", "same", "similar"
            ) or score >= THRESHOLD:
                relation = classification["relation"]
                edge(ci, cj, "OPPOSES" if relation == "opposing" else "SIMILAR_TO",
                     a, f"{c}  ||  {d}",
                     f"TF-IDF cosine {score:.2f}; semantic cosine "
                     f"{semantic_score:.2f}" if semantic_score is not None else
                     f"TF-IDF cosine {score:.2f}; semantic embedding unavailable",
                     True)
                findings.append(dict(
                    type="Potential opposing claim" if relation == "opposing" else "Repeated claim",
                    detail=f"“{c}” / “{d}” ({relation})",
                    limits=(
                        "Similarity does not prove agreement or truth. Breaking news, "
                        "shared public sources, wire-service distribution, and official "
                        "announcements are alternative explanations."
                    ),
                    urls=[a["url"], b["url"]],
                    article_ids=[a["id"], b["id"]],
                    claim_ids=[
                        a.get("claim_ids_by_text", {}).get(c),
                        b.get("claim_ids_by_text", {}).get(d),
                    ],
                    finding_class="model_interpretation",
                    evidence_status="supported" if a["id"] != b["id"] else "unsupported",
                ))
    for left, (left_date, left_article) in enumerate(sorted(
        ((when(article.get("published_at") or article.get("published")), article)
         for article in articles
         if when(article.get("published_at") or article.get("published"))),
        key=lambda item: item[0],
    )):
        for right_date, right_article in sorted(
            ((when(article.get("published_at") or article.get("published")), article)
             for article in articles
             if when(article.get("published_at") or article.get("published"))),
            key=lambda item: item[0],
        )[left + 1:]:
            if (right_date - left_date).total_seconds() > 3600:
                break
            edges.append({
                "id": f"e{len(edges)}",
                "source": f"a{left_article['id']}",
                "target": f"a{right_article['id']}",
                "type": "PUBLISHED_NEAR",
                "excerpt": f"{left_date.isoformat()} / {right_date.isoformat()}",
                "url": left_article["url"],
                "method": "Publication timestamps within one hour",
                "inferred": True,
                "synthetic": bool(left_article["synthetic"] or right_article["synthetic"]),
            })
    dated = sorted(((when(a["published"]), a) for a in articles if when(a["published"])), key=lambda x: x[0])
    for i in range(len(dated) - 2):
        if (dated[i + 2][0] - dated[i][0]).total_seconds() <= 3600:
            findings.append(dict(type="Temporal concentration", detail=f"3 or more articles within 1 hour of {dated[i][0].isoformat()}",
                limits=f"{len(articles) - len(dated)} undated articles excluded. Breaking news also clusters in time.",
                urls=[a["url"] for _, a in dated[i:i + 3]],
                article_ids=[a["id"] for _, a in dated[i:i + 3]],
                claim_ids=[],
                finding_class="observation",
                evidence_status="supported"))
            break
    for post in social_posts or []:
        post_id = post["id"]
        author_id = post["author_id"]
        account_id = post["account_id"]
        claim_id = post.get("claim_id")
        article_id = post.get("article_legacy_id")
        node(author_id, "author", post["author_name"], synthetic=bool(post["synthetic"]))
        node(account_id, "account", post["account_name"], synthetic=bool(post["synthetic"]))
        node(post_id, "social_post", post["text"][:90], synthetic=bool(post["synthetic"]))
        edges.extend([
            {
                "id": f"e{len(edges)}", "source": author_id, "target": account_id,
                "type": "USES_ACCOUNT", "excerpt": "Evidence-linked account relationship",
                "url": post["source_url"], "method": post["provenance"],
                "inferred": False, "synthetic": bool(post["synthetic"]),
            },
            {
                "id": f"e{len(edges) + 1}", "source": account_id, "target": post_id,
                "type": "POSTED", "excerpt": post["text"], "url": post["source_url"],
                "method": post["provenance"], "inferred": False,
                "synthetic": bool(post["synthetic"]),
            },
        ])
        if claim_id:
            claim_node = next(
                (node_id for node_id, data in nodes.items() if data.get("claim_id") == claim_id),
                None,
            )
            if claim_node:
                edges.append({
                    "id": f"e{len(edges)}", "source": post_id, "target": claim_node,
                    "type": "ASSERTS_CLAIM", "excerpt": post["text"],
                    "url": post["source_url"], "method": post["provenance"],
                    "inferred": False, "synthetic": bool(post["synthetic"]),
                })
        if article_id is not None:
            article_node_id = f"a{article_id}"
            if article_node_id in nodes:
                edges.append({
                    "id": f"e{len(edges)}", "source": post_id, "target": article_node_id,
                    "type": "REFERENCES_ARTICLE", "excerpt": post["text"],
                    "url": post["source_url"], "method": post["provenance"],
                    "inferred": False, "synthetic": bool(post["synthetic"]),
                })

    seen_edges = set()
    unique_edges = []
    for edge in edges:
        if edge["source"] == edge["target"]:
            continue
        key = (edge["source"], edge["target"], edge["type"])
        reverse_key = (edge["target"], edge["source"], edge["type"])
        if key in seen_edges or reverse_key in seen_edges:
            continue
        seen_edges.add(key)
        edge["id"] = f"e{len(unique_edges)}"
        unique_edges.append(edge)
    edges = unique_edges

    community_sizes, _ = detect_communities(list(nodes.values()), edges)
    for community in community_sizes:
        for member in community["members"]:
            nodes[member]["community"] = community["community"]
    return dict(nodes=list(nodes.values()), edges=edges, findings=findings,
                communities=community_sizes)
