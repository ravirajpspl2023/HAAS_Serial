"""
main.py – Haas MNET Serial Adapter  (v2 – with MQTT Publisher)
Run from project root:  python main.py

Works on Windows (COM3) and Linux/RPi (/dev/ttyUSB0)
"""
import os
import sys

# ── Fix import path ──────────────────────────────────────────
# main.py cha folder project root mhanje
# src/ folder tya folder madhe pahije
ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
# ─────────────────────────────────────────────────────────────

import time
import signal
import threading
from typing import Optional

from src import config as cfg_module
from src import logger as log_module
from src.serial_reader  import MNETSerialReader
from src.data_parser    import parse as parse_response
from src.shdr_formatter import format_shdr
from src.message_queue  import MessageQueue
from src.shdr_server    import SHDRServer
from src.mqtt_formatter import MQTTMessageBuilder
from src.mqtt_publisher import MQTTPublisher

# ── Bootstrap logging ────────────────────────────────────────
log_module.setup("haas-mnet")
log = log_module.get("haas-mnet")


class HaasAdapter:

    def __init__(self):
        self._machine_id   = cfg_module.machine().get("id", "haas")
        self._queue        = MessageQueue()
        self._shdr_srv     = SHDRServer(device_prefix=self._machine_id)
        self._mqtt_pub     = MQTTPublisher()
        self._mqtt_builder = MQTTMessageBuilder(machine_id=self._machine_id)
        self._reader: Optional[MNETSerialReader] = None
        self._running      = False
        self._cycle_lock   = threading.Lock()
        self._last_data_ts: float = 0.0

    # ── Lifecycle ────────────────────────────────────────────
    def start(self):
        log.info("=" * 60)
        log.info(f"Haas MNET Adapter v2  –  machine: {self._machine_id}")
        log.info("=" * 60)

        self._connect_redis()

        if cfg_module.shdr().get("enabled", True):
            self._shdr_srv.start()

        if cfg_module.mqtt().get("enabled", True):
            self._mqtt_pub.start()

        self._reader = MNETSerialReader(
            on_data       = self._on_data,
            on_error      = self._on_serial_error,
            on_cycle_done = self._on_cycle_done,
        )
        self._reader.start()

        self._running = True
        threading.Thread(
            target=self._watchdog_loop, daemon=True, name="watchdog"
        ).start()

        log.info("Adapter running – waiting for machine data …")

    def stop(self):
        log.info("Shutting down …")
        self._running = False
        if self._reader:
            self._reader.stop()
        self._shdr_srv.stop()
        self._mqtt_pub.stop()
        self._queue.disconnect()
        log.info("Adapter stopped.")

    def wait(self):
        try:
            while self._running:
                time.sleep(1)
        except KeyboardInterrupt:
            log.info("KeyboardInterrupt – stopping …")
        finally:
            self.stop()

    # ── Data pipeline ─────────────────────────────────────────
    def _on_data(self, command: str, raw_response: str):
        self._last_data_ts = time.monotonic()

        items = parse_response(command, raw_response)
        if not items:
            log.debug(f"No parse – cmd={command} raw={raw_response!r}")
            return

        for item in items:
            # 1. SHDR → MTConnect Agent
            shdr_line = format_shdr(item, device_prefix=self._machine_id)
            self._shdr_srv.broadcast(shdr_line, mtc_id=item.mtc_id)

            # 2. Redis Stream
            if self._queue.is_healthy():
                self._queue.publish(
                    machine_id=self._machine_id,
                    command=command,
                    mtc_id=item.mtc_id,
                    value=item.value,
                    shdr_line=shdr_line,
                    raw=item.raw,
                )
            else:
                log.warning("Redis unhealthy – skipping stream publish")

            # 3. Accumulate for MQTT grouping
            with self._cycle_lock:
                self._mqtt_builder.ingest(item)

            log.info(f"DATA  {item.mtc_id:25s} = {item.value}")

    def _on_cycle_done(self):
        with self._cycle_lock:
            messages = self._mqtt_builder.build_messages()
            self._mqtt_builder.reset()

        if messages and cfg_module.mqtt().get("enabled", True):
            self._mqtt_pub.publish_messages(messages)
            topics = [m["topic"].split("/")[-1] for m in messages]
            log.debug(f"MQTT published: {topics}")

    def _on_serial_error(self, exc: Exception):
        log.error(f"Serial lost: {exc}")
        self._shdr_srv.broadcast_unavailable()
        if cfg_module.mqtt().get("enabled", True):
            offline = self._mqtt_builder.build_offline_sweep()
            self._mqtt_pub.publish_messages([offline])

    # ── Redis ────────────────────────────────────────────────
    def _connect_redis(self):
        while True:
            try:
                self._queue.connect()
                return
            except Exception as e:
                delay = cfg_module.redis().get("reconnect_delay", 5)
                log.error(f"Redis failed: {e}. Retry {delay}s …")
                time.sleep(delay)

    # ── Watchdog ─────────────────────────────────────────────
    def _watchdog_loop(self):
        cfg       = cfg_module.watchdog()
        interval  = cfg.get("check_interval", 30)
        max_stale = cfg.get("max_stale_data_s", 60)

        while self._running:
            time.sleep(interval)

            if not self._queue.is_healthy():
                log.warning("Watchdog: Redis unhealthy – reconnecting …")
                try:
                    self._queue.reconnect()
                except Exception as e:
                    log.error(f"Redis reconnect error: {e}")

            if self._last_data_ts > 0:
                stale = time.monotonic() - self._last_data_ts
                if stale > max_stale:
                    log.warning(f"No data for {stale:.0f}s (max={max_stale}s)")

            log.info(
                f"Watchdog OK  | redis={self._queue.stream_length()}"
                f" | agents={self._shdr_srv.client_count}"
                f" | mqtt={'UP' if self._mqtt_pub.is_connected else 'DOWN'}"
                f" | pending={self._mqtt_pub.pending_count()}"
            )


# ── Signal handling ──────────────────────────────────────────
_adapter: Optional[HaasAdapter] = None

def _handle_signal(sig, frame):
    log.info(f"Signal {sig} – stopping …")
    if _adapter:
        _adapter.stop()
    sys.exit(0)


def main():
    global _adapter
    signal.signal(signal.SIGINT,  _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    _adapter = HaasAdapter()
    _adapter.start()
    _adapter.wait()


if __name__ == "__main__":
    main()
