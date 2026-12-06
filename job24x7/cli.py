"""Command line for Job24x7."""

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

from .google_tracker import TrackerError
from .profile import WorkflowError, read_json
from .workflow import Workflow


def make_parser():
    parser = argparse.ArgumentParser(prog="job24x7", description=__doc__)
    parser.add_argument("--home", type=Path, help="Private profile directory, defaults to JOB24X7_HOME")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Create a private profile and default Excel workbook")
    targets = init.add_mutually_exclusive_group()
    targets.add_argument("--excel", type=Path, help="Existing workbook using the Job24x7 header")
    targets.add_argument("--google-sheet", help="Explicit Google spreadsheet ID")
    init.add_argument("--tab", default="Applications")
    init.add_argument("--gid", type=int, default=0)
    commands.add_parser("profile-status", help="Show which CV and search setup details are missing")
    commands.add_parser("save-profile", help="Save only confirmed candidate details").add_argument("input", type=Path)
    commands.add_parser("collect", help="Fetch feeds and import alerts").add_argument("--no-mail", action="store_true")
    watch = commands.add_parser("watch", help="Keep fetching and retry queued tracker updates")
    watch.add_argument("--interval", type=int, default=1800, help="Seconds between cycles, at least 900")
    watch.add_argument("--no-mail", action="store_true")
    listing = commands.add_parser("list", help="List discovered vacancies")
    listing.add_argument("--scope", choices=("fresh", "review", "all"), default="fresh")
    listing.add_argument("--limit", type=int, default=25)
    listing.add_argument("--hours", type=int, help="Use a different posting window for this listing")
    commands.add_parser("show").add_argument("job_id")
    for name in ("verify", "prepare", "begin", "receipt", "response", "release"):
        command = commands.add_parser(name)
        command.add_argument("input", type=Path, help="Private UTF-8 JSON input object")
    commands.add_parser("sync", help="Retry pending tracker updates")
    return parser


def print_json(result, stream=None):
    print(json.dumps(result, ensure_ascii=True, indent=2), file=stream, flush=True)


def main(argv=None):
    args = make_parser().parse_args(argv)
    work = Workflow(args.home)
    try:
        if args.command == "init":
            target = None
            if args.excel:
                target = {"kind": "excel", "path": str(args.excel.resolve()), "tab": args.tab}
            elif args.google_sheet:
                if args.gid < 0 or not args.google_sheet.replace("-", "").replace("_", "").isalnum():
                    raise WorkflowError("Use a spreadsheet ID and nonnegative numeric gid.")
                target = {"kind": "google", "spreadsheet_id": args.google_sheet, "gid": args.gid}
            result = work.init(target)
        elif args.command == "profile-status":
            result = work.profile_status()
        elif args.command == "save-profile":
            payload = read_json(args.input)
            if not isinstance(payload, dict):
                raise WorkflowError("The command input must be a JSON object.")
            result = work.save_profile(**payload)
        elif args.command == "collect":
            result = work.fetch(not args.no_mail)
        elif args.command == "watch":
            if args.interval < 900:
                raise WorkflowError("The watch interval must be at least 900 seconds.")
            work.settings()
            while True:
                for operation, run in (("sync", work.sync), ("collect", lambda: work.fetch(not args.no_mail))):
                    try:
                        print_json({operation: run()})
                    except (OSError, ValueError, sqlite3.Error, TrackerError) as error:
                        print_json({operation: f"Cycle failed ({type(error).__name__}); run {operation} for details."}, sys.stderr)
                time.sleep(args.interval)
        elif args.command == "list":
            result = work.list_jobs(args.scope, args.limit, args.hours)
        elif args.command == "show":
            result = work.get(args.job_id)
        elif args.command == "sync":
            result = work.sync()
        else:
            payload = read_json(args.input)
            if not isinstance(payload, dict):
                raise WorkflowError("The command input must be a JSON object.")
            result = getattr(work, args.command)(**payload)
        print_json(result)
        return 2 if isinstance(result, dict) and result.get("pending") else 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, TrackerError) as error:
        print(f"Job24x7: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
