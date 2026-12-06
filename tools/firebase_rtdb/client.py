"""REST client for HALO Firebase Realtime Database nodes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_DB_URL = "https://kinetix-cc733-default-rtdb.europe-west1.firebasedatabase.app"
DEFAULT_HTTP_TIMEOUT_S = 15.0
DEFAULT_HTTP_RETRIES = 3

TIMELINE_SUBPATH_NODES = frozenset({"device_stats", "locations"})
DIRECT_MONTH_NODES = frozenset({"biometrics", "raw_ecg", "raw_imu", "raw_bioz", "raw_mag"})


@dataclass(frozen=True)
class TimelineRecord:
    """One timestamp-keyed (`t_<ms>`) entry fetched from a Firebase RTDB month bucket."""

    key: str
    ts_ms: int
    month: str
    payload: Any


def month_buckets_utc(since_ms: int, until_ms: int) -> list[str]:
    """Return sorted `YYYY-MM` UTC month strings spanning `[since_ms, until_ms]`."""
    start_dt = datetime.fromtimestamp(max(0, since_ms) / 1000.0, tz=timezone.utc)
    end_dt = datetime.fromtimestamp(max(since_ms, until_ms) / 1000.0, tz=timezone.utc)
    year, month = start_dt.year, start_dt.month
    buckets: list[str] = []
    while (year, month) <= (end_dt.year, end_dt.month):
        buckets.append(f"{year:04d}-{month:02d}")
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return buckets


def parse_timeline_key(key: str) -> int | None:
    """Extract integer milliseconds from a `t_<ms>` RTDB key, or return None."""
    if not key.startswith("t_"):
        return None
    raw = key[2:]
    if not raw.isdigit():
        return None
    return int(raw)


class FirebaseRtdbClient:
    """Thin `urllib.request` client for querying HALO Firebase RTDB trees."""

    def __init__(
        self,
        db_url: str = DEFAULT_DB_URL,
        auth_token: str | None = None,
        timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
        retries: int = DEFAULT_HTTP_RETRIES,
    ) -> None:
        """Initialize client with base RTDB URL, retry count, and optional auth token."""
        self.db_url = db_url.rstrip("/")
        self.auth_token = auth_token if auth_token is not None else os.environ.get("FIREBASE_AUTH_TOKEN")
        self.timeout_s = timeout_s
        self.retries = max(1, retries)

    def _build_url(self, clean_path: str) -> str:
        """Build full `.json` endpoint URL with optional `auth` query parameter."""
        url = f"{self.db_url}/{clean_path}.json"
        if self.auth_token:
            url = f"{url}?{urllib.parse.urlencode({'auth': self.auth_token})}"
        return url

    def get_json(self, path: str) -> Any:
        """Fetch `<db_url>/<path>.json` with retries on transient TLS/network drops."""
        clean = path.strip("/")
        url = self._build_url(clean)
        headers = {"Accept": "application/json", "Connection": "close"}
        last_err: Exception | None = None
        for attempt in range(1, self.retries + 1):
            request = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                    body = response.read().decode("utf-8")
                return json.loads(body) if body else None
            except urllib.error.HTTPError as error:
                if error.code < 500:
                    raise ConnectionError(f"Firebase HTTP {error.code} on /{clean}.json") from error
                last_err = error
            except (urllib.error.URLError, ssl.SSLError, TimeoutError, OSError) as error:
                last_err = error
            if attempt < self.retries:
                time.sleep(0.4 * attempt)
        raise ConnectionError(f"Firebase request failed on /{clean}.json: {last_err}") from last_err

    def fetch_firmware(self, device_id: str) -> dict[str, Any] | None:
        """Fetch `devices/<device_id>/firmware` metadata object."""
        data = self.get_json(f"devices/{device_id}/firmware")
        return data if isinstance(data, dict) else None

    def fetch_latest(self, node: str, device_id: str) -> dict[str, Any] | None:
        """Fetch `<node>/<device_id>/latest` snapshot object."""
        data = self.get_json(f"{node}/{device_id}/latest")
        return data if isinstance(data, dict) else None

    def fetch_month_records(self, node: str, device_id: str, month: str) -> list[TimelineRecord]:
        """Fetch all `t_<ms>` entries under one `YYYY-MM` bucket for `node`."""
        if node in TIMELINE_SUBPATH_NODES:
            path = f"{node}/{device_id}/timeline/{month}"
        elif node in DIRECT_MONTH_NODES:
            path = f"{node}/{device_id}/{month}"
        else:
            raise ValueError(f"Unsupported timeline node: {node!r}")
        raw = self.get_json(path)
        if not isinstance(raw, dict):
            return []
        records: list[TimelineRecord] = []
        for key, payload in raw.items():
            ts_ms = parse_timeline_key(key)
            if ts_ms is not None:
                records.append(TimelineRecord(key=key, ts_ms=ts_ms, month=month, payload=payload))
        records.sort(key=lambda item: (item.ts_ms, item.key))
        return records

    def fetch_timeline(
        self,
        node: str,
        device_id: str,
        since_ms: int,
        until_ms: int,
    ) -> list[TimelineRecord]:
        """Fetch chronologically sorted records with `ts_ms >= since_ms` across UTC months."""
        records: list[TimelineRecord] = []
        for month in month_buckets_utc(since_ms, until_ms):
            for record in self.fetch_month_records(node, device_id, month):
                if record.ts_ms >= since_ms:
                    records.append(record)
        records.sort(key=lambda item: (item.ts_ms, item.key))
        return records

    def count_epoch_leaks(self, node: str, device_id: str) -> int:
        """Count pre-sync `1970-01` records leaked when LTE time sync was unavailable."""
        if node not in TIMELINE_SUBPATH_NODES and node not in DIRECT_MONTH_NODES:
            return 0
        return len(self.fetch_month_records(node, device_id, "1970-01"))
