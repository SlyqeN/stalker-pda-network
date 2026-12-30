"""
Сетевой TCP-клиент для подключения КПК к серверу (протокол ZPDA v1).

Поддерживает фоновый поток приёма кадров (_reader_loop): синхронные ответы
сопоставляются по Request ID, а асинхронные события Зоны (FLAG_EVENT: чат,
сигналы SOS, передвижение сталкеров, файлы) сразу передаются в callback.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from protocol import (
    CHANNEL_GLOBAL,
    CHANNEL_SOS,
    FLAG_BINARY,
    FLAG_EVENT,
    FLAG_NONE,
    FLAG_URGENT,
    ConnectionEOFError,
    Frame,
    Opcode,
    ProtocolError,
    format_hex_dump,
    recv_frame,
    sector_for_coords,
    send_frame,
)


@dataclass
class _PendingCall:
    event: threading.Event = field(default_factory=threading.Event)
    response: Frame | None = None
    error: Exception | None = None


@dataclass(slots=True)
class PacketLogEntry:
    """Запись о переданном/принятом кадре для встроенного HEX-инспектора КПК."""

    direction: str
    timestamp: str
    frame: Frame
    raw: bytes


class ZPDAClient:
    """Многопоточный TCP-клиент КПК Зоны (протокол ZPDA v1)."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 9191,
        timeout: float = 10.0,
        debug: bool = False,
        on_event: Callable[[Frame], None] | None = None,
        on_disconnect: Callable[[Exception], None] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.debug = debug
        self.on_event = on_event
        self.on_disconnect = on_disconnect

        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, _PendingCall] = {}
        self._next_req_id = 1
        self._reader_thread: threading.Thread | None = None
        self._closed = False

        self._log_lock = threading.Lock()
        self.packet_log: deque[PacketLogEntry] = deque(maxlen=80)
        self.last_rtt_ms: float = 0.0

    @property
    def connected(self) -> bool:
        return self._sock is not None and not self._closed

    def connect(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect((self.host, self.port))
        sock.settimeout(None)
        self._sock = sock
        self._closed = False

        self._reader_thread = threading.Thread(
            target=self._reader_loop,
            name="ZPDA-Client-Reader",
            daemon=True,
        )
        self._reader_thread.start()

    def close(self) -> None:
        self._closed = True
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        self._fail_all_pending(ConnectionEOFError("Клиент закрыл соединение"))
        if self._reader_thread is not None and self._reader_thread.is_alive():
            if threading.current_thread() is not self._reader_thread:
                self._reader_thread.join(timeout=1.5)

    def _record_packet(self, direction: str, frame: Frame, raw: bytes) -> None:
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        entry = PacketLogEntry(
            direction=direction,
            timestamp=ts,
            frame=frame,
            raw=raw,
        )
        with self._log_lock:
            self.packet_log.appendleft(entry)
        if self.debug:
            print(
                f"  [DEBUG {direction}] {frame.opcode_name()} "
                f"req={frame.req_id} | {format_hex_dump(raw)}",
                flush=True,
            )

    def get_packet_log(self) -> list[PacketLogEntry]:
        with self._log_lock:
            return list(self.packet_log)

    def _fail_all_pending(self, exc: Exception) -> None:
        with self._pending_lock:
            calls = list(self._pending.values())
            self._pending.clear()
        for call in calls:
            call.error = exc
            call.event.set()

    def _reader_loop(self) -> None:
        while not self._closed:
            sock = self._sock
            if sock is None:
                break
            try:
                frame, raw = recv_frame(sock)
            except (ConnectionEOFError, ProtocolError, OSError) as exc:
                if not self._closed:
                    self._fail_all_pending(exc)
                    if self.on_disconnect is not None:
                        self.on_disconnect(exc)
                break

            self._record_packet("RX", frame, raw)

            if frame.flags & FLAG_EVENT:
                if self.on_event is not None:
                    self.on_event(frame)
                continue

            with self._pending_lock:
                call = self._pending.pop(frame.req_id, None)
            if call is not None:
                call.response = frame
                call.event.set()

    def request(
        self,
        opcode: int,
        channel_id: int = 0,
        coord_x: int = 0,
        coord_y: int = 0,
        sector_id: int = 0,
        meta: bytes = b"",
        payload: bytes = b"",
        ttl: int = 0,
        flags: int = FLAG_NONE,
    ) -> tuple[Frame, float]:
        if self._sock is None or self._closed:
            raise ConnectionError("Нет подключения к серверу")

        call = _PendingCall()
        with self._pending_lock:
            req_id = self._next_req_id
            self._next_req_id += 1
            self._pending[req_id] = call

        frame = Frame(
            opcode=opcode,
            req_id=req_id,
            channel_id=channel_id,
            coord_x=coord_x,
            coord_y=coord_y,
            sector_id=sector_id,
            meta=meta,
            payload=payload,
            ttl=ttl,
            flags=flags,
        )

        t0 = time.perf_counter()
        try:
            with self._send_lock:
                if self._sock is None:
                    raise ConnectionError("Сокет уже закрыт")
                raw = send_frame(self._sock, frame)
                self._record_packet("TX", frame, raw)
        except Exception:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise

        if not call.event.wait(timeout=self.timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise TimeoutError(
                f"Таймаут ожидания ответа ({self.timeout:.1f} с)"
            )

        rtt_ms = (time.perf_counter() - t0) * 1000.0
        self.last_rtt_ms = rtt_ms
        if call.error is not None:
            raise call.error
        assert call.response is not None
        return call.response, rtt_ms

    # --- Высокоуровневые методы команд КПК ---

    def ping(self, text: str = "PING") -> tuple[Frame, float]:
        return self.request(Opcode.PING, payload=text.encode("utf-8"))

    def auth(
        self, callsign: str, faction: int, x: int = 500, y: int = 860
    ) -> tuple[Frame, float]:
        return self.request(
            Opcode.AUTH,
            channel_id=faction,
            coord_x=x,
            coord_y=y,
            sector_id=sector_for_coords(x, y),
            meta=callsign.encode("utf-8"),
        )

    def update_pos(
        self, x: int, y: int, status_text: str = ""
    ) -> tuple[Frame, float]:
        return self.request(
            Opcode.POS_UPDATE,
            coord_x=x,
            coord_y=y,
            sector_id=sector_for_coords(x, y),
            meta=status_text.encode("utf-8"),
        )

    def send_chat(
        self,
        text: str,
        channel_id: int = CHANNEL_GLOBAL,
        target: str = "",
    ) -> tuple[Frame, float]:
        meta = (
            json.dumps({"target": target}, ensure_ascii=False).encode("utf-8")
            if target
            else b""
        )
        return self.request(
            Opcode.CHAT_SEND,
            channel_id=channel_id,
            meta=meta,
            payload=text.encode("utf-8"),
        )

    def send_sos(
        self, text: str, x: int, y: int, ttl: int = 120
    ) -> tuple[Frame, float]:
        return self.request(
            Opcode.SOS_BEACON,
            channel_id=CHANNEL_SOS,
            coord_x=x,
            coord_y=y,
            sector_id=sector_for_coords(x, y),
            payload=text.encode("utf-8"),
            ttl=ttl,
            flags=FLAG_URGENT,
        )

    def respond_sos(self, marker_id: int) -> tuple[Frame, float]:
        meta = json.dumps({"marker_id": marker_id}).encode("utf-8")
        return self.request(Opcode.SOS_RESPOND, channel_id=CHANNEL_SOS, meta=meta)

    def add_marker(
        self,
        kind: str,
        title: str,
        x: int,
        y: int,
        ttl: int = 300,
    ) -> tuple[Frame, float]:
        meta = json.dumps(
            {"kind": kind, "title": title}, ensure_ascii=False
        ).encode("utf-8")
        return self.request(
            Opcode.MARKER_ADD,
            coord_x=x,
            coord_y=y,
            sector_id=sector_for_coords(x, y),
            meta=meta,
            ttl=ttl,
        )

    def del_marker(self, marker_id: int) -> tuple[Frame, float]:
        meta = json.dumps({"marker_id": marker_id}).encode("utf-8")
        return self.request(Opcode.MARKER_DEL, meta=meta)

    def get_world_snapshot(self) -> tuple[dict, Frame, float]:
        resp, rtt = self.request(Opcode.CONTACTS_LIST)
        data = json.loads(resp.payload.decode("utf-8")) if resp.payload else {}
        return data, resp, rtt

    def upload_file(
        self, filename: str, data: bytes, ttl: int = 0
    ) -> tuple[Frame, float]:
        return self.request(
            Opcode.FILE_UPLOAD,
            meta=filename.encode("utf-8"),
            payload=data,
            ttl=ttl,
            flags=FLAG_BINARY,
        )

    def download_file(self, file_id: int) -> tuple[Frame, float]:
        meta = json.dumps({"file_id": file_id}).encode("utf-8")
        return self.request(Opcode.FILE_DOWNLOAD, meta=meta)

    def list_files(self) -> tuple[list[dict], Frame, float]:
        resp, rtt = self.request(Opcode.FILE_LIST)
        items = json.loads(resp.payload.decode("utf-8")) if resp.payload else []
        return items, resp, rtt

    def get_stat(self) -> tuple[dict, Frame, float]:
        resp, rtt = self.request(Opcode.SERVER_STAT)
        data = json.loads(resp.payload.decode("utf-8")) if resp.payload else {}
        return data, resp, rtt

    def logout(self) -> tuple[Frame, float]:
        return self.request(Opcode.LOGOUT)
