"""
message_queue.py – Redis Streams-based message queue with retention
Uses Redis XADD + XTRIM + EXPIRE for configurable retention.

Each SHDR line is stored as a Redis Stream entry:
  Key:   haas:mnet:stream
  Entry: { machine_id, command, mtc_id, value, shdr_line, raw }

Retention is enforced two ways:
  1. MAXLEN trim (keep max N entries)  ← hot path
  2. Background thread trims by time   ← precise TTL
"""
import time
import json
import threading
from typing import Optional, List, Dict, Any
from datetime import datetime, timezone

import redis
from redis.exceptions import RedisError, ConnectionError

from src import config, logger as log_module

log = log_module.get("message_queue")


class MessageQueue:

    def __init__(self):
        self._cfg      = config.redis()
        self._client: Optional[redis.Redis] = None
        self._stream   = self._cfg.get("stream_key", "haas:mnet:stream")
        self._max_len  = self._cfg.get("max_stream_length", 50000)
        self._retain_ms= self._cfg.get("retention_ms", 3_600_000)  # default 1h
        self._running  = False
        self._trim_thread: Optional[threading.Thread] = None

    # ── Lifecycle ────────────────────────────────────────────
    def connect(self):
        cfg = self._cfg
        log.info(f"Connecting to Redis {cfg['host']}:{cfg['port']} …")
        self._client = redis.Redis(
            host     = cfg["host"],
            port     = int(cfg.get("port", 6379)),
            db       = int(cfg.get("db", 0)),
            password = cfg.get("password"),
            decode_responses = True,
            socket_connect_timeout = 5,
            socket_timeout         = 5,
        )
        self._client.ping()
        log.info("Redis connected OK")

        # Configure stream trim metadata
        self._ensure_stream()
        self._start_trim_thread()

    def disconnect(self):
        self._running = False
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
        log.info("Redis disconnected")

    # ── Write ────────────────────────────────────────────────
    def publish(
        self,
        machine_id: str,
        command:    str,
        mtc_id:     str,
        value:      str,
        shdr_line:  str,
        raw:        str = "",
    ) -> Optional[str]:
        """
        Add entry to Redis stream.
        Returns the stream entry ID (e.g. '1700000000000-0') or None on error.
        """
        if not self._client:
            return None
        try:
            entry_id = self._client.xadd(
                self._stream,
                {
                    "machine_id": machine_id,
                    "command":    command,
                    "mtc_id":     mtc_id,
                    "value":      value,
                    "shdr_line":  shdr_line,
                    "raw":        raw,
                    "ts_utc":     datetime.now(timezone.utc).isoformat(),
                },
                maxlen = self._max_len,
                approximate = True,     # ~MAXLEN for performance
            )
            log.debug(f"Queue ← {entry_id} | {mtc_id}={value}")
            return entry_id
        except RedisError as e:
            log.error(f"Redis XADD failed: {e}")
            return None

    # ── Read (for debugging / consumers) ─────────────────────
    def read_recent(self, count: int = 100) -> List[Dict[str, Any]]:
        """Read the last N entries from the stream."""
        if not self._client:
            return []
        try:
            raw = self._client.xrevrange(self._stream, count=count)
            return [{"id": eid, **fields} for eid, fields in raw]
        except RedisError as e:
            log.error(f"Redis XREVRANGE failed: {e}")
            return []

    def stream_length(self) -> int:
        try:
            return self._client.xlen(self._stream) if self._client else 0
        except RedisError:
            return 0

    # ── Retention trim thread ─────────────────────────────────
    def _start_trim_thread(self):
        self._running = True
        self._trim_thread = threading.Thread(
            target   = self._trim_loop,
            daemon   = True,
            name     = "redis-trim"
        )
        self._trim_thread.start()
        log.info(f"Stream retention: {self._retain_ms}ms / max {self._max_len} entries")

    def _trim_loop(self):
        """Every 60 seconds, delete entries older than retention_ms."""
        while self._running:
            time.sleep(60)
            try:
                self._trim_by_time()
            except Exception as e:
                log.warning(f"Trim error: {e}")

    def _trim_by_time(self):
        if not self._client:
            return
        cutoff_ms = int(time.time() * 1000) - self._retain_ms
        # Redis stream IDs are millisecond timestamps → trim everything older
        trimmed = self._client.xtrim(
            self._stream,
            minid = str(cutoff_ms),
        )
        if trimmed:
            log.debug(f"Trimmed {trimmed} old stream entries (retention={self._retain_ms}ms)")

    def _ensure_stream(self):
        """Create stream if it doesn't exist yet."""
        try:
            exists = self._client.exists(self._stream)
            if not exists:
                # Bootstrap with a dummy entry, then delete it
                eid = self._client.xadd(self._stream, {"_init": "1"})
                self._client.xdel(self._stream, eid)
                log.info(f"Stream '{self._stream}' initialised")
        except RedisError as e:
            log.warning(f"Stream init warning: {e}")

    # ── Connection health ─────────────────────────────────────
    def is_healthy(self) -> bool:
        try:
            return bool(self._client and self._client.ping())
        except Exception:
            return False

    def reconnect(self):
        log.info("Reconnecting to Redis …")
        delay = self._cfg.get("reconnect_delay", 5)
        while True:
            try:
                self.connect()
                return
            except Exception as e:
                log.error(f"Redis reconnect failed: {e}. Retry in {delay}s")
                time.sleep(delay)
