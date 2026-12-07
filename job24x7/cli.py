"""Command line for Job24x7."""

import argparse
import json
import sqlite3
import sys
import time
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from .approval import approve, keygen
from .collect_jobs import normalize, now_utc
from .google_tracker import TrackerError
from .profile import WorkflowError, read_json
from .semantic import DEFAULT_BATCH_SIZE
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
    init.add_argument("--google-auth", choices=("service-account", "oauth"),
                      help="Google tracker authentication. New trackers default to service-account.")
    commands.add_parser("profile-status", help="Show which CV and search setup details are missing")
    commands.add_parser("save-profile", help="Save only confirmed candidate details").add_argument("input", type=Path)
    commands.add_parser("demo", help="Run an entirely synthetic search offline")
    search = commands.add_parser("search", help="Fetch and rank jobs without an agent")
    search.add_argument("--title", action="append", default=[], help="Target role. Repeat for another role.")
    search.add_argument("--hours", type=int, help="Rolling posting window in hours")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--include-review", action="store_true", help="Include leads needing date or level evidence")
    search.add_argument("--eligibility", choices=("eligible", "unknown"), help="Filter results by candidate eligibility")
    commands.add_parser("audit", help="Read local submission and tracker evidence").add_argument("--job-id")
    commands.add_parser("dry-run", help="Preview available form answers without exposing values").add_argument("input", type=Path)
    commands.add_parser("collect", help="Fetch feeds and import alerts").add_argument("--no-mail", action="store_true")
    watch = commands.add_parser("watch", help="Keep fetching and retry queued tracker updates")
    watch.add_argument("--interval", type=int, default=1800, help="Seconds between cycles, at least 900")
    watch.add_argument("--no-mail", action="store_true")
    listing = commands.add_parser("list", help="List discovered vacancies")
    listing.add_argument("--scope", choices=("fresh", "review", "all"), default="fresh")
    listing.add_argument("--limit", type=int, default=25)
    listing.add_argument("--hours", type=int, help="Use a different posting window for this listing")
    listing.add_argument("--eligibility", choices=("eligible", "ineligible", "unknown"),
                         help="Filter eligibility. Use --scope all to inspect exclusions.")
    semantic = commands.add_parser("semantic-candidates", help="Prepare job and CV evidence for a host agent")
    semantic.add_argument("--hours", type=int, help="Rolling posting window in hours")
    semantic.add_argument("--limit", type=int, default=DEFAULT_BATCH_SIZE)
    semantic.add_argument("--offset", type=int, default=0)
    semantic.add_argument("--eligibility", choices=("eligible", "unknown"))
    semantic.add_argument("--job-id", action="append", help="Reload evidence for this posting. Repeat for multiple IDs.")
    review = commands.add_parser("review-semantic-matches", help="Validate host agent judgments from a private JSON file")
    review.add_argument("input", type=Path, help="JSON object with assessments, hours and optional eligibility")
    commands.add_parser("show").add_argument("job_id")
    commands.add_parser("reviewer-keygen", help="Create an encrypted application signing key").add_argument("path", type=Path)
    approval = commands.add_parser("approve", help="Review and sign one application request")
    approval.add_argument("request", type=Path)
    approval.add_argument("--key", type=Path, required=True)
    for name in ("verify", "verify-greenhouse", "prepare", "request-approval", "begin", "receipt", "response", "release"):
        command = commands.add_parser(name)
        command.add_argument("input", type=Path, help="Private UTF-8 JSON input object")
    commands.add_parser("sync", help="Retry pending tracker updates")
    return parser


def print_json(result, stream=None):
    print(json.dumps(result, ensure_ascii=True, indent=2), file=stream, flush=True)


def demo():
    """Exercise the actual candidate and date rules with fictional records."""
    with TemporaryDirectory(prefix="job24x7-demo-") as folder:
        work = Workflow(Path(folder))
        work.init()
        work.save_profile({"targets": {"titles": ["Data Analyst"], "career_stage": "fresher",
                                       "levels": ["entry", "junior"], "freshness_hours": 24}}, confirmed=True)
        now = now_utc()
        for slug, title, age in (("atlas", "Junior Data Analyst", 6), ("birch", "Graduate Data Analyst", 10),
                                 ("cedar", "Junior Data Analyst", None)):
            date = (now - timedelta(hours=age)).isoformat() if age is not None else None
            job = normalize(
                {"adapter": "greenhouse", "name": "Synthetic example", "slug": slug, "company": f"{slug.title()} Example"},
                {"id": 1, "title": title, "absolute_url": f"https://{slug}.example/jobs/1", "first_published": date},
                now.isoformat(),
            )
            work.save_job_review(job)
        return {
            "mode": "offline synthetic demo",
            "posting_window_hours": 24,
            "verified_matches": work.list_jobs("fresh", 20, ranked=True),
            "review_leads": work.list_jobs("review", 20, ranked=True),
        }


def main(argv=None):
    args = make_parser().parse_args(argv)
    work = Workflow(args.home)
    try:
        if args.command == "init":
            if args.google_auth and not args.google_sheet:
                raise WorkflowError("--google-auth requires --google-sheet.")
            target = None
            if args.excel:
                target = {"kind": "excel", "path": str(args.excel.resolve()), "tab": args.tab}
            elif args.google_sheet:
                if args.gid < 0 or not args.google_sheet.replace("-", "").replace("_", "").isalnum():
                    raise WorkflowError("Use a spreadsheet ID and nonnegative numeric gid.")
                target = {"kind": "google", "spreadsheet_id": args.google_sheet, "gid": args.gid}
                if args.google_auth is not None:
                    target["auth"] = args.google_auth
                elif not work.config_file.exists():
                    target["auth"] = "service-account"
                else:
                    active = work.settings()["tracker"]
                    if "auth" in active:
                        target["auth"] = active["auth"]
            result = work.init(target)
        elif args.command == "profile-status":
            result = work.profile_status()
        elif args.command == "save-profile":
            payload = read_json(args.input)
            if not isinstance(payload, dict):
                raise WorkflowError("The command input must be a JSON object.")
            result = work.save_profile(**payload)
        elif args.command == "demo":
            result = demo()
        elif args.command == "search":
            result = work.search(args.title, args.hours, args.limit, args.include_review, eligibility=args.eligibility)
        elif args.command == "audit":
            result = work.audit(args.job_id)
        elif args.command == "dry-run":
            payload = read_json(args.input)
            if not isinstance(payload, dict):
                raise WorkflowError("The command input must be a JSON object.")
            result = work.dry_run(**payload)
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
                    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, TrackerError) as error:
                        print_json({operation: f"Cycle failed ({type(error).__name__}); run {operation} for details."}, sys.stderr)
                time.sleep(args.interval)
        elif args.command == "list":
            result = work.list_jobs(args.scope, args.limit, args.hours, eligibility=args.eligibility)
        elif args.command == "semantic-candidates":
            result = work.semantic_candidates(args.hours, args.limit, args.offset, args.eligibility, args.job_id)
        elif args.command == "show":
            result = work.show(args.job_id)
        elif args.command == "reviewer-keygen":
            result = keygen(args.path)
        elif args.command == "approve":
            result = approve(args.request, args.key)
        elif args.command == "sync":
            result = work.sync()
        else:
            payload = read_json(args.input)
            if not isinstance(payload, dict):
                raise WorkflowError("The command input must be a JSON object.")
            result = getattr(work, args.command.replace("-", "_"))(**payload)
        print_json(result)
        return 2 if isinstance(result, dict) and result.get("pending") else 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, TrackerError) as error:
        print(f"Job24x7: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
