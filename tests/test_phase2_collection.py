import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
_TEST_DB_DIR = tempfile.TemporaryDirectory(prefix="vyron-phase2-tests-")
os.environ["VYRON_DB_PATH"] = str(Path(_TEST_DB_DIR.name) / "vyron_test.db")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from backend import db
from backend.collectors import GdeltCollector, RssCollector, normalize_datetime
from backend.main import app
import backend.core as core


class FakeResponse:
    def __init__(self, status_code=200, payload=None, content=b"", headers=None, url="https://example.org/feed"):
        self.status_code = status_code
        self._payload = payload or {}
        self.content = content
        self.headers = headers or {}
        self.url = url

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise FakeHTTPStatusError(self.status_code)


class FakeHTTPStatusError(Exception):
    def __init__(self, status_code):
        super().__init__(f"HTTP {status_code}")
        self.response = type("Response", (), {"status_code": status_code})()


class FakeClient:
    responses = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def get(self, url, params=None, headers=None, follow_redirects=False):
        if FakeClient.responses:
            return FakeClient.responses.pop(0)
        return FakeResponse()


class Phase2CollectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.client = TestClient(app)

    def test_health_and_readiness_endpoints_do_not_load_model(self):
        with patch.object(core, "_semantic_model", None), patch.object(core, "_semantic_error", None):
            health = self.client.get("/health")
            readiness = self.client.get("/ready")
            status = self.client.get("/api/semantic/status")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(readiness.status_code, 200)
        self.assertEqual(status.status_code, 200)
        self.assertFalse(status.json()["loaded"])
        self.assertTrue(status.json()["load_on_demand"])

    def test_sqlite_busy_timeout_is_bounded(self):
        with db.connect() as con:
            timeout = con.execute("PRAGMA busy_timeout").fetchone()[0]
            journal = con.execute("PRAGMA journal_mode").fetchone()[0]
        self.assertGreaterEqual(timeout, 5000)
        self.assertEqual(str(journal).lower(), "wal")

    def test_gdelt_successful_collection_normalizes_urls(self):
        with patch("backend.collectors.httpx.Client", FakeClient):
            FakeClient.responses = [
                FakeResponse(payload={
                    "articles": [
                        {
                            "url": "https://Example.org/story/?utm_source=x&id=1",
                            "title": "Test story",
                            "seendate": "20261211T120000Z",
                            "domain": "Example.org",
                        }
                    ]
                })
            ]
            result = GdeltCollector().search("test", limit=1)
        self.assertEqual(len(result["articles"]), 1)
        self.assertEqual(
            result["articles"][0]["canonical_url"],
            "https://example.org/story?id=1",
        )
        self.assertEqual(result["errors"], [])

    def test_gdelt_compact_datetime_and_empty_query_are_handled(self):
        self.assertEqual(
            normalize_datetime("20261211T120000Z"),
            "2026-12-11T12:00:00+00:00",
        )
        result = GdeltCollector().search("   ", limit=1)
        self.assertEqual(result["articles"], [])
        self.assertIn("query is empty", result["errors"][0])

    def test_gdelt_retries_429_then_succeeds(self):
        with patch("backend.collectors.httpx.Client", FakeClient), \
             patch("backend.collectors.time.sleep", return_value=None):
            FakeClient.responses = [
                FakeResponse(status_code=429, headers={"Retry-After": "0"}),
                FakeResponse(payload={"articles": [{"url": "https://example.org/after-rate-limit",
                                                   "title": "Recovered"}]}),
            ]
            collector = GdeltCollector()
            with patch.object(collector, "_throttle", return_value=None):
                payload = collector._request_with_retry({"query": "test"})
        self.assertEqual(payload["articles"][0]["title"], "Recovered")

    def test_gdelt_non_json_response_returns_diagnostic_error(self):
        with patch("backend.collectors.httpx.Client", FakeClient), \
             patch("backend.collectors.core.check_public", return_value=None):
            FakeClient.responses = [
                FakeResponse(
                    status_code=200,
                    content=b"<html>rate warning</html>",
                    headers={"content-type": "text/html"},
                )
            ]
            collector = GdeltCollector()
            with patch.object(collector, "_throttle", return_value=None):
                with self.assertRaises(Exception) as caught:
                    collector._request_with_retry({"query": "test"})
        self.assertIn("non-JSON", str(caught.exception))

    def test_gdelt_http_500_retries_then_returns_server_error(self):
        with patch("backend.collectors.httpx.Client", FakeClient), \
             patch("backend.collectors.time.sleep", return_value=None):
            FakeClient.responses = [
                FakeResponse(status_code=500),
                FakeResponse(status_code=503),
            ]
            collector = GdeltCollector()
            with patch.object(collector, "_throttle", return_value=None):
                with patch("backend.collectors.GDELT_MAX_RETRIES", 1):
                    with self.assertRaises(Exception) as caught:
                        collector._request_with_retry({"query": "test"})
        self.assertIn("temporary server error", str(caught.exception))

    def test_rss_parses_rss_and_atom_independently(self):
        rss = b"""<?xml version="1.0"?><rss><channel><title>Example News</title>
        <item><title>RSS Story</title><link>https://example.org/rss-story</link>
        <description>RSS description</description><pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate></item>
        </channel></rss>"""
        atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom News</title>
        <entry><title>Atom Story</title><link href="https://example.org/atom-story"/>
        <summary>Atom description</summary><published>2026-12-11T10:00:00Z</published></entry>
        </feed>"""
        with patch("backend.collectors.httpx.Client", FakeClient), \
             patch("backend.collectors.core.check_public", return_value=None):
            FakeClient.responses = [
                FakeResponse(status_code=200, content=rss, url="https://example.org/rss"),
                FakeResponse(status_code=200, content=atom, url="https://example.org/atom"),
            ]
            result = RssCollector().collect([
                "https://example.org/rss",
                "https://example.org/atom",
            ])
        titles = {article["title"] for article in result["articles"]}
        self.assertEqual(titles, {"RSS Story", "Atom Story"})
        self.assertEqual(result["errors"], [])

    def test_invalid_rss_does_not_stop_other_feed(self):
        with patch("backend.collectors.httpx.Client", FakeClient), \
             patch("backend.collectors.core.check_public", return_value=None):
            FakeClient.responses = [
                FakeResponse(status_code=200, content=b"<not valid"),
                FakeResponse(status_code=200, content=b"""<rss><channel><title>Good Feed</title>
                <item><title>Good Story</title><link>https://example.org/good</link>
                <description>Good text</description></item></channel></rss>"""),
            ]
            result = RssCollector().collect([
                "https://example.org/bad",
                "https://example.org/good",
            ])
        self.assertEqual(len(result["articles"]), 1)
        self.assertEqual(result["articles"][0]["title"], "Good Story")
        self.assertIn("Invalid RSS/Atom XML", result["errors"][0])

    def test_duplicate_article_detected_by_canonical_url_and_hash(self):
        investigation = db.create_investigation({
            "title": "Duplicate collection test",
            "query": "duplicate test",
        })
        article = {
            "url": "https://example.org/duplicate/?utm_source=test",
            "canonical_url": "https://example.org/duplicate",
            "title": "Duplicate",
            "text_excerpt": "A sufficiently unique article text for duplicate detection.",
            "published_at": "2026-12-11T10:00:00+00:00",
            "synthetic": 0,
        }
        first = db.save_collected_article(investigation["id"], article)
        second = db.save_collected_article(investigation["id"], article)
        self.assertTrue(first["saved"])
        self.assertTrue(second["duplicate"])

    def test_invalid_private_url_is_rejected(self):
        with self.assertRaises(ValueError):
            core.check_public("http://127.0.0.1/private")
        with self.assertRaises(ValueError):
            core.check_public("file:///tmp/private")

    def test_rss_feed_api_and_collection_api_exist(self):
        listed = self.client.get("/api/rss-feeds")
        self.assertEqual(listed.status_code, 200)
        created = self.client.post(
            "/api/rss-feeds",
            json={"url": "https://example.org/test-feed.xml", "name": "Test Feed"},
        )
        self.assertEqual(created.status_code, 200)
        investigation = self.client.post(
            "/api/investigations",
            json={"title": "Collection API test", "query": "public test"},
        )
        self.assertEqual(investigation.status_code, 200)

    def test_url_ingestion_reports_duplicate(self):
        created = self.client.post(
            "/api/investigations",
            json={"title": "URL ingestion test", "query": "article ingestion"},
        )
        investigation_id = created.json()["id"]
        ingested = {
            "url": "https://example.org/article?utm_source=feed",
            "canonical_url": "https://example.org/article",
            "original_url": "https://example.org/article?utm_source=feed",
            "title": "Public article",
            "text": "Stored article text with enough content for a collection test.",
            "text_excerpt": "Stored article text with enough content for a collection test.",
            "published": "2026-12-11T10:00:00+00:00",
            "published_at": "2026-12-11T10:00:00+00:00",
            "links": [],
            "synthetic": 0,
            "publisher": "Example",
            "source_type": "url",
        }
        with patch("backend.main.core.ingest", return_value=ingested):
            first = self.client.post(
                f"/api/investigations/{investigation_id}/ingest-url",
                json={"url": ingested["url"]},
            )
            second = self.client.post(
                f"/api/investigations/{investigation_id}/ingest-url",
                json={"url": ingested["url"]},
            )
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()["saved"])
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.json()["duplicate"])

    def test_bulk_url_ingestion_tracks_saved_duplicate_and_error(self):
        created = self.client.post(
            "/api/investigations",
            json={"title": "Bulk URL test", "query": "bulk sources"},
        )
        investigation_id = created.json()["id"]
        ingested = {
            "url": "https://example.org/bulk-one",
            "canonical_url": "https://example.org/bulk-one",
            "original_url": "https://example.org/bulk-one",
            "title": "Bulk one",
            "text": "This public article contains a sufficiently detailed claim about water policy.",
            "text_excerpt": "This public article contains a sufficiently detailed claim about water policy.",
            "published_at": "2026-12-11T10:00:00+00:00",
            "publisher": "Example",
            "source_type": "url",
            "links": [],
            "synthetic": 0,
        }
        with patch("backend.main.core.ingest", side_effect=[
            ingested,
            ingested,
            ValueError("Private URL blocked"),
        ]):
            response = self.client.post(
                f"/api/investigations/{investigation_id}/ingest-urls",
                json={"urls": [
                    "https://example.org/bulk-one",
                    "https://example.org/bulk-one",
                    "http://127.0.0.1/private",
                ]},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["saved"], 1)
        self.assertEqual(response.json()["duplicates"], 1)
        self.assertEqual(len(response.json()["errors"]), 1)

    def test_investigation_scoped_rss_source_api(self):
        created = self.client.post(
            "/api/investigations",
            json={"title": "Scoped RSS test", "query": "public feed"},
        )
        investigation_id = created.json()["id"]
        response = self.client.post(
            f"/api/investigations/{investigation_id}/rss-feeds",
            json={"url": "https://example.org/scoped-feed.xml", "name": "Scoped Feed"},
        )
        self.assertEqual(response.status_code, 200)
        sources = self.client.get(
            f"/api/investigations/{investigation_id}/sources"
        )
        self.assertEqual(sources.status_code, 200)
        self.assertEqual(sources.json()[0]["source_type"], "rss")
        self.assertEqual(sources.json()[0]["url"], "https://example.org/scoped-feed.xml")

    def test_collection_keeps_rss_results_when_gdelt_fails(self):
        created = self.client.post(
            "/api/investigations",
            json={"title": "Partial source test", "query": "partial sources"},
        )
        investigation_id = created.json()["id"]
        gdelt = type("Gdelt", (), {
            "search": lambda self, *args, **kwargs: {
                "articles": [],
                "from_cache": False,
                "errors": ["GDELT returned HTTP 429"],
            }
        })()
        rss_article = {
            "url": "https://example.org/rss-result",
            "canonical_url": "https://example.org/rss-result",
            "original_url": "https://example.org/rss-result",
            "title": "RSS result",
            "text": "An RSS record that remains available when the search source fails.",
            "text_excerpt": "An RSS record that remains available when the search source fails.",
            "published_at": "2026-12-11T10:00:00+00:00",
            "publisher": "Example Feed",
            "source_type": "rss",
            "source": "rss",
            "links": [],
            "synthetic": 0,
        }
        rss = type("Rss", (), {
            "collect": lambda self, urls, query=None: {
                "articles": [rss_article],
                "errors": [],
                "entries_found": 1,
                "entries_matched": 1,
            }
        })()
        with patch("backend.main.collectors.GdeltCollector", return_value=gdelt), \
             patch("backend.main.collectors.RssCollector", return_value=rss), \
             patch("backend.main.db.list_rss_feeds", return_value=[
                 {"url": "https://example.org/feed.xml", "enabled": 1}
             ]):
            response = self.client.post(
                f"/api/investigations/{investigation_id}/collect"
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["saved"], 1)
        error_text = " ".join(response.json()["errors"])
        self.assertIn("GDELT returned HTTP 429", error_text)
        records = self.client.get(
            f"/api/investigations/{investigation_id}/articles"
        )
        self.assertEqual(len(records.json()), 1)


if __name__ == "__main__":
    unittest.main()
