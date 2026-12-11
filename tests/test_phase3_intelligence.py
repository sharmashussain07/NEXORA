import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
_TEST_DB_DIR = tempfile.TemporaryDirectory(prefix="nexora-phase3-tests-")
os.environ["VYRON_DB_PATH"] = str(Path(_TEST_DB_DIR.name) / "nexora_phase3.db")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from backend import core, db
from backend.main import app
from evaluation.evaluate_similarity import evaluate, load_splits


class Phase3IntelligenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.client = TestClient(app)

    def create_investigation(self):
        return db.create_investigation({
            "title": "Phase 3 intelligence test",
            "query": "phase three intelligence",
        })

    def add_claim(self, investigation_id, text):
        count = len(db.q(
            "SELECT id FROM claims WHERE investigation_id=?",
            (investigation_id,),
        ))
        claim_id = f"test-claim-{investigation_id}-{count}"
        db.q(
            "INSERT INTO claims("
            "id,investigation_id,claim_text,normalized_text,category,"
            "extraction_confidence,context_excerpt,extractor,pipeline_version,"
            "synthetic,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                claim_id, investigation_id, text, text.lower(), "unclassified",
                1.0, text, "test", "test-v1", 0, db.now_iso(),
            ),
        )
        return claim_id

    def add_article(self, investigation_id, index, published, links, author=None, account_url=None):
        article = {
            "url": f"https://phase3-{investigation_id}-{index}.example/article",
            "canonical_url": f"https://phase3-{investigation_id}-{index}.example/article",
            "title": f"Phase 3 article {index}",
            "text": (
                f"Article {index} says residents claim the North Lake reservoir will "
                "be closed for ten days according to the public water board."
            ),
            "text_excerpt": (
                f"Article {index} says residents claim the North Lake reservoir will "
                "be closed for ten days according to the public water board."
            ),
            "published_at": published,
            "links": links,
            "synthetic": 0,
            "author": author,
            "account_url": account_url,
        }
        saved = db.save_collected_article(investigation_id, article)
        self.assertTrue(saved["saved"])
        return saved

    def test_embedding_api_persists_missing_vectors_and_reuses_them(self):
        investigation = self.create_investigation()
        claim_a = self.add_claim(investigation["id"], "The reservoir will close.")
        claim_b = self.add_claim(investigation["id"], "The reservoir will remain open.")

        with patch(
            "backend.core.generate_embeddings",
            side_effect=lambda texts: [[float(index + 1), 0.0] for index, _ in enumerate(texts)],
        ) as generate:
            first = self.client.post(
                f"/api/investigations/{investigation['id']}/claims/embeddings"
            )
            second = self.client.post(
                f"/api/investigations/{investigation['id']}/claims/embeddings"
            )

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["embeddings_generated"], 2)
        self.assertEqual(second.json()["embeddings_generated"], 0)
        self.assertEqual(second.json()["embeddings_reused"], 2)
        self.assertEqual(generate.call_count, 1)
        self.assertEqual(db.get_embedding("claim", claim_a, core.SEMANTIC_MODEL), [1.0, 0.0])
        self.assertEqual(db.get_embedding("claim", claim_b, core.SEMANTIC_MODEL), [2.0, 0.0])

    def test_stored_claim_comparison_uses_saved_vectors_and_cosine(self):
        investigation = self.create_investigation()
        claim_a = self.add_claim(investigation["id"], "The reservoir will close for ten days.")
        claim_b = self.add_claim(investigation["id"], "The reservoir closure lasts ten days.")

        def encoded(texts):
            return [[1.0, 0.0], [0.8, 0.6]][:len(texts)]

        with patch("backend.core.generate_embeddings", side_effect=encoded) as generate:
            response = self.client.post(
                f"/api/investigations/{investigation['id']}/claims/compare",
                json={"left_claim_id": claim_a, "right_claim_id": claim_b},
            )
        self.assertEqual(response.status_code, 200)
        self.assertAlmostEqual(response.json()["semantic_similarity"], 0.8)
        self.assertEqual(response.json()["relation"], "paraphrase")
        self.assertEqual(generate.call_count, 1)

    def test_text_comparison_reports_semantic_unavailability_without_faking_score(self):
        with patch("backend.core.generate_embeddings", return_value=None):
            response = self.client.post(
                "/api/claims/compare",
                json={
                    "left_claim": "The water reservoir is closed.",
                    "right_claim": "The water reservoir is open.",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["semantic_similarity"])
        self.assertTrue(response.json()["opposition_markers"])
        self.assertEqual(response.json()["relation"], "opposing")
        self.assertFalse(response.json()["model_available"])

    def test_louvain_finds_structural_groups_reproducibly(self):
        nodes = [{"id": f"n{i}"} for i in range(12)]
        edges = []
        for start in (0, 6):
            for left in range(start, start + 6):
                for right in range(left + 1, start + 6):
                    edges.append({"source": f"n{left}", "target": f"n{right}"})
        edges.append({"source": "n5", "target": "n6"})

        first, _ = core.detect_communities(nodes, edges, seed=42)
        second, _ = core.detect_communities(nodes, edges, seed=42)
        self.assertEqual(first, second)
        self.assertEqual(sorted(group["size"] for group in first), [6, 6])

    def test_timeline_and_coordination_endpoints_use_real_records(self):
        investigation = self.create_investigation()
        investigation_id = investigation["id"]
        published = datetime(2026, 12, 11, 10, tzinfo=timezone.utc)
        self.add_article(investigation_id, 1, published, [])
        self.add_article(investigation_id, 2, published + timedelta(minutes=30), [])
        timeline = self.client.get(
            f"/api/investigations/{investigation_id}/timeline"
        )
        indicators = self.client.get(
            f"/api/investigations/{investigation_id}/coordination-indicators"
        )
        self.assertEqual(timeline.status_code, 200)
        self.assertEqual(timeline.json()["dated_items"], 2)
        self.assertEqual(indicators.status_code, 200)
        self.assertIn("disclaimer", indicators.json())
        self.assertIsInstance(indicators.json()["repeated_claims"], list)
        self.assertIsInstance(indicators.json()["shared_entities"], list)

    def test_temporal_null_model_runs_exactly_1000_reproducible_shuffles(self):
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        articles = [
            {"published_at": (start + timedelta(minutes=minute)).isoformat(),
             "links": [reference], "text": f"Article description number {index}."}
            for index, (minute, reference) in enumerate((
                (0, "https://source.example/a"),
                (10, "https://source.example/a"),
                (180, "https://source.example/b"),
                (190, "https://source.example/b"),
            ))
        ]
        first = core.temporal_null_model(articles, seed=17)
        second = core.temporal_null_model(articles, seed=17)
        self.assertEqual(first["randomizations"], 1000)
        self.assertEqual(len(first["null_distribution"]), 1000)
        self.assertEqual(first["null_distribution"], second["null_distribution"])
        self.assertEqual(first["observed_clustering"], 1.0)
        self.assertGreater(len(set(first["null_distribution"])), 1)
        expected_p = (
            1 + sum(value >= first["observed_clustering"] for value in first["null_distribution"])
        ) / 1001
        self.assertEqual(first["empirical_p_value"], round(expected_p, 6))
        with self.assertRaises(ValueError):
            core.temporal_null_model(articles, randomizations=999)

    def test_temporal_analysis_endpoint_returns_exactly_1000_values(self):
        investigation = self.create_investigation()
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        for index, minute in enumerate((0, 10, 180, 190)):
            self.add_article(
                investigation["id"],
                index,
                (start + timedelta(minutes=minute)).isoformat(),
                [f"https://shared.example/source-{index // 2}"],
            )
        response = self.client.get(
            f"/api/investigations/{investigation['id']}/temporal-null-model"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["randomizations"], 1000)
        self.assertEqual(len(response.json()["null_distribution"]), 1000)

    def test_public_byline_and_account_reference_are_in_graph_with_provenance(self):
        investigation = self.create_investigation()
        self.add_article(
            investigation["id"],
            1,
            db.now_iso(),
            [],
            author="Public Byline Person",
            account_url="https://social.example/public-byline",
        )
        response = self.client.get(f"/api/investigations/{investigation['id']}")
        self.assertEqual(response.status_code, 200)
        graph = response.json()
        author = next(node for node in graph["nodes"] if node["type"] == "author")
        account = next(node for node in graph["nodes"] if node["type"] == "account")
        relationships = self.client.get(
            f"/api/investigations/{investigation['id']}/relationships"
        ).json()
        self.assertEqual(author["label"], "Public Byline Person")
        self.assertEqual(account["label"], "https://social.example/public-byline")
        self.assertIn("AUTHORS", {edge["type"] for edge in graph["edges"]})
        self.assertIn("IDENTIFIED_AS", {edge["type"] for edge in graph["edges"]})
        self.assertIn("AUTHORS", {row["relationship_type"] for row in relationships})
        self.assertIn("IDENTIFIED_AS", {
            row["relationship_type"] for row in relationships
        })

    def test_community_endpoint_returns_networkx_louvain_results(self):
        investigation = self.create_investigation()
        response = self.client.get(
            f"/api/investigations/{investigation['id']}/communities"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["algorithm"], "networkx-louvain")
        self.assertEqual(response.json()["seed"], 42)
        self.assertIsInstance(response.json()["communities"], list)

    def test_graph_has_no_duplicate_or_self_edges_and_findings_are_persisted(self):
        investigation = self.create_investigation()
        investigation_id = investigation["id"]
        published = datetime.now(timezone.utc)
        for index in range(3):
            self.add_article(
                investigation_id,
                index,
                published + timedelta(minutes=index),
                ["https://shared.example/report"] if index < 2 else [],
            )
        graph = self.client.get(
            f"/api/investigations/{investigation_id}/graph"
        ).json()
        edges = graph["edges"]
        edge_keys = set()
        for edge in edges:
            self.assertNotEqual(edge["source"], edge["target"])
            key = (edge["source"], edge["target"], edge["type"])
            reverse_key = (edge["target"], edge["source"], edge["type"])
            self.assertNotIn(key, edge_keys)
            self.assertNotIn(reverse_key, edge_keys)
            edge_keys.add(key)
        findings = self.client.get(
            f"/api/investigations/{investigation_id}/findings"
        ).json()
        self.assertGreaterEqual(len(findings), 1)
        self.assertTrue(all(finding["description"] for finding in findings))
        self.assertTrue(all(finding["limitations"] for finding in findings))

    def test_demo_has_ten_persisted_posts_and_explicit_synthetic_graph_edges(self):
        response = self.client.post("/api/demo")
        self.assertEqual(response.status_code, 200)
        investigation_id = response.json()["id"]
        posts = self.client.get(
            f"/api/investigations/{investigation_id}/social-posts"
        ).json()
        graph = self.client.get(f"/api/investigations/{investigation_id}/graph").json()
        self.assertEqual(len(posts), 10)
        self.assertTrue(all(post["synthetic"] == 1 for post in posts))
        self.assertTrue(all("[DEMO" in post["author_name"] for post in posts))
        self.assertEqual(sum(node["type"] == "social_post" for node in graph["nodes"]), 10)
        synthetic_edges = [edge for edge in graph["edges"] if edge["synthetic"]]
        self.assertTrue(any(edge["type"] == "POSTED" for edge in synthetic_edges))
        self.assertTrue(any(edge["type"] == "ASSERTS_CLAIM" for edge in synthetic_edges))

    def test_claim_dataset_splits_are_disjoint_balanced_and_metrics_are_computed(self):
        splits = load_splits()
        self.assertEqual({name: len(rows) for name, rows in splits.items()},
                         {"train": 12, "dev": 12, "test": 16})
        ids = [[row["pair_id"] for row in rows] for rows in splits.values()]
        self.assertEqual(len(set(ids[0] + ids[1] + ids[2])), 40)
        with patch("backend.core.generate_embeddings", return_value=None), patch(
            "backend.core.semantic_status",
            return_value={"error": "test fixture: model not loaded"},
        ):
            result = evaluate(write_reports=False)
        self.assertEqual(result["pair_count"], 40)
        self.assertEqual(result["test_category_counts"], {
            "same": 4, "paraphrase": 4, "opposing": 4, "unrelated": 4,
        })
        metrics = result["tfidf_baseline"]
        self.assertIsInstance(metrics["accuracy"], float)
        self.assertIsInstance(metrics["f1_macro"], float)
        self.assertEqual(sum(sum(row) for row in metrics["confusion_matrix"]), 16)
        self.assertIsNone(result["sentence_transformer"]["metrics"])

    def test_evaluation_report_endpoint_runs_and_returns_real_split_metrics(self):
        with tempfile.TemporaryDirectory(prefix="nexora-evaluation-test-") as report_dir:
            with patch("evaluation.evaluate_similarity.REPORTS_DIR", Path(report_dir)), patch(
                "backend.core.generate_embeddings", return_value=None
            ), patch(
                "backend.core.semantic_status",
                return_value={"error": "test fixture: model not loaded"},
            ):
                response = self.client.get("/api/evaluation/report")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["evaluation_split"], "test")
        self.assertEqual(response.json()["split_counts"]["test"], 16)

    def test_frontend_exposes_connected_analysis_controls(self):
        html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        javascript = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        for element_id in (
            "compare-claims-button", "refresh-communities",
            "run-temporal-analysis", "run-evaluation", "timeline-list",
            "social-post-list",
        ):
            self.assertIn(f'id="{element_id}"', html)
            self.assertIn(f'$("{element_id}")', javascript)


if __name__ == "__main__":
    unittest.main()
