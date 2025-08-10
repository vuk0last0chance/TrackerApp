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

# --- Platform-specific imports ---
try:
    import psutil
except ImportError:
    psutil = None
if platform.system() == "Windows":
    try:
        import win32gui
        import win32process
    except ImportError:
        win32gui = win32process = None


# --- Enums and Data Classes ---
class GroupBy(Enum):
    SUBJECT = "subject"
    APP = "app"
    TITLE = "title"


@dataclass
class Subject:
    name: str
    app_patterns: List[re.Pattern]
    title_patterns: List[re.Pattern]


# --- Core Logic Functions ---
def load_subjects(path: str) -> List[Subject]:
    """Loads and compiles subject patterns from a YAML file, creating it if it doesn't exist."""
    if not os.path.exists(path):
        with open(path, "w") as f:
            yaml.dump({"subjects": []}, f)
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
        for pat in subj.app_patterns:
            if pat.search(app):
                return subj.name
        for pat in subj.title_patterns:
            if pat.search(title):
                return subj.name
    return None


def save_rule(subjects_path: str, subject_name: str, pattern_type: str, new_pattern: str):
    """Adds a new pattern to a subject in the YAML file and saves it."""
    try:
        with open(subjects_path, 'r') as f:
            data = yaml.safe_load(f) or {"subjects": []}
    except FileNotFoundError:
        data = {"subjects": []}

    subjects = data.get("subjects", [])

    subject_entry = next((s for s in subjects if s.get("name") == subject_name), None)

    if subject_entry is None:
        subject_entry = {"name": subject_name, "app_patterns": [], "title_patterns": []}
        subjects.append(subject_entry)

    pattern_list = subject_entry.setdefault(pattern_type, [])
    if new_pattern not in pattern_list:
        pattern_list.append(new_pattern)

    data["subjects"] = subjects

    with open(subjects_path, 'w') as f:
        yaml.dump(data, f, sort_keys=False, default_flow_style=False)


# --- Active Window Detection (Full Implementation) ---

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
        if not hwnd:
            return ("", "")
        title = win32gui.GetWindowText(hwnd) or ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        app = ""
        if psutil and pid > 0:
            app = psutil.Process(pid).name()
        return (app, title.strip())
    except Exception:
        return ("", "")


def _get_active_window_macos() -> Tuple[str, str]:
    script_app = 'tell application "System Events" to get name of first application process whose frontmost is true'
    app = _sh(["osascript", "-e", script_app])
    if not app:
        return ("", "")

    script_title = f'''
        tell application "System Events" to tell process "{app}" to get name of front window
    '''
    title = _sh(["osascript", "-e", script_title])
    return (app, title)


def _get_active_window_linux() -> Tuple[str, str]:
    win_id = _sh(["xdotool", "getwindowfocus"])
    if not win_id:
        return ("", "")

    title = _sh(["xdotool", "getwindowname", win_id])

    wm_class = _sh(["xprop", "-id", win_id, "WM_CLASS"])
    app = ""
    if wm_class and "WM_CLASS(" in wm_class:
        parts = wm_class.split("=")[-1].strip()
        app_names = [s.strip().strip('"').strip("'") for s in parts.split(",")]
        if app_names:
            app = app_names[-1]
    return (app, title)



def get_active_window() -> Tuple[str, str]:
    """Returns the real (app_name, window_title) for the current platform."""
    system = platform.system()
    try:
        if system == "Windows":
            return _get_active_window_windows()
        elif system == "Darwin":
            return _get_active_window_macos()
        else:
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
        cur.execute("INSERT INTO events(start_ts, app, title, subject) VALUES (?, ?, ?, ?);",
                    (start_ts, app, title, subject))
        self.conn.commit()
        return cur.lastrowid

    def update_event_end(self, row_id: int, end_ts: float):
        self.conn.execute("UPDATE events SET end_ts=? WHERE id=?;", (end_ts, row_id))
        self.conn.commit()

    def get_summary(self, since: str, group_by: GroupBy, filter_unassigned: bool = False) -> Tuple[List[tuple], float]:
        since_ts = self._parse_since(since)
        now = time.time()

        group_col_map = {
            GroupBy.SUBJECT: "COALESCE(subject, 'Unassigned')",
            GroupBy.APP: "COALESCE(app, '')",
            GroupBy.TITLE: "COALESCE(title, '')",
        }
        # Use .value to get the string from the enum
        group_col = group_col_map.get(GroupBy(group_by.value), "COALESCE(subject, 'Unassigned')")

        where_clause = "WHERE start_ts >= :since"
        if filter_unassigned:
            where_clause += " AND subject IS NULL"

        sql = f"""
        SELECT {group_col} as g, SUM(COALESCE(end_ts, :now) - start_ts) as seconds
        FROM events
        {where_clause}
        GROUP BY g
        HAVING seconds > 1
        ORDER BY seconds DESC
        LIMIT 300;
        """
        rows = self.conn.execute(sql, {"now": now, "since": since_ts}).fetchall()
        total_seconds = sum(r[1] for r in rows)
        return rows, total_seconds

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