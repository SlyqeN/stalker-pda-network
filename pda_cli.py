"""
Консольный CLI-клиент КПК Зоны (протокол ZPDA v1).
Демонстрирует независимость бинарного сетевого протокола от графического UI.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import sys
import threading
from pathlib import Path

from pda_client import ZPDAClient
from protocol import (
    CHANNEL_GLOBAL,
    CHANNEL_PRIVATE,
    FACTIONS,
    SECTORS,
    ConnectionEOFError,
    Frame,
    Opcode,
    Status,
)

HELP_TEXT = """Команды консольного КПК:
  ping [текст]                 - проверка связи и замер RTT
  move <x> <y> [статус]        - переместиться на карте (0..1000)
  say <текст>                  - отправить в общий канал
  fsay <текст>                 - отправить в канал своей группировки
  pm <позывной> <текст>        - личное сообщение
  sos <текст> [ttl=N]          - подать сигнал SOS (по умолчанию 120 с)
  resp <id>                    - откликнуться на SOS
  mark <вид> <x> <y> <назв.>   - поставить метку (anomaly/stash/mutant/artifact)
  contacts                     - кто в сети и где находится
  putfile <путь>               - загрузить файл в сеть
  getfile <id> <путь>          - скачать файл по ID и вывести начало SHA-256
  files                        - список файлов на сервере
  stat                         - статистика сервера
  debug on|off                 - вкл/выкл HEX-дамп пакетов
  quit                         - выйти из сети"""


def _split_line(line: str) -> list[str]:
    try:
        return shlex.split(line, posix=False)
    except ValueError:
        return line.split()


def _strip_q(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        return s[1:-1]
    return s


def main() -> None:
    parser = argparse.ArgumentParser(description="CLI-клиент КПК Зоны (ZPDA v1)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9191)
    parser.add_argument("--callsign", default="Стрелок_CLI")
    parser.add_argument("--faction", type=int, default=1)
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleTitleW(
                f"Консольный КПК — {args.callsign} (:{args.port})"
            )
        except Exception:
            pass

    print_lock = threading.Lock()
    pos = [500, 860]

    def on_event(f: Frame) -> None:
        op = Opcode(f.opcode)
        meta = json.loads(f.meta.decode("utf-8")) if f.meta else {}
        if op == Opcode.CHAT_SEND:
            who = meta.get("sender", "?")
            sec = meta.get("sector_name", "Зона")
            tag = "ЛС" if f.channel_id == CHANNEL_PRIVATE else "СЕТЬ"
            msg = f.payload.decode("utf-8", errors="replace")
            line = f"\n[{tag} | {who} ({sec})] {msg}"
        elif op == Opcode.SOS_BEACON:
            msg = f.payload.decode("utf-8", errors="replace")
            line = (
                f"\n[!!! SOS #{meta.get('marker_id')} | {meta.get('author')} | "
                f"{SECTORS.get(f.sector_id)} ({f.coord_x},{f.coord_y})] {msg}"
            )
        elif op == Opcode.SOS_RESPOND:
            line = f"\n[ОТКЛИК SOS] {f.payload.decode('utf-8', errors='replace')}"
        elif op == Opcode.POS_UPDATE:
            line = (
                f"\n[КАРТА] {meta.get('callsign')} -> "
                f"{meta.get('sector_name')} ({f.coord_x}, {f.coord_y})"
            )
        else:
            line = f"\n[СОБЫТИЕ {op.name}] {meta}"
        with print_lock:
            print(line, flush=True)
            print("pda> ", end="", flush=True)

    client = ZPDAClient(
        host=args.host, port=args.port, debug=args.debug, on_event=on_event
    )
    try:
        client.connect()
        resp, rtt = client.auth(args.callsign, args.faction, pos[0], pos[1])
        if resp.status != Status.OK:
            print(f"Ошибка AUTH: {resp.payload.decode('utf-8', errors='replace')}")
            client.close()
            sys.exit(1)
    except OSError as exc:
        print(f"Ошибка подключения: {exc}")
        sys.exit(1)

    f_name = FACTIONS.get(args.faction, FACTIONS[1])["name"]
    print(f"КПК '{args.callsign}' [{f_name}] в сети {args.host}:{args.port} ({rtt:.2f} мс).")
    print("Введите 'help' для списка команд.")

    try:
        while True:
            try:
                raw = input("pda> ").strip()
            except EOFError:
                break
            if not raw:
                continue
            parts = _split_line(raw)
            cmd, cargs = parts[0].lower(), parts[1:]

            try:
                if cmd in ("help", "?"):
                    print(HELP_TEXT)
                elif cmd == "ping":
                    r, rtt = client.ping(" ".join(cargs) or "PING")
                    print(f"[{r.status_name()}] {r.payload.decode()} ({rtt:.2f} мс)")
                elif cmd == "move" and len(cargs) >= 2:
                    x, y = int(cargs[0]), int(cargs[1])
                    st = " ".join(_strip_q(t) for t in cargs[2:])
                    r, rtt = client.update_pos(x, y, st)
                    pos[0], pos[1] = r.coord_x, r.coord_y
                    print(f"[{r.status_name()}] {SECTORS.get(r.sector_id)} ({pos[0]},{pos[1]})")
                elif cmd == "say" and cargs:
                    r, rtt = client.send_chat(" ".join(cargs), CHANNEL_GLOBAL)
                    print(f"[{r.status_name()}] {r.payload.decode()} ({rtt:.2f} мс)")
                elif cmd == "fsay" and cargs:
                    r, rtt = client.send_chat(" ".join(cargs), args.faction)
                    print(f"[{r.status_name()}] {r.payload.decode()} ({rtt:.2f} мс)")
                elif cmd == "pm" and len(cargs) >= 2:
                    r, rtt = client.send_chat(
                        " ".join(cargs[1:]), CHANNEL_PRIVATE, target=_strip_q(cargs[0])
                    )
                    print(f"[{r.status_name()}] ({rtt:.2f} мс)")
                elif cmd == "sos" and cargs:
                    ttl = 120
                    if cargs[-1].startswith("ttl="):
                        ttl = max(1, int(cargs[-1].split("=", 1)[1]))
                        cargs = cargs[:-1]
                    r, rtt = client.send_sos(" ".join(cargs), pos[0], pos[1], ttl=ttl)
                    print(f"[{r.status_name()}] Маяк SOS выставлен на {ttl} с")
                elif cmd == "resp" and cargs:
                    r, _ = client.respond_sos(int(cargs[0]))
                    print(f"[{r.status_name()}]")
                elif cmd == "mark" and len(cargs) >= 4:
                    r, _ = client.add_marker(
                        cargs[0], " ".join(cargs[3:]), int(cargs[1]), int(cargs[2])
                    )
                    print(f"[{r.status_name()}] Метка добавлена")
                elif cmd == "contacts":
                    snap, _, _ = client.get_world_snapshot()
                    print(f"Сталкеры ({len(snap.get('stalkers', []))}):")
                    for s in snap.get("stalkers", []):
                        print(
                            f"  {s['callsign']:<16} [{s['faction_name']}] "
                            f"{s['sector_name']} ({s['x']},{s['y']})"
                        )
                elif cmd == "putfile" and cargs:
                    p = Path(_strip_q(cargs[0]))
                    data = p.read_bytes()
                    r, rtt = client.upload_file(p.name, data)
                    print(f"[{r.status_name()}] {p.name} ({len(data)} Б) за {rtt:.2f} мс")
                elif cmd == "getfile" and len(cargs) >= 2:
                    r, rtt = client.download_file(int(cargs[0]))
                    if r.status == Status.OK:
                        out = Path(_strip_q(cargs[1]))
                        out.write_bytes(r.payload)
                        sha = hashlib.sha256(r.payload).hexdigest()[:16]
                        print(f"[OK] {out} ({len(r.payload)} Б, SHA-256={sha}...)")
                    else:
                        print(f"[{r.status_name()}]")
                elif cmd == "files":
                    items, _, _ = client.list_files()
                    for it in items:
                        print(f"  #{it['file_id']} {it['filename']} ({it['size']} Б) от {it['author']}")
                elif cmd == "stat":
                    st, _, _ = client.get_stat()
                    for k, v in st.items():
                        print(f"  {k}: {v}")
                elif cmd == "debug" and cargs:
                    client.debug = cargs[0].lower() == "on"
                    print(f"debug={'ON' if client.debug else 'OFF'}")
                elif cmd in ("quit", "exit"):
                    client.logout()
                    break
                else:
                    print("Неверная команда. Введите 'help'.")
            except (ValueError, OSError, ConnectionEOFError, TimeoutError) as exc:
                print(f"Ошибка: {exc}")
    except KeyboardInterrupt:
        pass
    finally:
        client.close()


if __name__ == "__main__":
    main()
