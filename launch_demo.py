"""
Локальная демонстрация сети КПК (ZPDA v1).

Автоматически располагает 4 рабочих окна на одном экране в сетке 2x2:
  - Верхний левый угол  : КПК #1 «Стрелок» (GUI, карта Зоны)
  - Верхний правый угол : КПК #2 «Воронин» (GUI, сталкерская сеть)
  - Нижний левый угол   : TCP-сервер pda_server.py (--debug --alife)
  - Нижний правый угол  : Консольный КПК pda_cli.py «Шустрый_CLI» (--debug)

Лаунчер сам не держит открытого консольного окна и завершается сразу после расстановки окон.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DWMWA_EXTENDED_FRAME_BOUNDS = 9
SW_RESTORE = 9


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _work_area() -> tuple[int, int, int, int]:
    if sys.platform != "win32":
        return (0, 0, 1920, 1080)
    rect = wt.RECT()
    ok = ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
    if ok:
        return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
    u32 = ctypes.windll.user32
    return (0, 0, int(u32.GetSystemMetrics(0)), int(u32.GetSystemMetrics(1)))


def _python_console_exe() -> str:
    cur = Path(sys.executable)
    if cur.name.lower() == "pythonw.exe":
        cand = cur.with_name("python.exe")
        if cand.is_file():
            return str(cand)
    return sys.executable


def _python_gui_exe() -> str:
    cur = Path(sys.executable)
    cand = cur.with_name("pythonw.exe")
    if cand.is_file():
        return str(cand)
    return sys.executable


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_for_port(host: str, port: int, timeout: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _port_open(host, port, timeout=0.25):
            return True
        time.sleep(0.15)
    return False


def _spawn_gui(py_args: list[str]) -> subprocess.Popen:
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "QT_ENABLE_HIGHDPI_SCALING": "0",
    }
    return subprocess.Popen(
        [_python_gui_exe(), *py_args],
        cwd=str(ROOT),
        env=env,
    )


def _spawn_console(title: str, win_id: str, py_args: list[str]) -> subprocess.Popen:
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    py_exe = _python_console_exe()
    wt_exe = shutil.which("wt.exe")
    if wt_exe and sys.platform == "win32":
        cmd = [
            wt_exe,
            "-w",
            win_id,
            "--title",
            title,
            "--suppressApplicationTitle",
            "-d",
            str(ROOT),
            py_exe,
            *py_args,
        ]
        return subprocess.Popen(cmd, cwd=str(ROOT), env=env)

    flags = subprocess.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0
    return subprocess.Popen([py_exe, *py_args], cwd=str(ROOT), env=env, creationflags=flags)


def _move_hwnd_visible(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    u32 = ctypes.windll.user32
    dwm = ctypes.windll.dwmapi
    u32.ShowWindow(hwnd, SW_RESTORE)
    wr = wt.RECT()
    er = wt.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(wr))
    res = dwm.DwmGetWindowAttribute(
        wt.HWND(hwnd),
        wt.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
        ctypes.byref(er),
        ctypes.sizeof(er),
    )
    if res == 0:
        pad_l = er.left - wr.left
        pad_t = er.top - wr.top
        pad_r = wr.right - er.right
        pad_b = wr.bottom - er.bottom
    else:
        pad_l = pad_t = pad_r = pad_b = 0
    u32.MoveWindow(hwnd, x - pad_l, y - pad_t, w + pad_l + pad_r, h + pad_t + pad_b, True)


def _find_visible_windows() -> list[tuple[int, str]]:
    u32 = ctypes.windll.user32
    found: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd: int, _lp: int) -> bool:
        if not u32.IsWindowVisible(hwnd):
            return True
        length = u32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        u32.GetWindowTextW(hwnd, buf, length + 1)
        found.append((int(hwnd), buf.value))
        return True

    u32.EnumWindows(cb, 0)
    return found


def _snap_windows_by_title(targets: dict[str, tuple[int, int, int, int]], timeout: float = 6.0) -> None:
    if sys.platform != "win32" or not targets:
        return
    deadline = time.monotonic() + timeout
    matched: dict[str, int] = {}
    while time.monotonic() < deadline and len(matched) < len(targets):
        windows = _find_visible_windows()
        for needle, rect in targets.items():
            if needle in matched:
                continue
            for hwnd, title in windows:
                if needle in title:
                    matched[needle] = hwnd
                    _move_hwnd_visible(hwnd, *rect)
                    break
        if len(matched) < len(targets):
            time.sleep(0.15)
    if matched:
        time.sleep(0.25)
        for needle, hwnd in matched.items():
            _move_hwnd_visible(hwnd, *targets[needle])


def main() -> int:
    _enable_dpi_awareness()

    parser = argparse.ArgumentParser(
        description="Запуск полного демо-стенда КПК Зоны (4 окна в сетке 2x2 на одном экране)"
    )
    parser.add_argument("--host", default="127.0.0.1", help="Адрес подключения клиентов")
    parser.add_argument("--port", type=int, default=9191, help="TCP-порт сервера")
    parser.add_argument("--no-alife", action="store_true", help="Запустить сервер без фоновых NPC")
    parser.add_argument("--no-cli", action="store_true", help="Не открывать консольный CLI-клиент")
    parser.add_argument("--no-gui", action="store_true", help="Не открывать графические окна КПК")
    parser.add_argument(
        "--only-one-gui", action="store_true", help="Открыть только одно окно КПК («Стрелок»)"
    )
    args = parser.parse_args()

    wx, wy, ww, wh = _work_area()
    half_w = ww // 2
    right_w = ww - half_w
    top_h = int(wh * 0.62)
    bot_h = wh - top_h

    rect_tl = (wx, wy, half_w, top_h)
    rect_tr = (wx + half_w, wy, right_w, top_h)
    rect_bl = (wx, wy + top_h, half_w, bot_h)
    rect_br = (wx + half_w, wy + top_h, right_w, bot_h)

    srv_title = f"Сервер КПК Зоны (ZPDA :{args.port})"
    cli_title = f"Консольный КПК — Шустрый_CLI (:{args.port})"
    snap_targets: dict[str, tuple[int, int, int, int]] = {}

    if not _port_open(args.host, args.port):
        srv_cmd = [
            "pda_server.py",
            "--host",
            args.host,
            "--port",
            str(args.port),
            "--debug",
        ]
        if not args.no_alife:
            srv_cmd.append("--alife")
        _spawn_console(srv_title, f"zpda_srv_{args.port}", srv_cmd)
        snap_targets[srv_title] = rect_bl
        if not _wait_for_port(args.host, args.port, timeout=6.0):
            return 1

    if not args.no_gui:
        _spawn_gui(
            [
                "pda_gui.py",
                "--host",
                args.host,
                "--port",
                str(args.port),
                "--callsign",
                "Стрелок",
                "--faction",
                "1",
                "--x",
                "520",
                "--y",
                "520",
                "--auto-connect",
                "--tab",
                "map",
                "--compact",
                "--rect",
                ",".join(map(str, rect_tl)),
            ]
        )
        time.sleep(0.35)

        if not args.only_one_gui:
            _spawn_gui(
                [
                    "pda_gui.py",
                    "--host",
                    args.host,
                    "--port",
                    str(args.port),
                    "--callsign",
                    "Воронин",
                    "--faction",
                    "2",
                    "--x",
                    "475",
                    "--y",
                    "495",
                    "--auto-connect",
                    "--tab",
                    "chat",
                    "--compact",
                    "--rect",
                    ",".join(map(str, rect_tr)),
                ]
            )
            time.sleep(0.30)

    if not args.no_cli:
        _spawn_console(
            cli_title,
            f"zpda_cli_{args.port}",
            [
                "pda_cli.py",
                "--host",
                args.host,
                "--port",
                str(args.port),
                "--callsign",
                "Шустрый_CLI",
                "--faction",
                "1",
                "--debug",
            ],
        )
        snap_targets[cli_title] = rect_br

    _snap_windows_by_title(snap_targets, timeout=6.0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
