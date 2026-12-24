"""Thread-safe bounded LRU ETag cache for HTTP 304 conditional GET requests."""

from __future__ import annotations

import copy
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple
from urllib.parse import urlencode

from .verification import SignatureReceipt

__all__ = ["ETagCacheEntry", "ETagCache"]


@dataclass
class ETagCacheEntry:
    """Cached representation of a 200 GET response that carried an ``ETag``."""

    etag: str
    body: Any
    raw_body: Optional[bytes]
    headers: Dict[str, str]
    signature_receipt: Optional[SignatureReceipt] = None


class ETagCache:
    """Bounded, thread-safe in-memory cache mapping GET requests to ETag entries."""

    def __init__(self, max_entries: int = 256) -> None:
        if max_entries < 0:
            raise ValueError("max_entries must be >= 0")
        self._max_entries = int(max_entries)
        self._lock = threading.RLock()
        self._entries: "OrderedDict[str, ETagCacheEntry]" = OrderedDict()
        self._hits = 0
        self._misses = 0

    @staticmethod
    def make_key(method: str, url: str, params: Optional[Mapping[str, Any]] = None) -> str:
        """Build a deterministic cache key independent of query dict insertion order."""
        normalized_method = method.upper()
        if not params:
            return f"{normalized_method} {url}"
        items: list[Tuple[str, str]] = []
        for k in sorted(params.keys(), key=str):
            v = params[k]
            if v is None:
                continue
            if isinstance(v, (list, tuple)):
                for sub in v:
                    items.append((str(k), str(sub)))
            else:
                items.append((str(k), str(v)))
        query = urlencode(items)
        return f"{normalized_method} {url}?{query}" if query else f"{normalized_method} {url}"

    def get(self, key: str) -> Optional[ETagCacheEntry]:
        """Retrieve a cached entry (without mutating hit counters)."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def record_hit(self, key: str) -> Optional[ETagCacheEntry]:
        """Record a 304 Not Modified cache hit and return a defensive copy of the body."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            self._hits += 1
            return ETagCacheEntry(
                etag=entry.etag,
                body=copy.deepcopy(entry.body),
                raw_body=entry.raw_body,
                headers=dict(entry.headers),
                signature_receipt=entry.signature_receipt,
            )

    def record_miss(self) -> None:
        with self._lock:
            self._misses += 1

    def set(self, key: str, entry: ETagCacheEntry) -> None:
        """Store or update a cached response entry, evicting oldest if at capacity."""
        if self._max_entries <= 0:
            return
        stored = ETagCacheEntry(
            etag=entry.etag,
            body=copy.deepcopy(entry.body),
            raw_body=entry.raw_body,
            headers=dict(entry.headers),
            signature_receipt=entry.signature_receipt,
        )
        with self._lock:
            self._entries[key] = stored
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        """Remove all cached entries and reset counters."""
        with self._lock:
            self._entries.clear()
            self._hits = 0
            self._misses = 0

    @property
    def stats(self) -> Dict[str, int]:
        """Return a snapshot of cache hit/miss/entry counts."""
        with self._lock:
            return {
                "hits": self._hits,
                "misses": self._misses,
                "entries": len(self._entries),
                "max_entries": self._max_entries,
            }
