"""
Протокол прикладного уровня ZPDA v1 (Zone PDA Binary Protocol).

Описывает формат бинарных кадров для клиент-серверной системы мониторинга и
связи мобильных терминалов (КПК) поверх потоковых сокетов TCP. Все многобайтовые
числа передаются в сетевом порядке байтов (Big-Endian, '!2sBBBBHHHHHIII').

Формат кадра (28 Б заголовок + Meta + Payload + 4 Б CRC32):
+--------+---------+-------+--------+--------+------------+
| Magic  | Version | Flags | Opcode | Status | Faction/Ch |
|  2 Б   |   1 Б   |  1 Б  |  1 Б   |  1 Б   |    2 Б     |
+--------+---------+-------+--------+--------+------------+
|    CoordX (2 Б)  |   CoordY (2 Б) | MetaLen (2 Б) | Sect |
+------------------+----------------+---------------+------+
|                    Request ID (4 Б)                      |
+----------------------------------------------------------+
|                  Payload Length (4 Б)                    |
+----------------------------------------------------------+
|                       TTL (4 Б)                          |
+----------------------------------------------------------+
|               Meta (MetaLen байт, UTF-8)                 |
+----------------------------------------------------------+
|        Payload (PayloadLen байт, текст / бинарный)       |
+----------------------------------------------------------+
|                 CRC32 (4 Б, Big-Endian)                  |
+----------------------------------------------------------+
"""

from __future__ import annotations

import socket
import struct
import zlib
from dataclasses import dataclass
from enum import IntEnum


MAGIC = b"ZP"
PROTOCOL_VERSION = 1

# Заголовок: 2s(2) + 4*B(4) + 5*H(10) + 3*I(12) = 28 байт (7 слов по 32 бита)
HEADER_FORMAT = "!2sBBBBHHHHHIII"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)
CRC_FORMAT = "!I"
CRC_SIZE = struct.calcsize(CRC_FORMAT)

MAX_META_LEN = 4096
MAX_PAYLOAD_LEN = 16 * 1024 * 1024  # 16 МБ

# Битовая маска поля Flags (1 байт)
FLAG_NONE = 0x00
FLAG_RESPONSE = 0x01  # 0 = запрос клиента, 1 = ответ сервера
FLAG_EVENT = 0x02     # 1 = асинхронное событие от сервера (чат, SOS, карта)
FLAG_BINARY = 0x04    # 1 = произвольные бинарные данные (файл)
FLAG_HAS_TTL = 0x08   # 1 = задан активный таймер жизни TTL > 0
FLAG_URGENT = 0x10    # 1 = экстренное сообщение (сигнал SOS или Выброс)

# Идентификаторы каналов общения
CHANNEL_GLOBAL = 0
CHANNEL_PRIVATE = 100
CHANNEL_SOS = 911

FACTIONS: dict[int, dict[str, str]] = {
    1: {
        "name": "Одиночки",
        "color": "#9CE67C",
        "avatar": "avatar_loner.png",
        "patch": "patch_loner.png",
    },
    2: {
        "name": "Долг",
        "color": "#EF4444",
        "avatar": "avatar_duty.png",
        "patch": "patch_duty.png",
    },
    3: {
        "name": "Свобода",
        "color": "#4ADE80",
        "avatar": "avatar_freedom.png",
        "patch": "patch_freedom.png",
    },
    4: {
        "name": "Экологи",
        "color": "#38BDF8",
        "avatar": "avatar_ecolog.png",
        "patch": "patch_ecolog.png",
    },
    5: {
        "name": "Наёмники",
        "color": "#60A5FA",
        "avatar": "avatar_merc.png",
        "patch": "patch_merc.png",
    },
}

SECTORS: dict[int, str] = {
    0: "Кордон",
    1: "Свалка",
    2: "Агропром",
    3: "Бар",
    4: "Янтарь",
    5: "Припять",
}

MARKER_KINDS: dict[str, str] = {
    "sos": "Сигнал SOS",
    "anomaly": "Аномалия",
    "stash": "Тайник",
    "mutant": "Мутанты",
    "artifact": "Артефакт",
}


def sector_for_coords(x: int, y: int) -> int:
    """Определяет сектор карты (0..5) по тактическим координатам 0..1000."""
    if y < 280:
        return 5  # Припять
    if y >= 740:
        return 0  # Кордон
    if y < 580:
        return 4 if x < 340 else 3  # Янтарь / Бар
    return 2 if x < 410 else 1      # Агропром / Свалка


class Opcode(IntEnum):
    """Коды операций (команд) протокола ZPDA v1."""

    PING = 0x01
    AUTH = 0x02
    POS_UPDATE = 0x03
    CHAT_SEND = 0x04
    SOS_BEACON = 0x05
    SOS_RESPOND = 0x06
    MARKER_ADD = 0x07
    MARKER_DEL = 0x08
    CONTACTS_LIST = 0x09
    FILE_UPLOAD = 0x0A
    FILE_DOWNLOAD = 0x0B
    FILE_LIST = 0x0C
    SERVER_STAT = 0x0D
    LOGOUT = 0x0E


class Status(IntEnum):
    """Коды статуса ответа сервера."""

    OK = 0x00
    NOT_FOUND = 0x01
    BAD_REQUEST = 0x02
    BAD_MAGIC = 0x03
    UNSUPPORTED_VERSION = 0x04
    UNKNOWN_OPCODE = 0x05
    CRC_MISMATCH = 0x06
    PAYLOAD_TOO_LARGE = 0x07
    UNAUTHORIZED = 0x08
    CALLSIGN_TAKEN = 0x09
    INTERNAL_ERROR = 0x0A


class ConnectionEOFError(EOFError):
    """Удалённая сторона штатно закрыла TCP-соединение (FIN)."""


class ProtocolError(Exception):
    """Ошибка разбора или проверки целостности бинарного кадра ZPDA."""

    def __init__(
        self,
        message: str,
        status: Status = Status.BAD_REQUEST,
        fatal: bool = False,
        req_id: int = 0,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.fatal = fatal
        self.req_id = req_id


@dataclass(slots=True)
class Frame:
    """Представление одного разобранного кадра протокола ZPDA v1."""

    opcode: int
    req_id: int = 0
    channel_id: int = 0
    coord_x: int = 0
    coord_y: int = 0
    sector_id: int = 0
    meta: bytes = b""
    payload: bytes = b""
    ttl: int = 0
    flags: int = FLAG_NONE
    status: int = Status.OK
    version: int = PROTOCOL_VERSION
    magic: bytes = MAGIC

    @property
    def is_response(self) -> bool:
        return bool(self.flags & FLAG_RESPONSE)

    @property
    def is_event(self) -> bool:
        return bool(self.flags & FLAG_EVENT)

    @property
    def is_binary(self) -> bool:
        return bool(self.flags & FLAG_BINARY)

    @property
    def has_ttl(self) -> bool:
        return bool(self.flags & FLAG_HAS_TTL)

    @property
    def is_urgent(self) -> bool:
        return bool(self.flags & FLAG_URGENT)

    def opcode_name(self) -> str:
        try:
            return Opcode(self.opcode).name
        except ValueError:
            return f"0x{self.opcode:02X}"

    def status_name(self) -> str:
        try:
            return Status(self.status).name
        except ValueError:
            return f"0x{self.status:02X}"


def encode_frame(frame: Frame) -> bytes:
    """Сериализует Frame в бинарный пакет (Big-Endian + CRC32)."""
    meta = frame.meta
    payload = frame.payload

    if len(meta) > MAX_META_LEN:
        raise ProtocolError(
            f"Длина Meta {len(meta)} превышает лимит {MAX_META_LEN}",
            status=Status.PAYLOAD_TOO_LARGE,
        )
    if len(payload) > MAX_PAYLOAD_LEN:
        raise ProtocolError(
            f"Длина Payload {len(payload)} превышает лимит {MAX_PAYLOAD_LEN}",
            status=Status.PAYLOAD_TOO_LARGE,
        )

    ttl_val = max(0, int(frame.ttl)) & 0xFFFFFFFF
    flags = int(frame.flags) & 0xFF
    if ttl_val > 0:
        flags |= FLAG_HAS_TTL

    header = struct.pack(
        HEADER_FORMAT,
        frame.magic,
        int(frame.version) & 0xFF,
        flags,
        int(frame.opcode) & 0xFF,
        int(frame.status) & 0xFF,
        int(frame.channel_id) & 0xFFFF,
        max(0, min(1000, int(frame.coord_x))) & 0xFFFF,
        max(0, min(1000, int(frame.coord_y))) & 0xFFFF,
        len(meta),
        int(frame.sector_id) & 0xFFFF,
        int(frame.req_id) & 0xFFFFFFFF,
        len(payload),
        ttl_val,
    )
    body = header + meta + payload
    crc = zlib.crc32(body) & 0xFFFFFFFF
    return body + struct.pack(CRC_FORMAT, crc)


def decode_frame_bytes(raw: bytes) -> Frame:
    """Разбирает полный бинарный буфер (заголовок + тело + CRC32) в Frame."""
    if len(raw) < HEADER_SIZE + CRC_SIZE:
        raise ProtocolError(
            f"Слишком короткий кадр: {len(raw)} байт",
            status=Status.BAD_REQUEST,
            fatal=True,
        )

    header = raw[:HEADER_SIZE]
    (
        magic,
        version,
        flags,
        opcode,
        status,
        channel_id,
        coord_x,
        coord_y,
        meta_len,
        sector_id,
        req_id,
        payload_len,
        ttl,
    ) = struct.unpack(HEADER_FORMAT, header)

    if magic != MAGIC:
        raise ProtocolError(
            f"Неверная сигнатура Magic: {magic!r}",
            status=Status.BAD_MAGIC,
            fatal=True,
            req_id=req_id,
        )
    if version != PROTOCOL_VERSION:
        raise ProtocolError(
            f"Неподдерживаемая версия протокола: {version}",
            status=Status.UNSUPPORTED_VERSION,
            fatal=True,
            req_id=req_id,
        )
    if meta_len > MAX_META_LEN or payload_len > MAX_PAYLOAD_LEN:
        raise ProtocolError(
            f"Превышен лимит размеров: meta={meta_len}, payload={payload_len}",
            status=Status.PAYLOAD_TOO_LARGE,
            fatal=True,
            req_id=req_id,
        )

    expected = HEADER_SIZE + meta_len + payload_len + CRC_SIZE
    if len(raw) != expected:
        raise ProtocolError(
            f"Несоответствие длины кадра: {len(raw)} != {expected}",
            status=Status.BAD_REQUEST,
            fatal=True,
            req_id=req_id,
        )

    meta_end = HEADER_SIZE + meta_len
    payload_end = meta_end + payload_len
    meta_bytes = raw[HEADER_SIZE:meta_end]
    payload_bytes = raw[meta_end:payload_end]
    (recv_crc,) = struct.unpack(CRC_FORMAT, raw[payload_end:])

    calc_crc = zlib.crc32(raw[:payload_end]) & 0xFFFFFFFF
    if recv_crc != calc_crc:
        raise ProtocolError(
            (
                f"Ошибка CRC32: получено 0x{recv_crc:08X}, "
                f"вычислено 0x{calc_crc:08X}"
            ),
            status=Status.CRC_MISMATCH,
            fatal=False,
            req_id=req_id,
        )

    return Frame(
        opcode=opcode,
        req_id=req_id,
        channel_id=channel_id,
        coord_x=coord_x,
        coord_y=coord_y,
        sector_id=sector_id,
        meta=meta_bytes,
        payload=payload_bytes,
        ttl=ttl,
        flags=flags,
        status=status,
        version=version,
        magic=magic,
    )


def recv_exact(sock: socket.socket, size: int) -> bytes:
    """Гарантированно читает size байт из потокового TCP-сокета."""
    if size == 0:
        return b""
    chunks: list[bytes] = []
    received = 0
    while received < size:
        chunk = sock.recv(size - received)
        if not chunk:
            if received == 0:
                raise ConnectionEOFError("Соединение закрыто удалённой стороной")
            raise ConnectionEOFError(
                f"Обрыв потока посередине кадра ({received}/{size} Б)"
            )
        chunks.append(chunk)
        received += len(chunk)
    return b"".join(chunks)


def recv_frame(sock: socket.socket) -> tuple[Frame, bytes]:
    """
    Читает один целый кадр ZPDA v1 из TCP-сокета.

    Первые 2 байта Magic проверяются сразу для мгновенной отсечки чужого
    трафика (например, HTTP-запросов). Возвращает (Frame, raw_bytes).
    """
    magic_bytes = recv_exact(sock, len(MAGIC))
    if magic_bytes != MAGIC:
        raise ProtocolError(
            f"Неверная сигнатура Magic: {magic_bytes!r}",
            status=Status.BAD_MAGIC,
            fatal=True,
            req_id=0,
        )

    rest_header = recv_exact(sock, HEADER_SIZE - len(MAGIC))
    header = magic_bytes + rest_header
    (
        _magic,
        version,
        _flags,
        _opcode,
        _status,
        _ch,
        _cx,
        _cy,
        meta_len,
        _sect,
        req_id,
        payload_len,
        _ttl,
    ) = struct.unpack(HEADER_FORMAT, header)

    if version != PROTOCOL_VERSION:
        raise ProtocolError(
            f"Неподдерживаемая версия протокола: {version}",
            status=Status.UNSUPPORTED_VERSION,
            fatal=True,
            req_id=req_id,
        )
    if meta_len > MAX_META_LEN or payload_len > MAX_PAYLOAD_LEN:
        raise ProtocolError(
            f"Превышен лимит размеров: meta={meta_len}, payload={payload_len}",
            status=Status.PAYLOAD_TOO_LARGE,
            fatal=True,
            req_id=req_id,
        )

    tail = recv_exact(sock, meta_len + payload_len + CRC_SIZE)
    raw = header + tail
    frame = decode_frame_bytes(raw)
    return frame, raw


def send_frame(sock: socket.socket, frame: Frame) -> bytes:
    """Сериализует кадр ZPDA и отправляет все байты через sendall()."""
    raw = encode_frame(frame)
    sock.sendall(raw)
    return raw


def format_hex_dump(data: bytes, max_bytes: int = 64) -> str:
    """Форматирует первые max_bytes байтов в читаемую строку HEX."""
    shown = data[:max_bytes]
    hex_str = " ".join(f"{b:02X}" for b in shown)
    if len(data) > max_bytes:
        return (
            f"{hex_str} ... (+{len(data) - max_bytes} Б, "
            f"всего {len(data)} Б)"
        )
    return f"{hex_str} (всего {len(data)} Б)"
