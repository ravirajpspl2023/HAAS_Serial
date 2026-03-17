"""
mqtt_publisher.py – Paho MQTT publisher with offline Redis buffering

Flow:
  1. Machine data ready → format as Ladder99 JSON
  2. If broker connected  → publish directly (QoS 1)
  3. If broker offline    → store in Redis List  haas:mqtt:pending
  4. On reconnect         → drain pending queue  → publish buffered msgs
  5. Pending queue TTL    → configurable (default 24h via EXPIRE)

Topics published (Ladder99 format):
  haas/<machine_id>/state
  haas/<machine_id>/production
  haas/<machine_id>/sweep        ← retained=True (LWT target)
"""
import json
import time
import threading
from typing import Optional, List, Dict, Any

import paho.mqtt.client as mqtt
import redis

from src import config, logger as log_module

log = log_module.get("mqtt_publisher")

# Redis key for offline buffer
PENDING_KEY = "haas:mqtt:pending"
# Max messages to buffer offline (protect Redis memory)
MAX_PENDING  = 10_000


class MQTTPublisher:

    def __init__(self):
        self._cfg         = config.mqtt()
        self._machine_id  = config.machine().get("id", "haas")
        self._client: Optional[mqtt.Client] = None
        self._redis: Optional[redis.Redis]  = None
        self._connected   = False
        self._running     = False
        self._drain_thread: Optional[threading.Thread] = None
        self._lock        = threading.Lock()

    # ── Lifecycle ────────────────────────────────────────────
    def start(self):
        self._running = True
        self._connect_redis()
        self._connect_broker()
        log.info("MQTT publisher started")

    def stop(self):
        self._running = False
        if self._client:
            # Publish offline sweep before disconnect
            offline_msg = self._build_offline_sweep()
            self._try_publish_direct(offline_msg)
            self._client.disconnect()
            self._client.loop_stop()
        log.info("MQTT publisher stopped")

    # ── Main publish entry point ──────────────────────────────
    def publish_messages(self, messages: List[Dict]):
        """
        Called from main pipeline with list of formatted MQTT messages.
        Each message: { "topic": str, "payload": dict, "retain": bool }
        """
        for msg in messages:
            if self._connected:
                success = self._try_publish_direct(msg)
                if not success:
                    self._buffer_offline(msg)
            else:
                self._buffer_offline(msg)

    # ── Direct publish ────────────────────────────────────────
    def _try_publish_direct(self, msg: Dict) -> bool:
        """Publish one message to broker. Returns True on success."""
        try:
            payload_str = json.dumps(msg["payload"], separators=(",", ":"))
            result = self._client.publish(
                topic   = msg["topic"],
                payload = payload_str,
                qos     = self._cfg.get("qos", 1),
                retain  = msg.get("retain", False),
            )
            if result.rc == mqtt.MQTT_ERR_SUCCESS:
                log.debug(f"MQTT → {msg['topic']}")
                return True
            else:
                log.warning(f"MQTT publish rc={result.rc} for {msg['topic']}")
                return False
        except Exception as e:
            log.error(f"MQTT direct publish failed: {e}")
            return False

    # ── Offline buffering (Redis List) ────────────────────────
    def _buffer_offline(self, msg: Dict):
        """Store message in Redis pending list when broker is offline."""
        if not self._redis:
            log.warning("MQTT offline buffer unavailable (no Redis)")
            return
        try:
            # Check buffer size limit
            current_len = self._redis.llen(PENDING_KEY)
            if current_len >= MAX_PENDING:
                # Drop oldest (LPOP) to make room
                self._redis.lpop(PENDING_KEY)
                log.warning(f"MQTT buffer full ({MAX_PENDING}) – dropped oldest message")

            # Push to right end of list
            self._redis.rpush(PENDING_KEY, json.dumps(msg))

            # Set / refresh TTL on the buffer key
            retain_s = self._cfg.get("offline_buffer_ttl_s", 86400)  # 24h default
            self._redis.expire(PENDING_KEY, retain_s)

            log.debug(f"Buffered offline: {msg['topic']} (queue={current_len + 1})")
        except Exception as e:
            log.error(f"Redis buffer failed: {e}")

    def _drain_pending(self):
        """
        After reconnect: publish all buffered messages from Redis list.
        Runs in a background thread to not block incoming data.
        """
        if not self._redis or not self._connected:
            return

        count = 0
        log.info("Draining offline MQTT buffer …")
        while self._connected:
            try:
                # LPOP – take from left (oldest first = FIFO)
                raw = self._redis.lpop(PENDING_KEY)
                if raw is None:
                    break  # queue empty
                msg = json.loads(raw)
                if not self._try_publish_direct(msg):
                    # Re-buffer at front if publish failed
                    self._redis.lpush(PENDING_KEY, raw)
                    break
                count += 1
            except Exception as e:
                log.error(f"Drain error: {e}")
                break

        if count:
            log.info(f"Drained {count} buffered messages")
        remaining = self._redis.llen(PENDING_KEY) if self._redis else 0
        if remaining:
            log.info(f"Remaining in buffer: {remaining}")

    # ── MQTT connection ───────────────────────────────────────
    def _connect_broker(self):
        cfg = self._cfg
        client_id = f"haas-mnet-{self._machine_id}"

        self._client = mqtt.Client(
            client_id = client_id,
            clean_session = cfg.get("clean_session", True),
        )

        # Auth
        user = cfg.get("username")
        pwd  = cfg.get("password")
        if user:
            self._client.username_pw_set(user, pwd)

        # TLS
        if cfg.get("tls", False):
            self._client.tls_set()

        # Last Will – offline sweep published automatically by broker on disconnect
        lwt_topic   = f"haas/{self._machine_id}/sweep"
        lwt_payload = json.dumps(self._build_offline_sweep()["payload"])
        self._client.will_set(lwt_topic, lwt_payload, qos=1, retain=True)

        # Callbacks
        self._client.on_connect    = self._on_connect
        self._client.on_disconnect = self._on_disconnect

        host = cfg.get("host", "localhost")
        port = int(cfg.get("port", 1883))
        keepalive = int(cfg.get("keepalive", 60))

        log.info(f"Connecting to MQTT broker {host}:{port} …")
        try:
            self._client.connect_async(host, port, keepalive)
            self._client.loop_start()
        except Exception as e:
            log.error(f"MQTT initial connect failed: {e} – will retry")
            self._connected = False
            self._schedule_reconnect()

    def _on_connect(self, client, userdata, flags, rc):
        if rc == 0:
            log.info("MQTT broker connected ✓")
            self._connected = True
            # Drain offline buffer in background
            t = threading.Thread(target=self._drain_pending, daemon=True)
            t.start()
        else:
            log.error(f"MQTT connect refused: rc={rc} ({_rc_string(rc)})")
            self._connected = False
            self._schedule_reconnect()

    def _on_disconnect(self, client, userdata, rc):
        self._connected = False
        if rc != 0:
            log.warning(f"MQTT unexpected disconnect rc={rc} – reconnecting …")
            self._schedule_reconnect()
        else:
            log.info("MQTT disconnected cleanly")

    def _schedule_reconnect(self):
        delay = self._cfg.get("reconnect_delay", 10)
        def _retry():
            time.sleep(delay)
            if self._running and not self._connected:
                log.info("MQTT reconnect attempt …")
                try:
                    host = self._cfg.get("host", "localhost")
                    port = int(self._cfg.get("port", 1883))
                    self._client.reconnect()
                except Exception as e:
                    log.error(f"MQTT reconnect error: {e}")
                    self._schedule_reconnect()
        threading.Thread(target=_retry, daemon=True).start()

    # ── Redis connection ──────────────────────────────────────
    def _connect_redis(self):
        r_cfg = config.redis()
        try:
            self._redis = redis.Redis(
                host     = r_cfg.get("host", "localhost"),
                port     = int(r_cfg.get("port", 6379)),
                db       = int(r_cfg.get("db", 0)),
                password = r_cfg.get("password"),
                decode_responses = True,
                socket_connect_timeout = 3,
            )
            self._redis.ping()
            log.info("MQTT publisher: Redis connected for offline buffer")
        except Exception as e:
            log.warning(f"MQTT publisher: Redis unavailable ({e}) – offline buffer disabled")
            self._redis = None

    # ── Helpers ───────────────────────────────────────────────
    def _build_offline_sweep(self) -> Dict:
        from src.mqtt_formatter import MQTTMessageBuilder
        builder = MQTTMessageBuilder(self._machine_id)
        return builder.build_offline_sweep()

    @property
    def is_connected(self) -> bool:
        return self._connected

    def pending_count(self) -> int:
        try:
            return self._redis.llen(PENDING_KEY) if self._redis else 0
        except Exception:
            return 0


# ── MQTT return code strings ─────────────────────────────────
def _rc_string(rc: int) -> str:
    return {
        1: "Unacceptable protocol version",
        2: "Client identifier rejected",
        3: "Server unavailable",
        4: "Bad username/password",
        5: "Not authorized",
    }.get(rc, f"Unknown rc={rc}")
