"""
Многопоточный TCP-сервер сети КПК Зоны (протокол ZPDA v1).

Реализует сокеты Беркли/Winsock (AF_INET, SOCK_STREAM):
socket() -> setsockopt(SO_REUSEADDR) -> bind() -> listen(64) -> accept().
Каждый подключённый КПК обслуживается в отдельном потоке, фоновый поток
TTL-Reaper очищает просроченные метки/SOS и уведомляет всех участников.
"""

from __future__ import annotations

import argparse
import json
import random
import socket
import sys
import threading
import time
from datetime import datetime

from protocol import (
    CHANNEL_GLOBAL,
    CHANNEL_PRIVATE,
    CHANNEL_SOS,
    FACTIONS,
    FLAG_BINARY,
    FLAG_EVENT,
    FLAG_HAS_TTL,
    FLAG_RESPONSE,
    FLAG_URGENT,
    PROTOCOL_VERSION,
    SECTORS,
    ConnectionEOFError,
    Frame,
    Opcode,
    ProtocolError,
    Status,
    format_hex_dump,
    recv_frame,
    sector_for_coords,
    send_frame,
)
from world_state import ZoneWorldState


def _detect_local_ip() -> str:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("8.8.8.8", 80))
        return str(probe.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


class ClientSession:
    """Сессия одного подключённого КПК с потокобезопасной отправкой кадров."""

    def __init__(
        self,
        sock: socket.socket,
        addr: tuple[str, int],
        server: ZPDAServer,
    ) -> None:
        self.sock = sock
        self.addr = addr
        self._server = server
        self._send_lock = threading.Lock()
        self.closed = False
        self.callsign: str | None = None
        self.faction: int = 1

    def send(self, frame: Frame) -> bytes:
        with self._send_lock:
            if self.closed:
                raise OSError("Сокет сессии уже закрыт")
            raw = send_frame(self.sock, frame)
            self._server.record_outbound(len(raw))
            if self._server.debug:
                self._server.log(
                    f"[TX -> {self.addr[0]}:{self.addr[1]}] "
                    f"{frame.opcode_name()} st={frame.status_name()} "
                    f"req={frame.req_id} | {format_hex_dump(raw)}"
                )
            return raw

    def close(self, graceful: bool = False) -> None:
        with self._send_lock:
            if not self.closed:
                self.closed = True
                if graceful:
                    try:
                        self.sock.shutdown(socket.SHUT_WR)
                        self.sock.settimeout(0.15)
                        while self.sock.recv(1024):
                            pass
                    except OSError:
                        pass
                try:
                    self.sock.close()
                except OSError:
                    pass


class ZPDAServer:
    """Многопоточный TCP-сервер сети КПК Зоны на базе протокола ZPDA v1."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 9191,
        debug: bool = False,
        quiet: bool = False,
        alife: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self.debug = debug
        self.quiet = quiet
        self.alife = alife

        self.world = ZoneWorldState()
        self._listen_sock: socket.socket | None = None
        self._stop_event = threading.Event()
        self._accept_thread: threading.Thread | None = None
        self._reaper_thread: threading.Thread | None = None
        self._alife_thread: threading.Thread | None = None
        self._log_lock = threading.Lock()
        self._metrics_lock = threading.Lock()
        self._sessions_lock = threading.Lock()
        self._sessions: set[ClientSession] = set()

        self.started_at = 0.0
        self.active_clients = 0
        self.total_connections = 0
        self.total_requests = 0
        self.bytes_in = 0
        self.bytes_out = 0

    def log(self, message: str) -> None:
        if self.quiet:
            return
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        with self._log_lock:
            print(f"[{ts}] {message}", flush=True)

    def record_outbound(self, size: int) -> None:
        with self._metrics_lock:
            self.bytes_out += size

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.port))
        sock.listen(socket.SOMAXCONN)
        sock.settimeout(1.0)

        self._listen_sock = sock
        self.port = int(sock.getsockname()[1])
        self.started_at = time.monotonic()
        self._stop_event.clear()

        self._reaper_thread = threading.Thread(
            target=self._ttl_reaper_loop,
            name="ZPDA-TTL-Reaper",
            daemon=True,
        )
        self._reaper_thread.start()

        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name="ZPDA-Accept",
            daemon=True,
        )
        self._accept_thread.start()

        if self.alife:
            self._init_alife_npcs()
            self._alife_thread = threading.Thread(
                target=self._alife_loop,
                name="ZPDA-ALife",
                daemon=True,
            )
            self._alife_thread.start()

        self.log(
            f"Сервер КПК Зоны (ZPDA v{PROTOCOL_VERSION}) запущен на "
            f"{self.host}:{self.port}"
        )
        if self.host == "0.0.0.0":
            lan_ip = _detect_local_ip()
            self.log(
                f"Локально: 127.0.0.1:{self.port} | "
                f"Удалённо (LAN): {lan_ip}:{self.port}"
            )

    def serve_forever(self) -> None:
        if self._listen_sock is None:
            self.start()
        try:
            while not self._stop_event.is_set():
                time.sleep(0.3)
        except KeyboardInterrupt:
            self.log("Остановка сервера по Ctrl+C...")
        finally:
            self.stop()

    def stop(self) -> None:
        self._stop_event.set()
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except OSError:
                pass
            self._listen_sock = None

        with self._sessions_lock:
            sessions = list(self._sessions)
        for sess in sessions:
            sess.close()

        for th in (self._accept_thread, self._reaper_thread, self._alife_thread):
            if th is not None:
                th.join(timeout=2.0)

    def _init_alife_npcs(self) -> None:
        self.world.register_stalker(
            "Сидорович", 1, 470, 885, session=None,
            status_text="Бункер, торговля", is_npc=True,
        )
        self.world.register_stalker(
            "Бармен", 1, 505, 485, session=None,
            status_text="Бар «100 рентген»", is_npc=True,
        )
        self.world.register_stalker(
            "Сахаров", 4, 235, 355, session=None,
            status_text="Бункер на Янтаре", is_npc=True,
        )

    def _alife_loop(self) -> None:
        """Опциональная симуляция живых сталкеров Зоны для наглядности."""
        phrases = [
            ("Сидорович", 1, 470, 885, "На Кордоне тихо. Заноси хабар, не жмись!"),
            (
                "Бармен", 1, 505, 485,
                "Народ, у кого свежие замеры по Янтарю — кидайте в сеть.",
            ),
            (
                "Сахаров", 4, 235, 355,
                "Датчики фиксируют всплеск активности на западе Янтаря.",
            ),
        ]
        idx = 0
        while not self._stop_event.wait(12.0):
            name, fac, x, y, text = phrases[idx % len(phrases)]
            idx += 1
            sec = sector_for_coords(x, y)
            ev = Frame(
                opcode=Opcode.CHAT_SEND,
                channel_id=CHANNEL_GLOBAL,
                coord_x=x + random.randint(-12, 12),
                coord_y=y + random.randint(-12, 12),
                sector_id=sec,
                meta=json.dumps(
                    {"sender": name, "faction": fac}, ensure_ascii=False
                ).encode("utf-8"),
                payload=text.encode("utf-8"),
                flags=FLAG_EVENT,
            )
            self._broadcast(ev, self.world.all_sessions())

    def _ttl_reaper_loop(self) -> None:
        while not self._stop_event.wait(1.0):
            removed = self.world.cleanup_expired()
            for marker in removed:
                self.log(
                    f"[TTL] Истёк срок метки #{marker.marker_id} "
                    f"({marker.kind}: {marker.title})"
                )
                ev = Frame(
                    opcode=Opcode.MARKER_DEL,
                    coord_x=marker.x,
                    coord_y=marker.y,
                    sector_id=marker.sector,
                    meta=json.dumps(
                        {"marker_id": marker.marker_id, "reason": "ttl_expired"},
                        ensure_ascii=False,
                    ).encode("utf-8"),
                    flags=FLAG_EVENT,
                )
                self._broadcast(ev, self.world.all_sessions())

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            sock = self._listen_sock
            if sock is None:
                break
            try:
                client_sock, addr = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            session = ClientSession(client_sock, addr, self)
            with self._sessions_lock:
                self._sessions.add(session)
            with self._metrics_lock:
                self.active_clients += 1
                self.total_connections += 1

            self.log(f"Подключился узел: {addr[0]}:{addr[1]}")
            worker = threading.Thread(
                target=self._handle_client,
                args=(session,),
                name=f"ZPDA-Client-{addr[0]}:{addr[1]}",
                daemon=True,
            )
            worker.start()

    def _broadcast(
        self,
        frame: Frame,
        targets: list[ClientSession],
        exclude: ClientSession | None = None,
    ) -> int:
        sent = 0
        for sess in targets:
            if sess is exclude or sess.closed:
                continue
            try:
                sess.send(frame)
                sent += 1
            except OSError:
                pass
        return sent

    def _handle_client(self, session: ClientSession) -> None:
        addr_str = f"{session.addr[0]}:{session.addr[1]}"
        try:
            while not self._stop_event.is_set():
                try:
                    frame, raw = recv_frame(session.sock)
                except ConnectionEOFError:
                    self.log(f"Узел {addr_str} закрыл соединение (EOF)")
                    break
                except ProtocolError as exc:
                    self.log(
                        f"Ошибка протокола от {addr_str}: {exc} "
                        f"(status={exc.status.name}, fatal={exc.fatal})"
                    )
                    err_frame = Frame(
                        opcode=Opcode.PING,
                        req_id=exc.req_id,
                        payload=str(exc).encode("utf-8"),
                        flags=FLAG_RESPONSE,
                        status=exc.status,
                    )
                    try:
                        session.send(err_frame)
                    except OSError:
                        break
                    if exc.fatal:
                        session.close(graceful=True)
                        break
                    continue
                except OSError:
                    break

                with self._metrics_lock:
                    self.total_requests += 1
                    self.bytes_in += len(raw)

                if self.debug:
                    self.log(
                        f"[RX <- {addr_str}] {frame.opcode_name()} "
                        f"req={frame.req_id} xy=({frame.coord_x},{frame.coord_y}) "
                        f"len={len(frame.payload)} | {format_hex_dump(raw)}"
                    )

                resp, should_close, post_events = self._dispatch(frame, session)
                if not self.debug:
                    who = session.callsign or addr_str
                    self.log(
                        f"[{who}] {frame.opcode_name()} "
                        f"({len(frame.payload)} Б) -> {resp.status_name()}"
                    )
                session.send(resp)

                for ev_frame, targets, excl in post_events:
                    self._broadcast(ev_frame, targets, exclude=excl)

                if should_close:
                    session.close(graceful=True)
                    break
        finally:
            if session.callsign:
                removed = self.world.remove_stalker(session.callsign)
                if removed is not None:
                    self.log(f"КПК отключился: {session.callsign}")
                    ev_off = Frame(
                        opcode=Opcode.LOGOUT,
                        channel_id=removed.faction,
                        coord_x=removed.x,
                        coord_y=removed.y,
                        sector_id=removed.sector,
                        meta=json.dumps(
                            {"callsign": removed.callsign}, ensure_ascii=False
                        ).encode("utf-8"),
                        flags=FLAG_EVENT,
                    )
                    self._broadcast(ev_off, self.world.all_sessions())

            session.close()
            with self._sessions_lock:
                self._sessions.discard(session)
            with self._metrics_lock:
                self.active_clients = max(0, self.active_clients - 1)

    def _dispatch(
        self, frame: Frame, session: ClientSession
    ) -> tuple[Frame, bool, list[tuple]]:
        events: list[tuple] = []
        try:
            op = Opcode(frame.opcode)
        except ValueError:
            msg = f"Неизвестный opcode 0x{frame.opcode:02X}"
            return self._err(frame, Status.UNKNOWN_OPCODE, msg), False, events

        if op == Opcode.PING:
            data = frame.payload if frame.payload else b"PONG"
            return self._ok(op, frame.req_id, payload=data), False, events

        if op == Opcode.AUTH:
            callsign = frame.meta.decode("utf-8", errors="replace").strip()
            if not callsign:
                return self._err(
                    frame, Status.BAD_REQUEST, "Позывной не может быть пустым"
                ), False, events
            if session.callsign is not None:
                return self._err(
                    frame, Status.BAD_REQUEST, "Сессия уже авторизована"
                ), False, events
            fac = frame.channel_id if frame.channel_id in FACTIONS else 1
            st = self.world.register_stalker(
                callsign=callsign,
                faction=fac,
                x=frame.coord_x or 500,
                y=frame.coord_y or 860,
                session=session,
            )
            if st is None:
                return self._err(
                    frame, Status.CALLSIGN_TAKEN, f"Позывной '{callsign}' занят"
                ), False, events
            session.callsign = st.callsign
            session.faction = st.faction
            snap_obj = self.world.snapshot()
            snap = json.dumps(snap_obj, ensure_ascii=False).encode("utf-8")
            ev_join = Frame(
                opcode=Opcode.AUTH,
                channel_id=st.faction,
                coord_x=st.x,
                coord_y=st.y,
                sector_id=st.sector,
                meta=json.dumps(st.to_dict(), ensure_ascii=False).encode("utf-8"),
                flags=FLAG_EVENT,
            )
            events.append((ev_join, self.world.all_sessions(), session))
            return self._ok(
                op,
                frame.req_id,
                channel_id=st.faction,
                coord_x=st.x,
                coord_y=st.y,
                sector_id=st.sector,
                payload=snap,
            ), False, events

        # Все остальные команды требуют авторизованного КПК
        if session.callsign is None:
            return self._err(
                frame, Status.UNAUTHORIZED, "Сначала выполните AUTH"
            ), False, events

        if op == Opcode.LOGOUT:
            return self._ok(op, frame.req_id, payload=b"BYE"), True, events

        if op == Opcode.POS_UPDATE:
            status_txt = frame.meta.decode("utf-8", errors="replace").strip() or None
            st = self.world.update_position(
                session.callsign, frame.coord_x, frame.coord_y, status_txt
            )
            if st is None:
                return (
                    self._err(frame, Status.NOT_FOUND, "Профиль не найден"),
                    False,
                    events,
                )
            ev_pos = Frame(
                opcode=Opcode.POS_UPDATE,
                channel_id=st.faction,
                coord_x=st.x,
                coord_y=st.y,
                sector_id=st.sector,
                meta=json.dumps(st.to_dict(), ensure_ascii=False).encode("utf-8"),
                flags=FLAG_EVENT,
            )
            events.append((ev_pos, self.world.all_sessions(), session))
            return self._ok(
                op,
                frame.req_id,
                coord_x=st.x,
                coord_y=st.y,
                sector_id=st.sector,
            ), False, events

        if op == Opcode.CHAT_SEND:
            st = self.world.get_stalker(session.callsign)
            assert st is not None
            meta_in = self._parse_json(frame.meta)
            target_cs = str(meta_in.get("target", "")).strip()
            meta_out = json.dumps(
                {
                    "sender": st.callsign,
                    "faction": st.faction,
                    "target": target_cs,
                    "sector": st.sector,
                    "sector_name": SECTORS.get(st.sector, "Зона"),
                },
                ensure_ascii=False,
            ).encode("utf-8")

            ch = frame.channel_id
            if ch == CHANNEL_PRIVATE:
                if not target_cs:
                    return self._err(
                        frame, Status.BAD_REQUEST, "Не указан получатель ЛС"
                    ), False, events
                target_st = self.world.get_stalker(target_cs)
                if target_st is None or target_st.session is None:
                    return self._err(
                        frame, Status.NOT_FOUND, f"Сталкер '{target_cs}' не в сети"
                    ), False, events
                targets = [target_st.session]
                if target_st.session is not session:
                    targets.append(session)
            elif ch in FACTIONS:
                targets = self.world.faction_sessions(ch)
            else:
                ch = CHANNEL_GLOBAL
                targets = self.world.all_sessions()

            ev_chat = Frame(
                opcode=Opcode.CHAT_SEND,
                channel_id=ch,
                coord_x=st.x,
                coord_y=st.y,
                sector_id=st.sector,
                meta=meta_out,
                payload=frame.payload,
                flags=FLAG_EVENT,
            )
            events.append((ev_chat, targets, None))
            return self._ok(
                op, frame.req_id, payload=f"delivered:{len(targets)}".encode("utf-8")
            ), False, events

        if op == Opcode.SOS_BEACON:
            st = self.world.get_stalker(session.callsign)
            assert st is not None
            ttl = frame.ttl if frame.ttl > 0 else 120
            x = frame.coord_x or st.x
            y = frame.coord_y or st.y
            raw_txt = frame.payload.decode("utf-8", errors="replace").strip()
            text = raw_txt or "Нужна помощь!"
            marker = self.world.add_marker(
                kind="sos",
                author=st.callsign,
                faction=st.faction,
                x=x,
                y=y,
                title=text,
                ttl=ttl,
            )
            m_dict = marker.to_dict(time.monotonic())
            ev_sos = Frame(
                opcode=Opcode.SOS_BEACON,
                channel_id=CHANNEL_SOS,
                coord_x=marker.x,
                coord_y=marker.y,
                sector_id=marker.sector,
                ttl=ttl,
                meta=json.dumps(m_dict, ensure_ascii=False).encode("utf-8"),
                payload=text.encode("utf-8"),
                flags=FLAG_EVENT | FLAG_URGENT | FLAG_HAS_TTL,
            )
            events.append((ev_sos, self.world.all_sessions(), None))
            return self._ok(
                op,
                frame.req_id,
                channel_id=CHANNEL_SOS,
                coord_x=marker.x,
                coord_y=marker.y,
                sector_id=marker.sector,
                ttl=ttl,
                payload=json.dumps(m_dict, ensure_ascii=False).encode("utf-8"),
            ), False, events

        if op == Opcode.SOS_RESPOND:
            meta_in = self._parse_json(frame.meta)
            try:
                mid = int(meta_in.get("marker_id", 0))
            except (TypeError, ValueError):
                mid = 0
            marker = self.world.respond_sos(mid, session.callsign)
            if marker is None:
                return self._err(
                    frame, Status.NOT_FOUND, f"Маяк SOS #{mid} не найден"
                ), False, events
            m_dict = marker.to_dict(time.monotonic())
            m_dict["responder"] = session.callsign
            ev_resp = Frame(
                opcode=Opcode.SOS_RESPOND,
                channel_id=CHANNEL_SOS,
                coord_x=marker.x,
                coord_y=marker.y,
                sector_id=marker.sector,
                meta=json.dumps(m_dict, ensure_ascii=False).encode("utf-8"),
                payload=f"{session.callsign} выдвинулся к SOS #{mid}".encode("utf-8"),
                flags=FLAG_EVENT,
            )
            events.append((ev_resp, self.world.all_sessions(), None))
            return self._ok(
                op,
                frame.req_id,
                payload=json.dumps(m_dict, ensure_ascii=False).encode("utf-8"),
            ), False, events

        if op == Opcode.MARKER_ADD:
            st = self.world.get_stalker(session.callsign)
            assert st is not None
            meta_in = self._parse_json(frame.meta)
            kind = str(meta_in.get("kind", "anomaly"))
            title = str(meta_in.get("title", "Метка")).strip() or "Метка"
            ttl = frame.ttl
            marker = self.world.add_marker(
                kind=kind,
                author=st.callsign,
                faction=st.faction,
                x=frame.coord_x,
                y=frame.coord_y,
                title=title,
                ttl=ttl,
            )
            m_dict = marker.to_dict(time.monotonic())
            ev_mk = Frame(
                opcode=Opcode.MARKER_ADD,
                channel_id=st.faction,
                coord_x=marker.x,
                coord_y=marker.y,
                sector_id=marker.sector,
                ttl=ttl,
                meta=json.dumps(m_dict, ensure_ascii=False).encode("utf-8"),
                flags=FLAG_EVENT | (FLAG_HAS_TTL if ttl > 0 else 0),
            )
            events.append((ev_mk, self.world.all_sessions(), None))
            return self._ok(
                op,
                frame.req_id,
                ttl=ttl,
                payload=json.dumps(m_dict, ensure_ascii=False).encode("utf-8"),
            ), False, events

        if op == Opcode.MARKER_DEL:
            meta_in = self._parse_json(frame.meta)
            try:
                mid = int(meta_in.get("marker_id", 0))
            except (TypeError, ValueError):
                mid = 0
            removed = self.world.delete_marker(mid)
            if removed is None:
                return self._err(
                    frame, Status.NOT_FOUND, f"Метка #{mid} не найдена"
                ), False, events
            ev_del = Frame(
                opcode=Opcode.MARKER_DEL,
                meta=json.dumps({"marker_id": mid}).encode("utf-8"),
                flags=FLAG_EVENT,
            )
            events.append((ev_del, self.world.all_sessions(), None))
            return self._ok(op, frame.req_id), False, events

        if op == Opcode.CONTACTS_LIST:
            snap_obj = self.world.snapshot()
            snap = json.dumps(snap_obj, ensure_ascii=False).encode("utf-8")
            return self._ok(op, frame.req_id, payload=snap), False, events

        if op == Opcode.FILE_UPLOAD:
            filename = frame.meta.decode("utf-8", errors="replace").strip()
            if not filename:
                return self._err(
                    frame, Status.BAD_REQUEST, "Не задано имя файла"
                ), False, events
            entry = self.world.add_file(
                filename=filename,
                author=session.callsign,
                data=frame.payload,
                ttl=frame.ttl,
            )
            f_meta = entry.to_meta_dict(time.monotonic())
            ev_file = Frame(
                opcode=Opcode.FILE_UPLOAD,
                channel_id=session.faction,
                ttl=frame.ttl,
                meta=json.dumps(f_meta, ensure_ascii=False).encode("utf-8"),
                flags=FLAG_EVENT | (FLAG_HAS_TTL if frame.ttl > 0 else 0),
            )
            events.append((ev_file, self.world.all_sessions(), None))
            return self._ok(
                op,
                frame.req_id,
                ttl=frame.ttl,
                payload=json.dumps(f_meta, ensure_ascii=False).encode("utf-8"),
            ), False, events

        if op == Opcode.FILE_DOWNLOAD:
            meta_in = self._parse_json(frame.meta)
            try:
                fid = int(meta_in.get("file_id", 0))
            except (TypeError, ValueError):
                fid = 0
            entry = self.world.get_file(fid)
            if entry is None:
                return self._err(
                    frame, Status.NOT_FOUND, f"Файл #{fid} не найден"
                ), False, events
            rem_ttl = entry.remaining_ttl(time.monotonic())
            f_meta = json.dumps(
                entry.to_meta_dict(time.monotonic()), ensure_ascii=False
            ).encode("utf-8")
            flags = FLAG_RESPONSE | FLAG_BINARY | (FLAG_HAS_TTL if rem_ttl > 0 else 0)
            return Frame(
                opcode=op,
                req_id=frame.req_id,
                meta=f_meta,
                payload=entry.data,
                ttl=rem_ttl,
                flags=flags,
                status=Status.OK,
            ), False, events

        if op == Opcode.FILE_LIST:
            items = self.world.list_files()
            files = json.dumps(items, ensure_ascii=False).encode("utf-8")
            return self._ok(op, frame.req_id, payload=files), False, events

        if op == Opcode.SERVER_STAT:
            w_stats = self.world.stats()
            with self._metrics_lock:
                stat_obj = {
                    "uptime_sec": round(time.monotonic() - self.started_at, 2),
                    "active_clients": self.active_clients,
                    "total_connections": self.total_connections,
                    "total_requests": self.total_requests,
                    "bytes_in": self.bytes_in,
                    "bytes_out": self.bytes_out,
                    **w_stats,
                }
            return self._ok(
                op,
                frame.req_id,
                payload=json.dumps(stat_obj, ensure_ascii=False).encode("utf-8"),
            ), False, events

        return (
            self._err(frame, Status.INTERNAL_ERROR, "Необработанная команда"),
            False,
            events,
        )

    @staticmethod
    def _parse_json(raw: bytes) -> dict:
        if not raw:
            return {}
        try:
            obj = json.loads(raw.decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _ok(
        opcode: int,
        req_id: int,
        channel_id: int = 0,
        coord_x: int = 0,
        coord_y: int = 0,
        sector_id: int = 0,
        ttl: int = 0,
        meta: bytes = b"",
        payload: bytes = b"",
    ) -> Frame:
        flags = FLAG_RESPONSE | (FLAG_HAS_TTL if ttl > 0 else 0)
        return Frame(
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
            status=Status.OK,
        )

    @staticmethod
    def _err(frame: Frame, status: Status, msg: str) -> Frame:
        return Frame(
            opcode=frame.opcode,
            req_id=frame.req_id,
            flags=FLAG_RESPONSE,
            status=status,
            payload=msg.encode("utf-8"),
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="TCP-сервер сети КПК Зоны (протокол ZPDA v1)"
    )
    parser.add_argument("--host", default="0.0.0.0", help="IP привязки (0.0.0.0)")
    parser.add_argument("--port", type=int, default=9191, help="TCP-порт (9191)")
    parser.add_argument("--debug", action="store_true", help="HEX-дамп кадров")
    parser.add_argument(
        "--alife", action="store_true", help="Включить фоновых NPC-сталкеров"
    )
    args = parser.parse_args()
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleTitleW(f"Сервер КПК Зоны (ZPDA :{args.port})")
        except Exception:
            pass

    srv = ZPDAServer(
        host=args.host,
        port=args.port,
        debug=args.debug,
        alife=args.alife,
    )
    srv.serve_forever()


if __name__ == "__main__":
    main()
