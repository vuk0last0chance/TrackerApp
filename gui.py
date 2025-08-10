# tracker/gui.py
import os
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
from typing import Optional

from . import core

# --- Constants ---
STATUS_STOPPED = "Stopped"
STATUS_RUNNING = "Running"
STATUS_ERROR = "Error"


# --- TrackerWorker (Unchanged from previous version) ---
class TrackerWorker(threading.Thread):
    def __init__(self, db_path: str, subjects_path: str, poll_interval: float, on_error=None):
        super().__init__(daemon=True)
        # ... (This class is identical to the previous version, so I am omitting it for brevity)
        self.db_path = db_path
        self.subjects_path = subjects_path
        self.poll_interval = max(0.5, poll_interval)
        self.on_error = on_error
        self.stop_event = threading.Event()
        self.db_manager: Optional[core.DatabaseManager] = None
        self.subjects: list = []
        self.current_row_id: Optional[int] = None

    def reload_subjects(self):
        self.subjects = core.load_subjects(self.subjects_path)

    def run(self):
        try:
            self.db_manager = core.DatabaseManager(self.db_path)
            self.reload_subjects()
            last_app, last_title = "", ""
            while not self.stop_event.is_set():
                app, title = core.get_active_window()
                now = time.time()
                if app != last_app or title != last_title:
                    if self.current_row_id is not None:
                        self.db_manager.update_event_end(self.current_row_id, now)
                    subj = core.classify(self.subjects, app or "", title or "")
                    self.current_row_id = self.db_manager.insert_event(now, app or "", title or "", subj)
                    last_app, last_title = app, title
                time.sleep(self.poll_interval)
        except Exception as e:
            if self.on_error: self.on_error(e)
        finally:
            if self.current_row_id is not None and self.db_manager:
                self.db_manager.update_event_end(self.current_row_id, time.time())
            if self.db_manager: self.db_manager.close()

    def stop(self):
        self.stop_event.set()


# --- Main Application Window ---
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Focus Tracker")
        self.geometry("820x520")
        self.minsize(600, 400)

        # State Variables
        self.db_path = tk.StringVar(value="activity.sqlite3")
        self.subjects_path = tk.StringVar(value="subjects.yaml")
        self.poll_interval = tk.DoubleVar(value=2.0)
        self.since_filter = tk.StringVar(value="today")
        self.group_by_filter = tk.StringVar(value="Categorized by Subject")
        self.status = tk.StringVar(value=STATUS_STOPPED)

        self.worker: Optional[TrackerWorker] = None
        self.db_reader: Optional[core.DatabaseManager] = None

        self._build_ui()
        self._setup_periodic_refresh()

    def _build_ui(self):
        # ... (Control panel setup is similar)
        main_frame = ttk.Frame(self, padding=10)
        main_frame.pack(fill=tk.BOTH, expand=True)
        self._create_control_panel(main_frame)
        self._create_filter_panel(main_frame)
        self._create_treeview_panel(main_frame)
        self._create_status_bar(main_frame)
        try:
            ttk.Style(self).theme_use("clam")
        except tk.TclError:
            pass

    def _create_control_panel(self, parent):
        # ... (This function is mostly unchanged)
        frame = ttk.LabelFrame(parent, text="Tracker Controls", padding=10)
        frame.pack(fill=tk.X, pady=(0, 10))
        frame.columnconfigure(1, weight=1);
        frame.columnconfigure(4, weight=1)
        ttk.Label(frame, text="Database:").grid(row=0, column=0, sticky="w", padx=(0, 5))
        ttk.Entry(frame, textvariable=self.db_path).grid(row=0, column=1, sticky="ew")
        ttk.Button(frame, text="...", width=3, command=self._choose_db).grid(row=0, column=2, padx=5)
        ttk.Label(frame, text="Subjects File:").grid(row=0, column=3, sticky="w", padx=(10, 5))
        ttk.Entry(frame, textvariable=self.subjects_path).grid(row=0, column=4, sticky="ew")
        ttk.Button(frame, text="...", width=3, command=self._choose_subjects).grid(row=0, column=5, padx=5)
        ttk.Label(frame, text="Poll (s):").grid(row=1, column=0, sticky="w", pady=(10, 0))
        ttk.Spinbox(frame, from_=0.5, to=10, increment=0.5, textvariable=self.poll_interval, width=6).grid(row=1,
                                                                                                           column=1,
                                                                                                           sticky="w",
                                                                                                           pady=(10, 0))
        buttons = ttk.Frame(frame);
        buttons.grid(row=1, column=3, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Start", command=self.start_tracking).pack(side=tk.LEFT)
        ttk.Button(buttons, text="Stop", command=self.stop_tracking).pack(side=tk.LEFT, padx=(5, 0))

    def _create_filter_panel(self, parent):
        frame = ttk.LabelFrame(parent, text="Display Options", padding=10)
        frame.pack(fill=tk.X)

        ttk.Label(frame, text="Show data since:").grid(row=0, column=0, sticky="w", padx=(0, 5))
        ttk.Combobox(frame, textvariable=self.since_filter, values=["today", "24h", "7d"], width=10,
                     state="readonly").grid(row=0, column=1)

        ttk.Label(frame, text="View:").grid(row=0, column=2, sticky="w", padx=(20, 5))
        # THIS IS THE NEW WORKFLOW CONTROL
        group_values = ["Categorized by Subject", "Uncategorized by App", "Uncategorized by Title"]
        combo = ttk.Combobox(frame, textvariable=self.group_by_filter, values=group_values, width=25, state="readonly")
        combo.grid(row=0, column=3)
        combo.bind("<<ComboboxSelected>>", lambda e: self.refresh_table())

        frame.columnconfigure(4, weight=1)
        ttk.Button(frame, text="Refresh Now", command=self.refresh_table).grid(row=0, column=5, sticky="e")

    def _create_treeview_panel(self, parent):
        frame = ttk.Frame(parent)
        frame.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
        cols = ("group", "time", "percent")
        self.tree = ttk.Treeview(frame, columns=cols, show="headings")
        self.tree.heading("group", text="Item")
        # ... (rest is the same)
        self.tree.heading("time", text="Time Spent");
        self.tree.heading("percent", text="% of Total")
        self.tree.column("group", width=500, anchor="w", stretch=tk.YES)
        self.tree.column("time", width=120, anchor="e", stretch=tk.NO)
        self.tree.column("percent", width=80, anchor="e", stretch=tk.NO)
        vsb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        # BIND RIGHT-CLICK EVENT
        self.tree.bind("<Button-3>", self._show_context_menu)

    def _create_status_bar(self, parent):
        # ... (Unchanged)
        frame = ttk.Frame(parent, padding=(5, 5, 0, 0));
        frame.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Label(frame, text="Status:").pack(side=tk.LEFT)
        ttk.Label(frame, textvariable=self.status, font=("", 10, "bold")).pack(side=tk.LEFT, padx=5)

    def _show_context_menu(self, event):
        """Display a context menu on right-click to categorize items."""
        view_mode = self.group_by_filter.get()
        if "Uncategorized" not in view_mode:
            return  # Only show menu in uncategorized views

        item_id = self.tree.identify_row(event.y)
        if not item_id: return

        self.tree.selection_set(item_id)
        item_text = self.tree.item(item_id, "values")[0]

        menu = tk.Menu(self, tearoff=0)

        # Sub-menu for assigning to an existing subject
        assign_menu = tk.Menu(menu, tearoff=0)
        subjects = core.load_subjects(self.subjects_path.get())
        subject_names = sorted([s.name for s in subjects])

        for name in subject_names:
            assign_menu.add_command(label=name, command=lambda n=name: self._assign_item_to_subject(item_text, n))

        menu.add_cascade(label="Assign to Subject", menu=assign_menu)
        menu.add_separator()
        menu.add_command(label="Assign to NEW Subject...", command=lambda: self._assign_item_to_new_subject(item_text))

        menu.tk_popup(event.x_root, event.y_root)

    def _assign_item_to_subject(self, item_pattern: str, subject_name: str):
        """Saves a new rule for the selected item and subject."""
        if not subject_name: return

        view_mode = self.group_by_filter.get()
        pattern_type = "app_patterns" if "by App" in view_mode else "title_patterns"

        try:
            core.save_rule(self.subjects_path.get(), subject_name, pattern_type, item_pattern)

            # Hot-reload subjects in the running worker thread
            if self.worker and self.worker.is_alive():
                self.worker.reload_subjects()

            messagebox.showinfo("Success", f"Rule saved!\n'{item_pattern}' is now assigned to '{subject_name}'.")
            self.refresh_table()
        except Exception as e:
            messagebox.showerror("Error", f"Could not save rule: {e}")

    def _assign_item_to_new_subject(self, item_pattern: str):
        """Prompts for a new subject name and then assigns the item."""
        new_subject_name = simpledialog.askstring("New Subject", "Enter the name for the new subject:", parent=self)
        if new_subject_name and new_subject_name.strip():
            self._assign_item_to_subject(item_pattern, new_subject_name.strip())

    def refresh_table(self):
        db_file = self.db_path.get()
        if not os.path.exists(db_file):
            self.tree.delete(*self.tree.get_children())
            return

        try:
            if not self.db_reader or self.db_reader.db_path != db_file:
                if self.db_reader: self.db_reader.close()
                self.db_reader = core.DatabaseManager(db_file)

            view_mode = self.group_by_filter.get()
            group_by = core.GroupBy.SUBJECT
            filter_unassigned = False

            if view_mode == "Categorized by Subject":
                self.tree.heading("group", text="Subject")
            elif view_mode == "Uncategorized by App":
                self.tree.heading("group", text="Uncategorized Application (Right-click to assign)")
                group_by = core.GroupBy.APP
                filter_unassigned = True
            elif view_mode == "Uncategorized by Title":
                self.tree.heading("group", text="Uncategorized Window Title (Right-click to assign)")
                group_by = core.GroupBy.TITLE
                filter_unassigned = True

            rows, total_seconds = self.db_reader.get_summary(self.since_filter.get(), group_by, filter_unassigned)

            self.tree.delete(*self.tree.get_children())
            for group_name, seconds in rows:
                if not group_name: continue  # Skip empty groups
                percent = (seconds / total_seconds * 100.0) if total_seconds > 0 else 0
                self.tree.insert("", "end", values=(str(group_name), core.format_duration(seconds), f"{percent:.1f}"))
        except Exception as e:
            print(f"Error refreshing table: {e}")
            self.status.set(STATUS_ERROR)

    # --- Other methods (mostly unchanged) ---
    def _setup_periodic_refresh(self):
        self.after(5000, self._setup_periodic_refresh)

    def start_tracking(self):  # ... (Unchanged)
        if self.worker and self.worker.is_alive(): return messagebox.showinfo("Tracker", "Tracker is already running.")
        self.worker = TrackerWorker(self.db_path.get(), self.subjects_path.get(), self.poll_interval.get(),
                                    self._on_worker_error);
        self.worker.start();
        self.status.set(STATUS_RUNNING)

    def stop_tracking(self):  # ... (Unchanged)
        if not self.worker or not self.worker.is_alive(): self.status.set(STATUS_STOPPED); return
        self.worker.stop();
        self.worker.join(timeout=3.0);
        self.worker = None;
        self.status.set(STATUS_STOPPED);
        self.refresh_table()

    def _on_worker_error(self, e: Exception):
        self.status.set(STATUS_ERROR); messagebox.showerror("Tracker Error", f"Error in tracker thread:\n\n{e}")

    def _choose_db(self):  # ... (Unchanged)
        path = filedialog.asksaveasfilename(title="DB File", initialfile=self.db_path.get(),
                                            defaultextension=".sqlite3");
        if path: self.db_path.set(path); self.refresh_table()

    def _choose_subjects(self):  # ... (Unchanged)
        path = filedialog.askopenfilename(title="Subjects File", initialfile=self.subjects_path.get(),
                                          filetypes=[("YAML", "*.yaml *.yml")])
        if path: self.subjects_path.set(path)

    def on_closing(self):  # ... (Unchanged)
        if self.worker and self.worker.is_alive():
            if messagebox.askyesno("Exit", "Tracker is running. Stop and exit?"): self.stop_tracking(); self.destroy()
        else:
            self.destroy()