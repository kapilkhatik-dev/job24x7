"""Keep the standard application tracker in an Excel workbook or a Google Sheet."""

import json
import os
import shutil
import tempfile
from datetime import date
from pathlib import Path

from .collect_jobs import canonical_url
from .google_tracker import (
    COLUMNS,
    OAUTH_TOKEN_URL,
    REFRESH_ENV,
    SCOPE,
    Tracker,
    TrackerError,
    saved_refresh_config,
)
from .profile import WorkflowError

HEADER = list(COLUMNS.values())
FIELDS = list(COLUMNS)
PENDING = {"", "new", "pending", "draft", "ready", "in progress", "awaiting confirmation"}


def matching_rows(records, application):
    url = canonical_url(application["job_url"])
    matches = [row for row in records if str(row["application_id"]) == application["application_id"]
               or (row.get("job_url") and canonical_url(row["job_url"]) == url)]
    if len(matches) > 1:
        raise WorkflowError("Multiple tracker rows match this application. Resolve the duplicate before syncing.")
    return matches[0] if matches else None


def modifications(existing, application, response):
    if response:
        if existing is None:
            raise WorkflowError("The tracker is missing the submission row. Sync the submission first.")
        old_status = str(existing.get("status", "")).casefold()
        terminal = {"rejected", "withdrawn", "accepted"}
        if old_status in terminal and old_status != response["status"].casefold():
            raise WorkflowError("The tracker already has a terminal status. Reconcile it before changing status.")
        return {name: value for name, value in response.items() if existing.get(name) != value}
    if existing is None:
        return application
    values = {}
    if str(existing.get("status", "")).casefold() in PENDING:
        values["status"] = application["status"]
    for field in ("date_applied", "submission_proof", "cv_version", "company", "job_title", "job_url"):
        if not existing.get(field) and application.get(field):
            values[field] = application[field]
    return values


class ExcelTracker:
    def __init__(self, path, tab):
        self.path = Path(path)
        self.tab = tab
        if self.path.suffix.casefold() != ".xlsx":
            raise WorkflowError("Excel tracker path must end in .xlsx.")

    def workbook(self, create=False):
        from openpyxl import Workbook, load_workbook
        from openpyxl.styles import Font, PatternFill

        if self.path.exists():
            book = load_workbook(self.path)
            if self.tab not in book.sheetnames:
                book.close()
                raise WorkflowError("The supplied workbook does not have the configured tracker tab.")
            sheet = book[self.tab]
            if [sheet.cell(1, column).value for column in range(1, len(HEADER) + 1)] != HEADER:
                book.close()
                raise WorkflowError("The selected tracker tab must use the Job24x7 header row.")
            return book, sheet
        if not create:
            raise WorkflowError("The Excel tracker does not exist. Run job24x7 init first.")
        book = Workbook()
        sheet = book.active
        sheet.title = self.tab
        sheet.append(HEADER)
        sheet.freeze_panes = "D2"
        sheet.auto_filter.ref = "A1:Q1"
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="23394C")
            sheet.column_dimensions[cell.column_letter].width = max(16, len(cell.value) + 3)
        for column in ("D", "E", "N", "Q"):
            sheet.column_dimensions[column].width = 37
        return book, sheet

    def save(self, book):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix=".tracker-", suffix=".xlsx", dir=self.path.parent)
        try:
            os.close(descriptor)
            book.save(name)
            os.replace(name, self.path)
        finally:
            Path(name).unlink(missing_ok=True)

    def backup_before_write(self):
        backup = self.path.with_name(self.path.stem + ".before-job24x7.xlsx")
        with self.path.open("rb") as original:
            try:
                saved = backup.open("xb")
            except FileExistsError:
                return
            try:
                with saved:
                    shutil.copyfileobj(original, saved)
            except BaseException:
                backup.unlink(missing_ok=True)
                raise

    def ensure(self, create=False):
        existed = self.path.exists()
        book, _ = self.workbook(create)
        try:
            if not existed:
                self.save(book)
        finally:
            book.close()

    @staticmethod
    def rows(sheet):
        for index, values in enumerate(sheet.iter_rows(min_row=2, max_col=len(HEADER), values_only=True), 2):
            if values[0]:
                row = dict(zip(FIELDS, values))
                yield index, row

    def existing(self, application):
        book, sheet = self.workbook()
        try:
            return matching_rows([row for _, row in self.rows(sheet)], application)
        finally:
            book.close()

    def sync(self, application, response=None):
        book, sheet = self.workbook()
        try:
            rows = list(self.rows(sheet))
            existing = matching_rows([row for _, row in rows], application)
            changes = modifications(existing, application, response)
            if not changes:
                return
            index = next(index for index, row in rows if row is existing) if existing else sheet.max_row + 1
            for field, value in changes.items():
                cell = sheet.cell(index, FIELDS.index(field) + 1)
                cell.value = value
                if field in {"date_applied", "follow_up_date"} and value:
                    cell.value = date.fromisoformat(value)
                    cell.number_format = "yyyy-mm-dd"
                elif isinstance(value, str):
                    cell.data_type = "s"
            sheet.auto_filter.ref = f"A1:Q{sheet.max_row}"
            self.backup_before_write()
            self.save(book)
        finally:
            book.close()


def service_account_session():
    filename = os.environ.get("JOB24X7_GOOGLE_SERVICE_ACCOUNT_FILE")
    if not filename:
        raise WorkflowError("Set JOB24X7_GOOGLE_SERVICE_ACCOUNT_FILE to the private tracker service-account key file.")
    try:
        from google.auth.exceptions import GoogleAuthError
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.service_account import Credentials
    except ImportError as error:
        raise WorkflowError("Install job24x7[google] to use a Google service account.") from error
    try:
        with Path(filename).expanduser().open("rb") as stream:
            raw = stream.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024:
            raise ValueError
        info = json.loads(raw)
        if (not isinstance(info, dict) or info.get("type") != "service_account"
                or info.get("token_uri") != OAUTH_TOKEN_URL):
            raise ValueError
        credentials = Credentials.from_service_account_info(info, scopes=[SCOPE])
    except (OSError, GoogleAuthError, ValueError) as error:
        raise TrackerError("Could not load the dedicated Google tracker service-account key.") from error
    return AuthorizedSession(credentials)


class GoogleTracker:
    def __init__(self, spreadsheet_id, gid, auth="oauth"):
        if auth == "service-account":
            self.tracker = Tracker(service_account_session(), spreadsheet_id, gid)
            return
        if auth != "oauth":
            raise WorkflowError("Unsupported Google tracker authentication mode.")
        # A worker uses an existing noninteractive setup only.
        env_refresh = any(os.environ.get(name) for name in REFRESH_ENV.values())
        if not env_refresh and not os.environ.get("JOBS_TRACKER_ACCESS_TOKEN") and not saved_refresh_config():
            raise WorkflowError("Configure a saved native OAuth session or refresh environment variables for Google Sheets.")
        self.tracker = Tracker.connect(spreadsheet_id=spreadsheet_id, gid=gid)

    def existing(self, application):
        return matching_rows(self.tracker.list_applications(), application)

    def sync(self, application, response=None):
        existing = self.existing(application)
        changes = modifications(existing, application, response)
        if not changes:
            return
        if existing:
            identity = existing["application_id"]
            self.tracker.update_application(identity, **changes)
        else:
            self.tracker.add_application(**application)
            identity = application["application_id"]
        saved = self.tracker.get_application(identity)
        for key, value in changes.items():
            if key not in {"date_applied", "follow_up_date"} and saved.get(key) != value:
                raise TrackerError("The tracker write could not be confirmed.")


def destination(home, settings):
    if settings["kind"] == "excel":
        path = Path(settings["path"]).expanduser()
        return ExcelTracker(path if path.is_absolute() else home / path, settings.get("tab", "Applications"))
    if settings["kind"] == "google":
        return GoogleTracker(settings["spreadsheet_id"], settings.get("gid", 0), settings.get("auth", "oauth"))
    raise WorkflowError("Tracker kind must be excel or google.")
