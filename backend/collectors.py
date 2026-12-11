import hashlib
import json
import logging
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import httpx

from . import core, db
from .config import (
    COLLECTION_CACHE_TTL,
    COLLECTION_MAX_RESULTS,
    COLLECTION_REQUEST_INTERVAL,
    GDELT_MAX_RETRIES,
    GDELT_URL,
    HTTP_TIMEOUT,
)

logger = logging.getLogger("nexora.collectors")


class GdeltCollectionError(Exception):
    pass


def normalize_datetime(value):
    if not value:
        return None
    compact = str(value).strip()
    if len(compact) >= 15 and "T" in compact:
        try:
            parsed = datetime.strptime(compact.replace("Z", ""), "%Y%m%dT%H%M%S")
            return parsed.replace(tzinfo=timezone.utc).isoformat()
        except (TypeError, ValueError):
            pass
    try:
        parsed = parsedate_to_datetime(value)
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.isoformat()
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat()
    except (TypeError, ValueError):
        return None


class GdeltCollector:
    def __init__(self, transport=None):
        self.transport = transport
        self._last_request = 0.0
        self._lock = threading.Lock()

    def _throttle(self):
        with self._lock:
            elapsed = time.monotonic() - self._last_request
            if elapsed < COLLECTION_REQUEST_INTERVAL:
                time.sleep(COLLECTION_REQUEST_INTERVAL - elapsed)
            self._last_request = time.monotonic()

    def search(self, query, limit=None, date_from=None, date_to=None):
        query = str(query or "").strip()
        if not query:
            return {
                "articles": [],
                "from_cache": False,
                "errors": ["GDELT query is empty"],
            }
        limit = max(1, min(limit or COLLECTION_MAX_RESULTS, 250))
        key_payload = {"query": query, "limit": limit, "date_from": date_from, "date_to": date_to}
        cache_key = "gdelt:" + hashlib.sha256(
            json.dumps(key_payload, sort_keys=True).encode()
        ).hexdigest()
        cached = db.get_collection_cache(cache_key)
        if cached is not None:
            return {"articles": cached, "from_cache": True, "errors": []}

        articles = []
        errors = []
        page_size = min(50, limit)
        for offset in range(0, limit, page_size):
            remaining = limit - len(articles)
            if remaining <= 0:
                break
            params = {
                "query": query,
                "mode": "ArtList",
                "format": "json",
                "maxrecords": min(page_size, remaining),
                "offset": offset,
            }
            if date_from:
                params["startdatetime"] = date_from.replace("-", "")[:8] + "000000"
            if date_to:
                params["enddatetime"] = date_to.replace("-", "")[:8] + "235959"

            try:
                payload = self._request_with_retry(params)
            except GdeltCollectionError as exc:
                errors.append(str(exc))
                break
            except httpx.TimeoutException:
                errors.append("GDELT request timed out")
                break
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                errors.append(f"GDELT returned HTTP {status}")
                break
            except Exception as exc:
                errors.append(f"GDELT collection failed: {type(exc).__name__}")
                break

            page = payload.get("articles", []) if isinstance(payload, dict) else []
            if not page:
                break
            articles.extend(page)
            if len(page) < min(page_size, remaining):
                break

        normalized = []
        seen_urls = set()
        for article in articles:
            url = article.get("url")
            if not url:
                continue
            try:
                canonical = core.canonical(url)
            except (TypeError, ValueError):
                continue
            if canonical in seen_urls:
                continue
            seen_urls.add(canonical)
            normalized.append({
                "url": canonical,
                "canonical_url": canonical,
                "original_url": url,
                "title": article.get("title") or "",
                "text_excerpt": article.get("seendate") or article.get("title") or "",
                "published_at": normalize_datetime(
                    article.get("seendate") or article.get("date") or article.get("published")
                ),
                "publisher": article.get("domain") or article.get("sourcecountry") or urlsplit(canonical).netloc,
                "author": article.get("author") or article.get("authors"),
                "source": "gdelt",
                "source_type": "gdelt",
                "language": article.get("language"),
                "links": [],
                "synthetic": 0,
            })
        if normalized:
            db.set_collection_cache(cache_key, "gdelt", normalized, COLLECTION_CACHE_TTL)
        return {"articles": normalized, "from_cache": False, "errors": errors}

    def _request_with_retry(self, params):
        for attempt in range(GDELT_MAX_RETRIES + 1):
            self._throttle()
            with httpx.Client(timeout=HTTP_TIMEOUT, transport=self.transport) as client:
                response = client.get(
                    GDELT_URL,
                    params=params,
                    headers={"Accept": "application/json", "User-Agent": "NexoraBot/0.1"},
                )
            if response.status_code == 429:
                if attempt >= GDELT_MAX_RETRIES:
                    raise GdeltCollectionError(
                        "GDELT rate limit (HTTP 429): upstream requested a pause"
                    )
                retry_after = response.headers.get("Retry-After")
                try:
                    delay = float(retry_after) if retry_after else (5 * (attempt + 1))
                except (TypeError, ValueError):
                    delay = 2 ** attempt
                logger.warning("GDELT rate limited; retrying in %.1f seconds", min(delay, 60))
                time.sleep(min(delay, 60))
                continue
            if response.status_code in (500, 502, 503, 504):
                if attempt < GDELT_MAX_RETRIES:
                    delay = min(2 ** attempt, 60)
                    logger.warning(
                        "GDELT temporary HTTP %s; retrying in %s seconds",
                        response.status_code,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise GdeltCollectionError(
                    f"GDELT temporary server error (HTTP {response.status_code})"
                )
            if response.status_code >= 400:
                raise GdeltCollectionError(
                    f"GDELT returned HTTP {response.status_code}"
                )
            content_type = (response.headers.get("content-type") or "").lower()
            body = response.content
            if "html" not in content_type and "text/plain" not in content_type:
                try:
                    payload = response.json()
                except (json.JSONDecodeError, ValueError, UnicodeDecodeError):
                    payload = None
                if isinstance(payload, dict):
                    return payload
            if not body and "json" not in content_type:
                raise GdeltCollectionError("GDELT returned an empty response")
            if not body:
                raise GdeltCollectionError("GDELT returned an empty response")
            if len(body) > 8_000_000:
                raise GdeltCollectionError("GDELT response exceeded the size limit")
            if "json" not in content_type:
                sample = body[:80].decode("utf-8", "replace").strip()
                preview = sample[:80].replace("\r", " ").replace("\n", " ")
                raise GdeltCollectionError(
                    f"GDELT returned non-JSON content"
                    + (f" (body starts with: {preview!r})" if preview else "")
                )
            try:
                payload = response.json()
            except (json.JSONDecodeError, ValueError, UnicodeDecodeError) as exc:
                raise GdeltCollectionError(
                    f"GDELT returned an invalid JSON response: {type(exc).__name__}"
                ) from exc
            if not isinstance(payload, dict):
                raise GdeltCollectionError("GDELT JSON response had an unexpected shape")
            return payload
        raise GdeltCollectionError("GDELT request exhausted retries")


class RssCollector:
    def __init__(self, transport=None):
        self.transport = transport

    def _local_name(self, tag):
        return tag.rsplit("}", 1)[-1].lower()

    def collect(self, feed_urls, query=None):
        articles = []
        errors = []
        entries_found = 0
        entries_matched = 0
        for feed_url in feed_urls:
            try:
                core.check_public(feed_url)
                with httpx.Client(
                    timeout=HTTP_TIMEOUT,
                    transport=self.transport,
                    follow_redirects=True,
                ) as client:
                    response = client.get(feed_url, headers={"User-Agent": "NexoraBot/0.1"})
                    response.raise_for_status()
                    core.check_public(str(response.url))
                    content_type = (response.headers.get("content-type") or "").lower()
                    body = response.content
                    if not body:
                        errors.append(f"RSS/Atom feed returned an empty response: {feed_url}")
                        continue
                    if len(body) > 8_000_000:
                        errors.append(f"RSS/Atom feed exceeded the size limit: {feed_url}")
                        continue
                    root = ElementTree.fromstring(response.content)
                root_name = self._local_name(root.tag)
                entries = []
                publisher = ""
                if root_name == "rss":
                    channel = next(
                        (child for child in list(root) if self._local_name(child.tag) == "channel"),
                        root,
                    )
                    publisher = self._child_text(channel, ("title",))
                    entries = [child for child in list(channel) if self._local_name(child.tag) == "item"]
                    parsed = self._parse_rss_entries(entries, feed_url, publisher)
                else:
                    publisher = self._child_text(root, ("title",))
                    entries = [child for child in list(root) if self._local_name(child.tag) == "entry"]
                    parsed = self._parse_atom_entries(entries, feed_url, publisher)
                if not entries:
                    errors.append(f"RSS/Atom feed contained no entries: {feed_url}")
                    continue
                entries_found += len(entries)
                matched = self._filter_articles(parsed, query)
                entries_matched += len(matched)
                articles.extend(matched)
            except ElementTree.ParseError:
                errors.append(f"Invalid RSS/Atom XML: {feed_url}")
            except httpx.HTTPStatusError as exc:
                errors.append(f"RSS feed returned HTTP {exc.response.status_code}: {feed_url}")
            except httpx.TimeoutException:
                errors.append(f"RSS feed timed out: {feed_url}")
            except Exception as exc:
                errors.append(
                    f"RSS/Atom feed could not be read ({type(exc).__name__}): {feed_url}"
                )
        return {
            "articles": articles,
            "errors": errors,
            "entries_found": entries_found,
            "entries_matched": entries_matched,
        }

    def _filter_articles(self, articles, query):
        if not query:
            return articles
        terms = [
            term.lower()
            for term in str(query).replace('"', "").split()
            if len(term) >= 3
        ]
        if not terms:
            return articles
        matched = []
        for article in articles:
            searchable = " ".join([
                article.get("title") or "",
                article.get("text") or "",
            ]).lower()
            if any(term in searchable for term in terms):
                matched.append(article)
        return matched

    def _child(self, parent, names):
        names = set(names)
        for child in list(parent):
            if self._local_name(child.tag) in names:
                return child
        return None

    def _child_text(self, parent, names):
        child = self._child(parent, names)
        return unescape("".join(child.itertext()).strip()) if child is not None else ""

    def _entry_fields(self, entry, feed_url, publisher):
        title = self._child_text(entry, ("title",))
        url = ""
        for child in list(entry):
            if self._local_name(child.tag) in ("link",):
                url = child.attrib.get("href") or (child.text or "").strip()
                if url:
                    break
        if not url:
            url = self._child_text(entry, ("link", "guid"))
        description = self._child_text(entry, ("description", "summary", "content"))
        published = (
            self._child_text(entry, ("pubdate", "published", "updated", "date"))
        )
        author = self._child_text(entry, ("author", "creator"))
        return title, url, description, published, author

    def _parse_rss_entries(self, entries, feed_url, publisher):
        articles = []
        for entry in entries:
            article = self._make_article(
                *self._entry_fields(entry, feed_url, publisher),
                publisher or urlsplit(feed_url).netloc,
                "rss",
            )
            if article:
                articles.append(article)
        return articles

    def _parse_atom_entries(self, entries, feed_url, publisher):
        articles = []
        for entry in entries:
            article = self._make_article(
                *self._entry_fields(entry, feed_url, publisher),
                publisher or urlsplit(feed_url).netloc,
                "atom",
            )
            if article:
                articles.append(article)
        return articles

    def _make_article(self, title, url, description, published, author, publisher, source_type):
        if not url:
            return None
        try:
            canonical = core.canonical(url)
        except (TypeError, ValueError):
            return None
        text = unescape(description).strip()
        if not text:
            text = title
        if not text:
            return None
        return {
            "url": canonical,
            "canonical_url": canonical,
            "original_url": url,
            "title": title,
            "text": text,
            "text_excerpt": text[:20000],
            "published_at": normalize_datetime(published),
            "publisher": publisher,
            "author": author or None,
            "source": source_type,
            "source_type": source_type,
            "links": [],
            "synthetic": 0,
        }


class UrlIngester:
    def ingest(self, url):
        article = core.ingest(url)
        article["canonical_url"] = core.canonical(article["canonical_url"])
        article["collected_at"] = db.now_iso()
        article["source_type"] = "url"
        return article
