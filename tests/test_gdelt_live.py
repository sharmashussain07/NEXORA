import os
import unittest

import httpx


@unittest.skipUnless(
    os.getenv("RUN_LIVE_GDELT_TEST") == "1",
    "Set RUN_LIVE_GDELT_TEST=1 to make a real external GDELT request.",
)
class LiveGdeltTests(unittest.TestCase):
    def test_real_gdelt_connectivity(self):
        from backend.config import GDELT_URL
        response = httpx.get(
            GDELT_URL,
            params={
                "query": "Nipah India",
                "mode": "ArtList",
                "format": "json",
                "maxrecords": 5,
                "startdatetime": "20261205000000",
                "enddatetime": "20261212235959",
            },
            headers={
                "Accept": "application/json",
                "User-Agent": "NexoraBot/0.1",
            },
            timeout=30,
        )
        self.assertEqual(
            response.status_code,
            200,
            f"Live GDELT returned HTTP {response.status_code}",
        )
        self.assertIn("json", response.headers.get("content-type", "").lower())
        payload = response.json()
        self.assertIsInstance(payload, dict)
