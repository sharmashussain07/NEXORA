import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
DB_PATH = Path(os.getenv("VYRON_DB_PATH", str(ROOT / "vyron.db"))).resolve()

GDELT_URL = os.getenv(
    "VYRON_GDELT_URL",
    "https://api.gdeltproject.org/api/v2/doc/doc",
)
HTTP_TIMEOUT = float(os.getenv("VYRON_HTTP_TIMEOUT", "20"))
COLLECTION_CACHE_TTL = int(os.getenv("VYRON_COLLECTION_CACHE_TTL", "300"))
COLLECTION_MAX_RESULTS = int(os.getenv("VYRON_COLLECTION_MAX_RESULTS", "8"))
COLLECTION_REQUEST_INTERVAL = max(
    5.0,
    float(os.getenv("VYRON_COLLECTION_REQUEST_INTERVAL", "5.0")),
)
GDELT_MAX_RETRIES = int(os.getenv("VYRON_GDELT_MAX_RETRIES", "3"))
RSS_FEEDS = [
    feed.strip()
    for feed in os.getenv("VYRON_RSS_FEEDS", "").split(",")
    if feed.strip()
]

