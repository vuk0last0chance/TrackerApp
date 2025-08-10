# tracker/core.py
import datetime as dt
import os
import platform
import re
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from enum import Enum
from typing import List, Optional, Tuple

import yaml

# Optional deps per-OS
try:
    import psutil  # for Windows process name
except ImportError:
    psutil = None

# Windows only
if platform.system() == "Windows":
    try:
        import win32gui
        import win32process
    except ImportError:
        win32gui = None
        win32process = None


# --- Constants and Enums ---

class GroupBy(Enum):
    SUBJECT = "subject"
    APP = "app"
    TITLE = "title"


# --- Subject Tagging (NEW ENHANCED VERSION) ---

@dataclass
class Subject:
    name: str
    app_patterns: List[re.Pattern]
    title_patterns: List[re.Pattern]


def load_subjects(path: str) -> List[Subject]:
    """Loads and compiles subject patterns from a YAML file, handling app and title patterns separately."""
    if not os.path.exists(path):
        print(f"[warn] subjects file not found: {path}", file=sys.stderr)
        return []

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except Exception as e:
        print(f"[error] Could not read or parse YAML file {path}: {e}", file=sys.stderr)
        return []

    subjects = []
    items = data.get("subjects", []) if isinstance(data, dict) else []
    for item in items:
        name = str(item.get("name", "")).strip()
        if not name:
            continue

        def compile_patterns(key: str) -> List[re.Pattern]:
            patterns = item.get(key, [])
            compiled = []
            if not isinstance(patterns, list): return []
            for p in patterns:
                try:
                    compiled.append(re.compile(p, re.IGNORECASE))
                except re.error as e:
                    print(f"[warn] bad regex in '{key}' for subject '{name}': {p} ({e})", file=sys.stderr)
            return compiled

        app_pats = compile_patterns("app_patterns")
        title_pats = compile_patterns("title_patterns")

        if app_pats or title_pats:
            subjects.append(Subject(name=name, app_patterns=app_pats, title_patterns=title_pats))

    return subjects


def classify(subjects: List[Subject], app: str, title: str) -> Optional[str]:
    """Classifies an activity by checking app and title patterns separately."""
    for subj in subjects:
        # Check for a match in the application name first
        for pat in subj.app_patterns:
            if pat.search(app):
                return subj.name

        # If no app match, check for a match in the window title
        for pat in subj.title_patterns:
            if pat.search(title):
                return subj.name

    return None


# --- Active Window Detection ---

def _sh(cmd: List[str], timeout: float = 1.2) -> str:
    """Helper to run a shell command and return its output."""
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=timeout)
        return (res.stdout or "").strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""


def _get_active_window_windows() -> Tuple[str, str]:
    if win32gui is None or win32process is None:
        return ("", "")
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd: return ("", "")
        title = win32gui.GetWindowText(hwnd) or ""

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        app = ""
        if psutil is not None and pid > 0:
            app = psutil.Process(pid).name()
        return (app, title.strip())
    except Exception:
        return ("", "")  # Title might still be available in some cases, but app name failed


def _get_active_window_macos() -> Tuple[str, str]:
    script_app = 'tell application "System Events" to get name of first application process whose frontmost is true'
    app = _sh(["osascript", "-e", script_app])
    if not app: return ("", "")

    script_title = f'''
        tell application "System Events"
            tell process "{app}"
                try
                    set t to name of front window
                on error
                    set t to ""
                end try
            end tell
        end tell
        return t
    '''
    title = _sh(["osascript", "-e", script_title])
    return (app, title)


def _get_active_window_linux() -> Tuple[str, str]:
    win_id = _sh(["xdotool", "getwindowfocus"])
    if not win_id: return ("", "")

    title = _sh(["xdotool", "getwindowname", win_id])

    wm_class = _sh(["xprop", "-id", win_id, "WM_CLASS"])
    app = ""
    if wm_class and "WM_CLASS(" in wm_class:
        parts = wm_class.split("=")[-1].strip()
        app_names = [s.strip().strip('"').strip("'") for s in parts.split(",")]
        if app_names:
            app = app_names[-1]  # Often the more "human-readable" name
    return (app, title)


def get_active_window() -> Tuple[str, str]:
    """Returns (app_name, window_title). Empty strings on failure."""
    system = platform.system()
    try:
        if system == "Windows":
            return _get_active_window_windows()
        elif system == "Darwin":
            return _get_active_window_macos()
        else:  # Linux and others
            return _get_active_window_linux()
    except Exception:
        return ("", "")


# --- Database and Reporting Logic ---

class DatabaseManager:
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        start_ts REAL NOT NULL,
        end_ts   REAL,
        app      TEXT,
        title    TEXT,
        subject  TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_events_start ON events(start_ts);
    """

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.executescript(self.SCHEMA)

    def insert_event(self, start_ts: float, app: str, title: str, subject: Optional[str]) -> int:
        cur = self.conn.cursor()
        cur.execute(
            "INSERT INTO events(start_ts, app, title, subject) VALUES (?, ?, ?, ?);",
            (start_ts, app, title, subject),
        )
        self.conn.commit()
        return cur.lastrowid

    def update_event_end(self, row_id: int, end_ts: float):
        self.conn.execute("UPDATE events SET end_ts=? WHERE id=?;", (end_ts, row_id))
        self.conn.commit()

    def get_summary(self, since: str, group_by: GroupBy) -> Tuple[List[tuple], float]:
        since_ts = self._parse_since(since)
        now = time.time()

        group_col_map = {
            GroupBy.SUBJECT: "COALESCE(subject, 'Unassigned')",
            GroupBy.APP: "COALESCE(app, '')",
            GroupBy.TITLE: "COALESCE(title, '')",
        }
        group_col = group_col_map[group_by]

        sql = f"""
        SELECT {group_col} as g, SUM(COALESCE(end_ts, :now) - start_ts) as seconds
        FROM events
        WHERE start_ts >= :since
        GROUP BY g
        ORDER BY seconds DESC
        LIMIT 200;
        """
        rows = self.conn.execute(sql, {"now": now, "since": since_ts}).fetchall()
        total_seconds = sum(r[1] for r in rows)
        return rows, total_seconds

    def get_last_events(self, n: int = 20) -> List[tuple]:
        sql = """
        SELECT datetime(start_ts, 'unixepoch', 'localtime'),
               COALESCE(app, ''), COALESCE(title, ''), COALESCE(subject, ''),
               COALESCE(end_ts, strftime('%s', 'now')) - start_ts as dur
        FROM events
        ORDER BY id DESC
        LIMIT :n;
        """
        return self.conn.execute(sql, {"n": n}).fetchall()

    @staticmethod
    def _parse_since(arg: str) -> float:
        arg = arg.strip().lower()
        now = dt.datetime.now()
        if arg == "today":
            return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        if arg.endswith("h") and arg[:-1].isdigit():
            return (now - dt.timedelta(hours=int(arg[:-1]))).timestamp()
        if arg.endswith("d") and arg[:-1].isdigit():
            return (now - dt.timedelta(days=int(arg[:-1]))).timestamp()
        try:
            return dt.datetime.strptime(arg, "%Y-%m-%d").timestamp()
        except ValueError:
            return (now - dt.timedelta(hours=24)).timestamp()

    def close(self):
        self.conn.close()


# --- Utility Functions ---

def format_duration(seconds: float) -> str:
    """Formats seconds into a human-readable string like '1h 05m' or '15m 32s'."""
    seconds = int(seconds)
    if seconds < 0: return "0s"

    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60

    if h > 0:
        return f"{h}h {m:02d}m"
    if m > 0:
        return f"{m}m {s:02d}s"
    return f"{s}s"