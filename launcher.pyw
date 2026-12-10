"""
Steam Card ROI Monitor in one click (desktop shortcut, see create_shortcuts.ps1).

Without arguments: starts the server in the background and opens the page in the
default browser. If the server this launcher started is already running, asks whether
to open the page or stop the server, so one shortcut does both. With --stop: stops it
without asking. No console window: server output goes to data/app.log.
"""
import ctypes
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = int(os.environ.get("PORT", "5000"))
URL = f"http://127.0.0.1:{PORT}"
DATA_DIR = ROOT / "data"
PID_FILE = DATA_DIR / "app.pid"
LOG_FILE = DATA_DIR / "app.log"
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
TITLE = "Steam Card ROI Monitor"


def server_answers() -> bool:
    try:
        with urllib.request.urlopen(URL + "/api/stats", timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


def show_message(text: str, error: bool = False) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10 if error else 0x40)


def ask_open_or_stop() -> str:
    """Yes/No/Cancel box (MB_YESNOCANCEL | MB_ICONQUESTION): 'open', 'stop' or 'cancel'."""
    answer = ctypes.windll.user32.MessageBoxW(
        None,
        "Сервер уже работает.\n\nДа — открыть страницу\nНет — остановить сервер\nОтмена — ничего не делать",
        TITLE, 0x03 | 0x20,
    )
    return {6: "open", 7: "stop"}.get(answer, "cancel")


def saved_pid() -> int | None:
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def is_python_process(pid: int) -> bool:
    """A PID from an old run may now belong to another program: never kill that."""
    out = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, creationflags=NO_WINDOW,
    ).stdout.lower()
    return "python" in out


def start_server() -> bool:
    DATA_DIR.mkdir(exist_ok=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PORT=str(PORT))
    with open(LOG_FILE, "a", encoding="utf-8") as log:
        log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} launcher start ===\n")
        log.flush()
        proc = subprocess.Popen(
            [str(PYTHONW), str(ROOT / "app.py")],
            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, creationflags=NO_WINDOW,
        )
    PID_FILE.write_text(str(proc.pid), encoding="utf-8")
    for _ in range(60):  # up to 30 s
        if server_answers():
            return True
        if proc.poll() is not None:
            return False
        time.sleep(0.5)
    return server_answers()


def stop_server() -> str:
    pid = saved_pid()
    if pid is None or not is_python_process(pid):
        PID_FILE.unlink(missing_ok=True)
        if server_answers():
            return "Сервер запущен не ярлыком: закройте окно, в котором он работает."
        return "Сервер не запущен."
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                   capture_output=True, creationflags=NO_WINDOW)
    PID_FILE.unlink(missing_ok=True)
    return "Сервер остановлен."


def main() -> None:
    if "--stop" in sys.argv:
        show_message(stop_server())
        return
    if server_answers():
        pid = saved_pid()
        if pid is not None and is_python_process(pid):  # started by this launcher
            choice = ask_open_or_stop()
            if choice == "stop":
                show_message(stop_server())
            if choice != "open":
                return
    elif not start_server():
        show_message(f"Сервер не запустился. Подробности в файле\n{LOG_FILE}", error=True)
        return
    webbrowser.open(URL)


if __name__ == "__main__":
    main()
