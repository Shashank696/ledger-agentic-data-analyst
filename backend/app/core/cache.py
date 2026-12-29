"""Thread-safe in-memory TTL cache for repeat dataset questions (saves API quota & latency)."""

import re
import threading
import time
from typing import Any, Dict, Optional, Tuple


def normalize_question(question: str) -> str:
    text = (question or "").strip().lower()
    text = re.sub(r"\s+", " ", text)
    return text.rstrip("?.!")


class QueryCache:
    def __init__(self, max_entries: int = 200, ttl_seconds: int = 900) -> None:
        self._max_entries = max_entries
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._store: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}

    def get(self, dataset_id: str, question: str) -> Optional[Dict[str, Any]]:
        key = (dataset_id, normalize_question(question))
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                return None
            expires_at, payload = entry
            if time.monotonic() > expires_at:
                del self._store[key]
                return None
            return dict(payload)

    def set(self, dataset_id: str, question: str, payload: Dict[str, Any]) -> None:
        key = (dataset_id, normalize_question(question))
        with self._lock:
            if len(self._store) >= self._max_entries:
                oldest_key = min(self._store.items(), key=lambda kv: kv[1][0])[0]
                del self._store[oldest_key]
            self._store[key] = (time.monotonic() + self._ttl, dict(payload))

    def invalidate_dataset(self, dataset_id: str) -> int:
        with self._lock:
            keys = [k for k in self._store if k[0] == dataset_id]
            for k in keys:
                del self._store[k]
            return len(keys)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


query_cache = QueryCache()
