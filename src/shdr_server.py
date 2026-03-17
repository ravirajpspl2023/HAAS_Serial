"""
shdr_server.py – TCP SHDR server (Ladder99 / MTConnect Agent compatible)

MTConnect Agent connects here on port 7878.
We stream SHDR lines:  <timestamp>|<dataItemId>|<value>\n

Multiple agents can connect simultaneously.
On new connection: send all current values (snapshot) then stream live.
"""
import socket
import threading
import time
from typing import Dict, List, Set, Optional

from src import config, logger as log_module
from src.shdr_formatter import format_heartbeat, format_unavailable_all, ALL_DATA_ITEMS

log = log_module.get("shdr_server")


class SHDRServer:

    def __init__(self, device_prefix: str = ""):
        self._cfg           = config.shdr()
        self._device_prefix = device_prefix
        self._host          = self._cfg.get("host", "0.0.0.0")
        self._port          = int(self._cfg.get("port", 7878))
        self._heartbeat_s   = int(self._cfg.get("heartbeat_interval", 10))

        self._clients: Set[socket.socket] = set()
        self._client_lock   = threading.Lock()
        self._last_values: Dict[str, str] = {}   # mtc_id → last SHDR line
        self._running       = False
        self._server_sock: Optional[socket.socket] = None

    # ── Lifecycle ────────────────────────────────────────────
    def start(self):
        self._running = True
        t = threading.Thread(target=self._accept_loop, daemon=True, name="shdr-server")
        t.start()
        h = threading.Thread(target=self._heartbeat_loop, daemon=True, name="shdr-heartbeat")
        h.start()
        log.info(f"SHDR server listening on {self._host}:{self._port}")

    def stop(self):
        self._running = False
        if self._server_sock:
            try: self._server_sock.close()
            except Exception: pass
        with self._client_lock:
            for c in list(self._clients):
                try: c.close()
                except Exception: pass
            self._clients.clear()
        log.info("SHDR server stopped")

    # ── Broadcast ────────────────────────────────────────────
    def broadcast(self, shdr_line: str, mtc_id: str = ""):
        """Send one SHDR line to all connected agents."""
        if mtc_id:
            self._last_values[mtc_id] = shdr_line  # Save for new connections

        line_bytes = (shdr_line + "\n").encode("ascii")
        dead = []
        with self._client_lock:
            for sock in list(self._clients):
                try:
                    sock.sendall(line_bytes)
                except Exception:
                    dead.append(sock)
        for sock in dead:
            self._remove_client(sock)

    def broadcast_unavailable(self):
        """Called on machine disconnect – mark all items UNAVAILABLE."""
        for line in format_unavailable_all(ALL_DATA_ITEMS, self._device_prefix):
            self.broadcast(line)

    # ── Server loop ──────────────────────────────────────────
    def _accept_loop(self):
        self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._server_sock.bind((self._host, self._port))
            self._server_sock.listen(5)
        except OSError as e:
            log.error(f"Cannot bind SHDR port {self._port}: {e}")
            return

        while self._running:
            try:
                self._server_sock.settimeout(1.0)
                conn, addr = self._server_sock.accept()
                log.info(f"MTConnect Agent connected from {addr}")
                self._add_client(conn)
                # Send current snapshot to new client
                threading.Thread(
                    target=self._send_snapshot,
                    args=(conn,),
                    daemon=True
                ).start()
            except socket.timeout:
                continue
            except Exception as e:
                if self._running:
                    log.error(f"Accept error: {e}")

    def _send_snapshot(self, sock: socket.socket):
        """On new agent connect, send all last-known values first."""
        lines = list(self._last_values.values())
        if not lines:
            # Send all UNAVAILABLE if no data yet
            lines = format_unavailable_all(ALL_DATA_ITEMS, self._device_prefix)
        try:
            for line in lines:
                sock.sendall((line + "\n").encode("ascii"))
        except Exception as e:
            log.debug(f"Snapshot send error: {e}")
            self._remove_client(sock)

    def _heartbeat_loop(self):
        """Send |PONG| heartbeat to keep TCP connections alive."""
        while self._running:
            time.sleep(self._heartbeat_s)
            hb = format_heartbeat()
            self.broadcast(hb)

    def _add_client(self, sock: socket.socket):
        with self._client_lock:
            self._clients.add(sock)
        log.debug(f"Clients connected: {len(self._clients)}")

    def _remove_client(self, sock: socket.socket):
        with self._client_lock:
            self._clients.discard(sock)
        try: sock.close()
        except Exception: pass
        log.info(f"Agent disconnected. Remaining: {len(self._clients)}")

    @property
    def client_count(self) -> int:
        return len(self._clients)
