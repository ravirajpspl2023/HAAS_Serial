"""
serial_reader.py – MNET Serial communication with Haas machine
Sends Q-commands (e.g. Q500) and reads responses via pyserial
"""
import time
import threading
from typing import Optional, Callable
import serial
import serial.tools.list_ports
import re

from src import config, logger as log_module

log = log_module.get("serial_reader")


class MNETSerialReader:
    """
    Continuously polls Haas machine over MNET serial (DB25→USB).
    Calls on_data(command, raw_response) for every successful read.
    Calls on_error(exc) on connection failures (auto-reconnects).
    """

    def __init__(
        self,
        on_data: Callable[[str, str], None],
        on_error: Optional[Callable[[Exception], None]] = None,
        on_cycle_done: Optional[Callable[[], None]] = None,
    ):
        self._on_data       = on_data
        self._on_error      = on_error or (lambda e: None)
        self._on_cycle_done = on_cycle_done or (lambda: None)
        self._cfg      = config.serial()
        self._poll_cfg = config.polling()
        self._ser: Optional[serial.Serial] = None
        self._running   = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    # ── Public API ───────────────────────────────────────────
    def start(self):
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True, name="mnet-reader")
        self._thread.start()
        log.info("MNET serial reader thread started")

    def stop(self):
        self._running = False
        self._close()
        if self._thread:
            self._thread.join(timeout=5)
        log.info("MNET serial reader stopped")

    # ── Internal ─────────────────────────────────────────────
    def _run(self):
        while self._running:
            try:
                self._connect()
                self._poll_loop()
            except serial.SerialException as e:
                log.error(f"Serial error: {e}")
                self._on_error(e)
                self._close()
                delay = self._cfg.get("reconnect_delay", 5)
                log.info(f"Reconnecting in {delay}s …")
                time.sleep(delay)
            except Exception as e:
                log.exception(f"Unexpected error in reader: {e}")
                self._on_error(e)
                time.sleep(2)

    def _connect(self):
        self._close()

        # FIX 1: Use port and baud_rate from config (not hardcoded values)
        port    = self._cfg["port"]
        baud    = self._cfg.get("baud_rate", 115200)
        timeout = self._cfg.get("timeout", 2.0)

        log.info(f"Connecting to {port} @ {baud} baud …")
        self._ser = serial.Serial(
            port     = port,           # FIX 1: was hardcoded '/dev/ttyUSB0'
            baudrate = baud,           # FIX 1: was hardcoded 115200
            bytesize = serial.EIGHTBITS,
            parity   = serial.PARITY_NONE,
            stopbits = serial.STOPBITS_ONE,
            timeout  = timeout,
            xonxoff  = True,
        )
        log.info(f"Serial port {port} opened successfully")

        # Drain any stale data
        time.sleep(0.2)
        self._ser.reset_input_buffer()

    def _poll_loop(self):
        commands   = self._poll_cfg.get("commands", ["Q500"])
        interval_s = self._poll_cfg.get("interval_ms", 1000) / 1000.0

        while self._running:
            cycle_start = time.monotonic()

            for cmd in commands:
                if not self._running:
                    break
                response = self._send_command(cmd)
                if response is not None:
                    self._on_data(cmd, response)

            elapsed = time.monotonic() - cycle_start
            sleep_time = max(0, interval_s - elapsed)

            # All commands done for this cycle → notify main pipeline
            try:
                self._on_cycle_done()
            except Exception as e:
                log.warning(f"on_cycle_done error: {e}")

            time.sleep(sleep_time)

    def _send_command(self, command: str) -> Optional[str]:
        """
        MNET protocol: send  Q500\r\n  → read until '>' prompt or timeout.
        The '>' prompt means machine is ready / response complete.
        """
        if not self._ser or not self._ser.is_open:
            return None

        # FIX 2: Removed leading dot — Haas does NOT want '.Q500', only 'Q500'
        full_cmd = f"{command}\r\n"

        try:
            with self._lock:
                self._ser.write(full_cmd.encode("ascii"))
                self._ser.flush()

                # FIX 3: Small initial wait so machine has time to start replying
                time.sleep(0.1)

                # Read response – stop early when '>' prompt is received
                response_bytes = b""
                deadline = time.monotonic() + self._cfg.get("timeout", 2.0)
                while time.monotonic() < deadline:
                    if self._ser.in_waiting:
                        response_bytes += self._ser.read(self._ser.in_waiting)
                        # FIX 3: '>' is the Haas "ready" signal — stop reading immediately
                        if b">" in response_bytes:
                            break
                        time.sleep(0.02)   # FIX 3: tighter poll (was 0.05)
                    else:
                        if response_bytes:
                            break
                        time.sleep(0.02)   # FIX 3: tighter poll (was 0.05)

            raw = response_bytes.decode("ascii", errors="ignore").strip()

            # Strip the trailing '>' prompt from the response before returning
            if raw.endswith(">"):
                raw = raw[:-1].strip()

            raw = re.sub(r'[\x00-\x1f\x7f]', '', raw).strip()
            log.debug(f"CMD {command!r} → {raw!r}")
            return raw if raw else None

        except serial.SerialException:
            raise  # Let caller handle reconnect
        except Exception as e:
            log.warning(f"Error sending {command}: {e}")
            return None

    def _close(self):
        if self._ser and self._ser.is_open:
            try:
                self._ser.close()
                log.info("Serial port closed")
            except Exception:
                pass
        self._ser = None

    # ── Utility ──────────────────────────────────────────────
    @staticmethod
    def list_ports() -> list:
        return [(p.device, p.description) for p in serial.tools.list_ports.comports()]