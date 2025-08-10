# main.py
import argparse
import sys
from tracker import core, gui


def run_cli_report(args):
    """Handles the 'report' command for the CLI."""
    db = core.DatabaseManager(args.db)
    try:
        group_by = core.GroupBy(args.group)
        rows, total = db.get_summary(args.since, group_by)

        print(f"--- Report since '{args.since}' grouped by '{args.group}' ---")
        if not rows:
            print("(No data found for this period)")
            return

        # Simple text formatting
        max_len = max(len(str(r[0])) for r in rows) if rows else 0
        header = f"{'Group':<{max_len}}  {'Time Spent':>12}  {'Percentage'}"
        print(header)
        print("-" * len(header))

        for name, secs in rows:
            percent = (secs / total * 100.0) if total > 0 else 0
            print(f"{str(name):<{max_len}}  {core.format_duration(secs):>12}  {percent:10.1f}%")

        print("-" * len(header))
        print(f"{'Total':<{max_len}}  {core.format_duration(total):>12}  {'100.0%':>10}")

    finally:
        db.close()


def run_gui(args):
    """Launches the Tkinter GUI application."""
    app = gui.App()
    app.protocol("WM_DELETE_WINDOW", app.on_closing)
    app.mainloop()


def main():
    parser = argparse.ArgumentParser(description="A simple time tracking utility for focus and study.")
    subparsers = parser.add_subparsers(dest="command", help="Available commands")
    subparsers.required = True

    # GUI command (default if no command is given)
    p_gui = subparsers.add_parser("gui", help="Launch the graphical user interface.")
    p_gui.set_defaults(func=run_gui)

    # Report command
    p_report = subparsers.add_parser("report", help="Generate a report from the command line.")
    p_report.add_argument("--db", default="activity.sqlite3", help="Path to the database file.")
    p_report.add_argument("--since", default="today", help="Time range (e.g., today, 24h, 7d, YYYY-MM-DD).")
    p_report.add_argument("--group", default="subject", choices=[e.value for e in core.GroupBy],
                          help="How to group the results.")
    p_report.set_defaults(func=run_cli_report)

    # If no command is specified, default to GUI
    args = parser.parse_args(sys.argv[1:] if sys.argv[1:] else ['gui'])
    args.func(args)


if __name__ == "__main__":
    main()