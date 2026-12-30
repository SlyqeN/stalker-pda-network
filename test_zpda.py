"""
Модульные и интеграционные тесты сети КПК Зоны (протокол ZPDA v1).
Все тесты работают на реальных TCP-сокетах (127.0.0.1:0).
"""

from __future__ import annotations

import json
import os
import socket
import struct
import threading
import time
import unittest

from pda_client import ZPDAClient
from pda_server import ZPDAServer
from protocol import (
    CHANNEL_GLOBAL,
    CHANNEL_PRIVATE,
    FLAG_BINARY,
    FLAG_HAS_TTL,
    FLAG_URGENT,
    HEADER_FORMAT,
    HEADER_SIZE,
    MAGIC,
    PROTOCOL_VERSION,
    Frame,
    Opcode,
    Status,
    decode_frame_bytes,
    encode_frame,
    recv_frame,
)


class TestZPDANetwork(unittest.TestCase):
    """10 проверок бинарного протокола ZPDA v1 и многопоточного TCP-сервера."""

    def setUp(self) -> None:
        self.server = ZPDAServer(host="127.0.0.1", port=0, debug=False, quiet=True)
        self.server.start()
        self.port = self.server.port

    def tearDown(self) -> None:
        self.server.stop()

    def _client(self, on_event=None) -> ZPDAClient:
        c = ZPDAClient(host="127.0.0.1", port=self.port, timeout=5.0, on_event=on_event)
        c.connect()
        self.addCleanup(c.close)
        return c

    def test_01_header_28_bytes_big_endian_and_crc32(self) -> None:
        """Проверка 28-байтного Big-Endian заголовка, координат, сектора и CRC32."""
        frame = Frame(
            opcode=Opcode.SOS_BEACON,
            req_id=17,
            channel_id=911,
            coord_x=220,
            coord_y=340,
            sector_id=4,
            meta=b"meta",
            payload=b"help",
            ttl=90,
            flags=FLAG_URGENT,
        )
        raw = encode_frame(frame)
        self.assertEqual(len(raw), HEADER_SIZE + 4 + 4 + 4)

        vals = struct.unpack(HEADER_FORMAT, raw[:HEADER_SIZE])
        self.assertEqual(vals[0], MAGIC)
        self.assertEqual(vals[1], PROTOCOL_VERSION)
        self.assertEqual(vals[2], FLAG_URGENT | FLAG_HAS_TTL)
        self.assertEqual(vals[3], Opcode.SOS_BEACON)
        self.assertEqual(vals[5], 911)
        self.assertEqual(vals[6], 220)
        self.assertEqual(vals[7], 340)
        self.assertEqual(vals[9], 4)
        self.assertEqual(vals[10], 17)
        self.assertEqual(vals[12], 90)

        dec = decode_frame_bytes(raw)
        self.assertEqual(dec.meta, b"meta")
        self.assertEqual(dec.payload, b"help")

    def test_02_crc_mismatch_keeps_connection_alive(self) -> None:
        """Битый CRC32 отклоняется с CRC_MISMATCH, но сокет остаётся рабочим."""
        raw = bytearray(encode_frame(Frame(opcode=Opcode.PING, req_id=5, payload=b"test")))
        raw[HEADER_SIZE + 1] ^= 0xFF
        with socket.create_connection(("127.0.0.1", self.port), timeout=5.0) as s:
            s.sendall(bytes(raw))
            r, _ = recv_frame(s)
            self.assertEqual(r.status, Status.CRC_MISMATCH)
            self.assertEqual(r.req_id, 5)

            s.sendall(encode_frame(Frame(opcode=Opcode.PING, req_id=6, payload=b"ok")))
            r2, _ = recv_frame(s)
            self.assertEqual(r2.status, Status.OK)
            self.assertEqual(r2.payload, b"ok")

    def test_03_bad_magic_and_unsupported_version(self) -> None:
        """Чужой трафик (HTTP) получает BAD_MAGIC, чужая версия — UNSUPPORTED_VERSION."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=5.0) as s:
            s.sendall(b"GET / HTTP/1.1\r\n\r\n")
            r, _ = recv_frame(s)
            self.assertEqual(r.status, Status.BAD_MAGIC)

        bad_ver = encode_frame(Frame(opcode=Opcode.PING, req_id=1, version=7))
        with socket.create_connection(("127.0.0.1", self.port), timeout=5.0) as s:
            s.sendall(bad_ver)
            r, _ = recv_frame(s)
            self.assertEqual(r.status, Status.UNSUPPORTED_VERSION)

    def test_04_tcp_fragmentation_and_coalescing(self) -> None:
        """Нарезка кадра по 3 байта и склейка 5 кадров в один вызов sendall()."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=5.0) as s:
            raw = encode_frame(Frame(opcode=Opcode.PING, req_id=10, payload=b"fragment"))
            for i in range(0, len(raw), 3):
                s.sendall(raw[i : i + 3])
                time.sleep(0.002)
            r, _ = recv_frame(s)
            self.assertEqual(r.status, Status.OK)
            self.assertEqual(r.payload, b"fragment")

            glued = b"".join(
                encode_frame(Frame(opcode=Opcode.PING, req_id=20 + k, payload=f"m{k}".encode()))
                for k in range(5)
            )
            s.sendall(glued)
            for k in range(5):
                rk, _ = recv_frame(s)
                self.assertEqual(rk.req_id, 20 + k)
                self.assertEqual(rk.payload, f"m{k}".encode())

    def test_05_auth_unauthorized_and_duplicate_callsign(self) -> None:
        """Защита команд до AUTH и запрет дубликата позывного."""
        c1 = self._client()
        unauth, _ = c1.update_pos(100, 100)
        self.assertEqual(unauth.status, Status.UNAUTHORIZED)

        ok, _ = c1.auth("Стрелок", faction=1, x=480, y=870)
        self.assertEqual(ok.status, Status.OK)

        c2 = self._client()
        dup, _ = c2.auth("Стрелок", faction=2)
        self.assertEqual(dup.status, Status.CALLSIGN_TAKEN)

    def test_06_position_update_and_sector_broadcast(self) -> None:
        """Перемещение КПК меняет сектор и рассылает событие другим КПК."""
        got = threading.Event()
        events: list[Frame] = []

        def on_ev(f: Frame) -> None:
            if f.opcode == Opcode.POS_UPDATE:
                events.append(f)
                got.set()

        c1 = self._client()
        c2 = self._client(on_event=on_ev)
        c1.auth("Волк", faction=1, x=480, y=870)
        c2.auth("Шустрый", faction=1, x=490, y=880)

        r, _ = c1.update_pos(200, 320)  # сектор 4 (Янтарь)
        self.assertEqual(r.status, Status.OK)
        self.assertEqual(r.sector_id, 4)
        self.assertTrue(got.wait(timeout=3.0))
        self.assertEqual(events[0].sector_id, 4)

    def test_07_chat_channels_global_faction_and_private(self) -> None:
        """Общий канал, изолированный канал группировки и личные сообщения (ЛС)."""
        ev_loner: list[Frame] = []
        ev_duty1: list[Frame] = []
        ev_duty2: list[Frame] = []
        done_pm = threading.Event()

        c_loner = self._client(on_event=lambda f: ev_loner.append(f) if f.opcode == Opcode.CHAT_SEND else None)
        c_duty1 = self._client(on_event=lambda f: ev_duty1.append(f) if f.opcode == Opcode.CHAT_SEND else None)

        def on_d2(f: Frame) -> None:
            if f.opcode == Opcode.CHAT_SEND:
                ev_duty2.append(f)
                if f.channel_id == CHANNEL_PRIVATE:
                    done_pm.set()

        c_duty2 = self._client(on_event=on_d2)

        c_loner.auth("Одиночка1", faction=1)
        c_duty1.auth("Воронин", faction=2)
        c_duty2.auth("Петренко", faction=2)

        # 1) Сообщение группировке «Долг» (faction=2) — Одиночка не должен получить!
        c_duty1.send_chat("Только для Долга", channel_id=2)
        time.sleep(0.15)
        self.assertEqual(len(ev_duty2), 1)
        self.assertEqual(len(ev_loner), 0)

        # 2) Общее сообщение — получают все
        c_loner.send_chat("Всем привет", channel_id=CHANNEL_GLOBAL)
        time.sleep(0.15)
        self.assertEqual(len(ev_duty1), 2)
        self.assertEqual(len(ev_duty2), 2)
        self.assertEqual(len(ev_loner), 1)

        # 3) Личное сообщение Воронин -> Петренко
        c_duty1.send_chat("Секрет", channel_id=CHANNEL_PRIVATE, target="Петренко")
        self.assertTrue(done_pm.wait(timeout=3.0))
        self.assertEqual(len(ev_loner), 1)

    def test_08_sos_beacon_respond_and_ttl_expiry(self) -> None:
        """Подача сигнала SOS (FLAG_URGENT), отклик и исчезновение по TTL."""
        got_sos = threading.Event()
        got_del = threading.Event()

        def on_ev(f: Frame) -> None:
            if f.opcode == Opcode.SOS_BEACON:
                got_sos.set()
            elif f.opcode == Opcode.MARKER_DEL:
                got_del.set()

        c1 = self._client()
        c2 = self._client(on_event=on_ev)
        c1.auth("Крот", faction=1, x=210, y=650)
        c2.auth("Лис", faction=1, x=500, y=870)

        r_sos, _ = c1.send_sos("Стая слепых псов!", 210, 650, ttl=1)
        self.assertEqual(r_sos.status, Status.OK)
        self.assertTrue(got_sos.wait(timeout=3.0))

        m_id = json.loads(r_sos.payload.decode())["marker_id"]
        r_resp, _ = c2.respond_sos(m_id)
        self.assertEqual(r_resp.status, Status.OK)
        self.assertIn("Лис", json.loads(r_resp.payload.decode())["responders"])

        self.assertTrue(got_del.wait(timeout=3.0))
        snap, _, _ = c2.get_world_snapshot()
        self.assertEqual(snap["markers"], [])

    def test_09_binary_file_transfer_128kb_and_markers(self) -> None:
        """Загрузка/скачивание произвольных 128 КБ бинарных данных и метки."""
        c1 = self._client()
        c2 = self._client()
        c1.auth("Сахаров", faction=4)
        c2.auth("Круглов", faction=4)

        r_mk, _ = c1.add_marker("anomaly", "Электра", 230, 360, ttl=60)
        self.assertEqual(r_mk.status, Status.OK)

        blob = b"\x89PNG\r\n\x1a\n" + os.urandom(128 * 1024) + b"\x00\xff"
        r_up, _ = c1.upload_file("scan_yantar.png", blob, ttl=120)
        self.assertEqual(r_up.status, Status.OK)
        fid = json.loads(r_up.payload.decode())["file_id"]

        files, _, _ = c2.list_files()
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["filename"], "scan_yantar.png")

        r_dl, _ = c2.download_file(fid)
        self.assertEqual(r_dl.status, Status.OK)
        self.assertTrue(r_dl.flags & FLAG_BINARY)
        self.assertEqual(r_dl.payload, blob)

    def test_10_concurrent_load_and_abrupt_disconnect(self) -> None:
        """10 параллельных КПК работают одновременно и выдерживают резкий разрыв."""
        errors: list[Exception] = []
        barrier = threading.Barrier(10)

        def worker(idx: int) -> None:
            c = ZPDAClient(host="127.0.0.1", port=self.port, timeout=10.0)
            try:
                c.connect()
                barrier.wait(timeout=5.0)
                r, _ = c.auth(f"Stalker_{idx}", faction=(idx % 4) + 1)
                if r.status != Status.OK:
                    raise AssertionError(f"AUTH failed: {r.status}")
                for k in range(5):
                    c.update_pos(100 + idx * 50, 200 + k * 80)
                    c.send_chat(f"msg-{idx}-{k}", channel_id=CHANNEL_GLOBAL)
            except Exception as exc:
                errors.append(exc)
            finally:
                c.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15.0)
        self.assertEqual(errors, [])

        # Внезапный обрыв сырого сокета без LOGOUT
        raw_s = socket.create_connection(("127.0.0.1", self.port), timeout=5.0)
        raw_s.sendall(
            encode_frame(
                Frame(opcode=Opcode.AUTH, req_id=1, meta="Призрак".encode("utf-8"))
            )
        )
        recv_frame(raw_s)
        raw_s.close()

        time.sleep(0.2)
        probe = self._client()
        probe.auth("Живой", faction=1)
        st, _, _ = probe.get_stat()
        self.assertEqual(st["stalkers_online"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
