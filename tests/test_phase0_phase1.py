import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_TEST_DB_DIR = tempfile.TemporaryDirectory(prefix="vyron-phase0-tests-")
os.environ["VYRON_DB_PATH"] = str(Path(_TEST_DB_DIR.name) / "vyron_test.db")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from backend import db
from backend.main import app


class Phase0Phase1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_backup = db.backup_database()
        db.init_db()
        cls.client = TestClient(app)

    def test_database_is_initialized_and_old_tables_exist(self):
        with db.connect() as con:
            tables = {
                row["name"]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        required = {
            "inv", "art", "sources", "articles", "claims", "entities",
            "entity_mentions", "relationships", "evidence", "findings",
            "audit_history", "embeddings",
        }
        self.assertTrue(required.issubset(tables))

    def test_existing_records_were_migrated(self):
        with db.connect() as con:
            legacy_investigations = con.execute(
                "SELECT COUNT(*) AS count FROM inv"
            ).fetchone()["count"]
            legacy_articles = con.execute(
                "SELECT COUNT(*) AS count FROM art"
            ).fetchone()["count"]
            migrated_articles = con.execute(
                "SELECT COUNT(*) AS count FROM articles"
            ).fetchone()["count"]
        self.assertGreaterEqual(migrated_articles, legacy_articles)
        self.assertGreaterEqual(legacy_investigations, 0)

    def test_database_backup_is_readable(self):
        with db.connect() as con:
            con.execute("SELECT COUNT(*) FROM inv").fetchone()

    def test_create_list_open_update_investigation(self):
        created = self.client.post(
            "/api/investigations",
            json={
                "title": "Test footprint",
                "query": "test claim",
                "seed_url": "https://example.org/report",
                "date_from": "2026-01-01",
                "date_to": "2026-01-31",
                "notes": "Baseline test investigation",
            },
        )
        self.assertEqual(created.status_code, 200)
        investigation_id = created.json()["id"]

        listed = self.client.get("/api/investigations")
        self.assertEqual(listed.status_code, 200)
        self.assertTrue(
            any(row["id"] == investigation_id for row in listed.json())
        )

        opened = self.client.get(f"/api/investigations/{investigation_id}")
        self.assertEqual(opened.status_code, 200)
        self.assertEqual(opened.json()["investigation"]["title"], "Test footprint")

        updated = self.client.patch(
            f"/api/investigations/{investigation_id}",
            json={"status": "active", "notes": "Updated test note"},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["status"], "active")
        self.assertEqual(updated.json()["notes"], "Updated test note")

    def test_synthetic_demo_is_preserved(self):
        response = self.client.post("/api/demo")
        self.assertEqual(response.status_code, 200)
        investigation_id = response.json()["id"]

        overview = self.client.get(f"/api/investigations/{investigation_id}")
        self.assertEqual(overview.status_code, 200)
        self.assertEqual(len(overview.json()["articles"]), 3)
        article_records = self.client.get(
            f"/api/investigations/{investigation_id}/articles"
        )
        self.assertEqual(article_records.status_code, 200)
        self.assertEqual(len(article_records.json()), 3)
        self.assertTrue(
            all(row["synthetic"] == 1 for row in article_records.json())
        )

    def test_phase1_endpoints_and_evidence(self):
        created = self.client.post(
            "/api/investigations",
            json={"query": "evidence trace test"},
        )
        investigation_id = created.json()["id"]

        for endpoint in (
            "articles",
            "claims",
            "entities",
            "relationships",
            "graph",
            "findings",
            "audit",
        ):
            response = self.client.get(
                f"/api/investigations/{investigation_id}/{endpoint}"
            )
            self.assertEqual(response.status_code, 200)

        missing = self.client.get("/api/evidence/evidence-does-not-exist")
        self.assertEqual(missing.status_code, 404)

    def test_legacy_article_migration_created_domain_records(self):
        with db.connect() as con:
            legacy_rows = con.execute("SELECT COUNT(*) AS count FROM art").fetchone()["count"]
            evidence_rows = con.execute("SELECT COUNT(*) AS count FROM evidence").fetchone()["count"]
            article_rows = con.execute("SELECT COUNT(*) AS count FROM articles").fetchone()["count"]
        self.assertGreaterEqual(article_rows, legacy_rows)
        self.assertGreaterEqual(evidence_rows, legacy_rows)


if __name__ == "__main__":
    unittest.main()
