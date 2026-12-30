"""
Потокобезопасное состояние мира Зоны (ZoneWorldState) для сервера КПК.

Хранит список активных сталкеров онлайн, их тактические координаты и секторы,
метки и экстренные SOS-маяки с временем жизни (TTL), а также хранилище
произвольных бинарных файлов («флешек» и разведданных) с проверкой SHA-256.
"""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from protocol import FACTIONS, SECTORS, sector_for_coords


@dataclass(slots=True)
class StalkerInfo:
    """Профиль активного сталкера (подключённого КПК или NPC A-Life)."""

    callsign: str
    faction: int
    x: int
    y: int
    sector: int
    status_text: str
    connected_at: float
    session: Any = None
    is_npc: bool = False

    def to_dict(self) -> dict[str, Any]:
        f_info = FACTIONS.get(self.faction, FACTIONS[1])
        return {
            "callsign": self.callsign,
            "faction": self.faction,
            "faction_name": f_info["name"],
            "x": self.x,
            "y": self.y,
            "sector": self.sector,
            "sector_name": SECTORS.get(self.sector, "Неизвестно"),
            "status_text": self.status_text,
            "is_npc": self.is_npc,
        }


@dataclass(slots=True)
class MapMarker:
    """Тактическая метка на карте или экстренный SOS-маяк."""

    marker_id: int
    kind: str
    author: str
    faction: int
    x: int
    y: int
    sector: int
    title: str
    created_at: float
    expires_at: float | None
    responders: list[str] = field(default_factory=list)

    def remaining_ttl(self, now: float) -> int:
        if self.expires_at is None:
            return 0
        rem = self.expires_at - now
        return max(1, int(rem + 0.999)) if rem > 0 else 0

    def to_dict(self, now: float) -> dict[str, Any]:
        return {
            "marker_id": self.marker_id,
            "kind": self.kind,
            "author": self.author,
            "faction": self.faction,
            "x": self.x,
            "y": self.y,
            "sector": self.sector,
            "sector_name": SECTORS.get(self.sector, "Неизвестно"),
            "title": self.title,
            "ttl": self.remaining_ttl(now),
            "responders": list(self.responders),
        }


@dataclass(slots=True)
class FileEntry:
    """Файл / разведданные в файловом хранилище сети КПК."""

    file_id: int
    filename: str
    author: str
    data: bytes
    sha256: str
    uploaded_at: float
    expires_at: float | None

    def remaining_ttl(self, now: float) -> int:
        if self.expires_at is None:
            return 0
        rem = self.expires_at - now
        return max(1, int(rem + 0.999)) if rem > 0 else 0

    def to_meta_dict(self, now: float) -> dict[str, Any]:
        return {
            "file_id": self.file_id,
            "filename": self.filename,
            "author": self.author,
            "size": len(self.data),
            "sha256": self.sha256,
            "ttl": self.remaining_ttl(now),
        }


class ZoneWorldState:
    """Потокобезопасное состояние всей сети КПК на сервере."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stalkers: dict[str, StalkerInfo] = {}
        self._markers: dict[int, MapMarker] = {}
        self._files: dict[int, FileEntry] = {}
        self._next_marker_id = 1
        self._next_file_id = 1
        self._expired_removed = 0

    def register_stalker(
        self,
        callsign: str,
        faction: int,
        x: int,
        y: int,
        session: Any,
        status_text: str = "В сети",
        is_npc: bool = False,
    ) -> StalkerInfo | None:
        """Регистрирует КПК; возвращает None, если позывной уже занят."""
        now = time.monotonic()
        cx = max(0, min(1000, int(x)))
        cy = max(0, min(1000, int(y)))
        fac = faction if faction in FACTIONS else 1
        sec = sector_for_coords(cx, cy)

        with self._lock:
            if callsign in self._stalkers:
                return None
            info = StalkerInfo(
                callsign=callsign,
                faction=fac,
                x=cx,
                y=cy,
                sector=sec,
                status_text=status_text,
                connected_at=now,
                session=session,
                is_npc=is_npc,
            )
            self._stalkers[callsign] = info
            return info

    def remove_stalker(self, callsign: str) -> StalkerInfo | None:
        with self._lock:
            return self._stalkers.pop(callsign, None)

    def get_stalker(self, callsign: str) -> StalkerInfo | None:
        with self._lock:
            return self._stalkers.get(callsign)

    def update_position(
        self,
        callsign: str,
        x: int,
        y: int,
        status_text: str | None = None,
    ) -> StalkerInfo | None:
        cx = max(0, min(1000, int(x)))
        cy = max(0, min(1000, int(y)))
        sec = sector_for_coords(cx, cy)
        with self._lock:
            st = self._stalkers.get(callsign)
            if st is None:
                return None
            st.x = cx
            st.y = cy
            st.sector = sec
            if status_text is not None:
                st.status_text = status_text
            return st

    def add_marker(
        self,
        kind: str,
        author: str,
        faction: int,
        x: int,
        y: int,
        title: str,
        ttl: int = 0,
    ) -> MapMarker:
        now = time.monotonic()
        cx = max(0, min(1000, int(x)))
        cy = max(0, min(1000, int(y)))
        sec = sector_for_coords(cx, cy)
        exp = (now + ttl) if ttl > 0 else None
        with self._lock:
            mid = self._next_marker_id
            self._next_marker_id += 1
            marker = MapMarker(
                marker_id=mid,
                kind=kind,
                author=author,
                faction=faction,
                x=cx,
                y=cy,
                sector=sec,
                title=title,
                created_at=now,
                expires_at=exp,
            )
            self._markers[mid] = marker
            return marker

    def respond_sos(
        self, marker_id: int, responder: str
    ) -> MapMarker | None:
        now = time.monotonic()
        with self._lock:
            self.cleanup_expired()
            m = self._markers.get(marker_id)
            if m is None or m.kind != "sos":
                return None
            if m.expires_at is not None and now >= m.expires_at:
                del self._markers[marker_id]
                self._expired_removed += 1
                return None
            if responder not in m.responders:
                m.responders.append(responder)
            return m

    def delete_marker(self, marker_id: int) -> MapMarker | None:
        with self._lock:
            return self._markers.pop(marker_id, None)

    def add_file(
        self,
        filename: str,
        author: str,
        data: bytes,
        ttl: int = 0,
    ) -> FileEntry:
        now = time.monotonic()
        sha = hashlib.sha256(data).hexdigest()
        exp = (now + ttl) if ttl > 0 else None
        with self._lock:
            fid = self._next_file_id
            self._next_file_id += 1
            entry = FileEntry(
                file_id=fid,
                filename=filename,
                author=author,
                data=data,
                sha256=sha,
                uploaded_at=now,
                expires_at=exp,
            )
            self._files[fid] = entry
            return entry

    def get_file(self, file_id: int) -> FileEntry | None:
        now = time.monotonic()
        with self._lock:
            self.cleanup_expired()
            entry = self._files.get(file_id)
            if entry is None:
                return None
            if entry.expires_at is not None and now >= entry.expires_at:
                del self._files[file_id]
                self._expired_removed += 1
                return None
            return entry

    def list_files(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            self.cleanup_expired()
            return [
                f.to_meta_dict(now)
                for f in sorted(self._files.values(), key=lambda e: e.file_id)
            ]

    def cleanup_expired(self) -> list[MapMarker]:
        """Удаляет просроченные метки/SOS и файлы; возвращает удалённые метки."""
        now = time.monotonic()
        removed_markers: list[MapMarker] = []
        with self._lock:
            exp_m = [
                mid
                for mid, m in self._markers.items()
                if m.expires_at is not None and now >= m.expires_at
            ]
            for mid in exp_m:
                removed_markers.append(self._markers.pop(mid))

            exp_f = [
                fid
                for fid, f in self._files.items()
                if f.expires_at is not None and now >= f.expires_at
            ]
            for fid in exp_f:
                del self._files[fid]

            self._expired_removed += len(exp_m) + len(exp_f)
        return removed_markers

    def all_sessions(self) -> list[Any]:
        """Возвращает активные сетевые сессии (без NPC)."""
        with self._lock:
            return [
                st.session
                for st in self._stalkers.values()
                if st.session is not None and not st.is_npc
            ]

    def faction_sessions(self, faction_id: int) -> list[Any]:
        with self._lock:
            return [
                st.session
                for st in self._stalkers.values()
                if st.session is not None
                and not st.is_npc
                and st.faction == faction_id
            ]

    def snapshot(self) -> dict[str, Any]:
        """Возвращает полный срез мира Зоны для синхронизации карт КПК."""
        now = time.monotonic()
        with self._lock:
            self.cleanup_expired()
            stalkers = [
                st.to_dict()
                for st in sorted(
                    self._stalkers.values(), key=lambda s: s.callsign
                )
            ]
            markers = [
                m.to_dict(now)
                for m in sorted(
                    self._markers.values(), key=lambda mk: mk.marker_id
                )
            ]
            files = [
                f.to_meta_dict(now)
                for f in sorted(self._files.values(), key=lambda fe: fe.file_id)
            ]
            return {
                "stalkers": stalkers,
                "markers": markers,
                "files": files,
            }

    def stats(self) -> dict[str, int]:
        with self._lock:
            self.cleanup_expired()
            files_bytes = sum(len(f.data) for f in self._files.values())
            sos_count = sum(
                1 for m in self._markers.values() if m.kind == "sos"
            )
            return {
                "stalkers_online": len(self._stalkers),
                "markers_count": len(self._markers),
                "sos_active": sos_count,
                "files_count": len(self._files),
                "files_bytes": files_bytes,
                "expired_removed": self._expired_removed,
            }
