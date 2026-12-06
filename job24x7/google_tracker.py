"""Read and edit the Jobs tracker in Google Sheets from Python or the terminal.

For a link-shared sheet, list, show, and --dry-run work without credentials
or third-party packages. Live writes use the Google Sheets API and need an
access token with the Sheets edit scope and permission to edit this sheet.

For automatic renewal without credential JSON, set JOBS_TRACKER_OAUTH_CLIENT_ID,
JOBS_TRACKER_OAUTH_CLIENT_SECRET, and JOBS_TRACKER_REFRESH_TOKEN. Obtain the
refresh token using the same OAuth client and the Google Sheets edit scope.
On Windows, run `python jobs_tracker.py save-auth` in the PowerShell session
where those variables are already set. Later writes reuse Windows Credential
Manager. `auth-status` verifies the saved setup without editing the sheet.
Alternatively use --prompt-token or JOBS_TRACKER_ACCESS_TOKEN for a one-off
access token. These methods use only the standard library. For desktop sign-in,
install google-auth-oauthlib and run `python jobs_tracker.py --credentials
PATH_TO_JSON list` once. This caches a token in ~/.jobs-tracker.
See https://developers.google.com/workspace/sheets/api/quickstart/python.

Pass an explicit spreadsheet ID and tab gid for every tracker.
"""

import argparse
import csv
import ctypes
import json
import os
import re
import sys
import warnings
from ctypes import wintypes
from datetime import date
from getpass import GetPassWarning, getpass
from io import TextIOWrapper
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

SPREADSHEET_ID = ""
SCOPE = "https://www.googleapis.com/auth/spreadsheets"
CONFIG_DIR = Path.home() / ".jobs-tracker"
# These constants identify environment variables and the public Google token endpoint.
ACCESS_TOKEN_ENV = "JOBS_TRACKER_ACCESS_TOKEN"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
REFRESH_ENV = {
    "client_id": "JOBS_TRACKER_OAUTH_CLIENT_ID",
    "client_secret": "JOBS_TRACKER_OAUTH_CLIENT_SECRET",
    "refresh_token": "JOBS_TRACKER_REFRESH_TOKEN",
}
VAULT_TARGET = "JobsTracker.GoogleSheets.OAuthRefresh.v1"
CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168
MAX_CREDENTIAL_BYTES = 2560
DATE_FIELDS = {"date_applied", "follow_up_date"}
SHEETS_EPOCH = date(1899, 12, 30)
COLUMNS = {
    "application_id": "Application ID",
    "date_applied": "Date Applied",
    "company": "Company",
    "job_title": "Job Title",
    "job_url": "Job URL",
    "job_location": "Job Location",
    "work_mode": "Work Mode",
    "experience_required": "Experience Required",
    "salary": "Salary",
    "job_source": "Job Source",
    "match_score": "Match Score",
    "cv_version": "CV Version",
    "status": "Application Status",
    "submission_proof": "Submission Proof",
    "recruiter_details": "Recruiter Details",
    "follow_up_date": "Follow-up Date",
    "notes": "Notes",
}
DATE_FORMAT = {"type": "DATE", "pattern": "yyyy-mm-dd"}


class TrackerError(Exception):
    """An error with tracker data, credentials, or a Sheets API request."""


class WindowsCredential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(wintypes.BYTE)), ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR),
    ]


def credential_manager():
    if os.name != "nt":
        raise TrackerError("Windows Credential Manager is available on Windows only.")
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    credential_pointer = ctypes.POINTER(WindowsCredential)
    api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                             ctypes.POINTER(credential_pointer)]
    api.CredReadW.restype = wintypes.BOOL
    api.CredWriteW.argtypes = [credential_pointer, wintypes.DWORD]
    api.CredWriteW.restype = wintypes.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    return api


def native_keyring():
    """Open the native vault explicitly so a plaintext fallback cannot be selected."""
    try:
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring
        elif sys.platform.startswith("linux"):
            from keyring.backends.SecretService import Keyring
        else:
            return None
        if Keyring.priority > 0:
            return Keyring()
    except (ImportError, RuntimeError):
        pass
    return None


def decode_refresh_config(raw):
    try:
        config = json.loads(raw)
        if not isinstance(config, dict) or config.keys() != REFRESH_ENV.keys():
            raise ValueError
        if any(not isinstance(value, str) or not value.strip() for value in config.values()):
            raise ValueError
        return config
    except ValueError as error:
        raise TrackerError("The saved Jobs Tracker credential is incomplete. Run save-auth again.") from error


def saved_refresh_config():
    """Read the Jobs Tracker OAuth entry from the current user's native vault."""
    if os.name != "nt":
        vault = native_keyring()
        if vault is None:
            return None
        from keyring.errors import KeyringError

        try:
            raw = vault.get_password(VAULT_TARGET, "Jobs Tracker")
        except KeyringError as error:
            raise TrackerError("Could not read the Jobs Tracker entry from the native credential store.") from error
        return decode_refresh_config(raw) if raw else None
    api = credential_manager()
    credential = ctypes.POINTER(WindowsCredential)()
    if not api.CredReadW(VAULT_TARGET, CRED_TYPE_GENERIC, 0, ctypes.byref(credential)):
        error = ctypes.get_last_error()
        if error == ERROR_NOT_FOUND:
            return None
        raise TrackerError(f"Windows Credential Manager could not read Jobs Tracker (error {error}).")

    try:
        stored = credential.contents
        return decode_refresh_config(ctypes.string_at(stored.CredentialBlob, stored.CredentialBlobSize))
    finally:
        api.CredFree(credential)


def save_refresh_config(config):
    payload = json.dumps(config, separators=(",", ":")).encode("utf-8")
    if os.name != "nt":
        vault = native_keyring()
        if vault is None:
            raise TrackerError("Install job24x7[google] and enable macOS Keychain or Linux Secret Service.")
        from keyring.errors import KeyringError

        try:
            vault.set_password(VAULT_TARGET, "Jobs Tracker", payload.decode("utf-8"))
        except KeyringError as error:
            raise TrackerError("Could not save Jobs Tracker in the native credential store.") from error
        return
    api = credential_manager()
    if len(payload) > MAX_CREDENTIAL_BYTES:
        raise TrackerError("The OAuth setup exceeds the Windows Credential Manager size limit.")
    buffer = (wintypes.BYTE * len(payload)).from_buffer_copy(payload)
    credential = WindowsCredential(
        Type=CRED_TYPE_GENERIC, TargetName=VAULT_TARGET, Comment="Jobs Tracker Google Sheets OAuth",
        CredentialBlobSize=len(payload), CredentialBlob=buffer,
        Persist=CRED_PERSIST_LOCAL_MACHINE, UserName="Jobs Tracker",
    )
    try:
        if not api.CredWriteW(ctypes.byref(credential), 0):
            error = ctypes.get_last_error()
            raise TrackerError(f"Windows Credential Manager could not save Jobs Tracker (error {error}).")
    finally:
        ctypes.memset(ctypes.addressof(buffer), 0, len(buffer))


class ApiResponse:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self.body = body

    def json(self):
        return json.loads(self.body)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GoogleCSVRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        host = parts.hostname or ""
        if parts.scheme != "https" or parts.username is not None:
            return None
        if host != "docs.google.com" and not host.endswith(".googleusercontent.com"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def send_request(opener, request, timeout):
    try:
        with opener.open(request, timeout=timeout) as response:
            return ApiResponse(response.status, response.read())
    except HTTPError as error:
        with error:
            return ApiResponse(error.code, error.read())


class AccessTokenSession:
    """Send an existing access token to the fixed Sheets API without persisting it."""

    def __init__(self, access_token):
        self.access_token = normalize_access_token(access_token)
        self.opener = build_opener(NoRedirect())

    def request(self, method, url, timeout, *, params=None, **kwargs):
        if params:
            url += "?" + urlencode(params)
        body = kwargs.get("json")
        request = Request(
            url,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers={"Authorization": f"Bearer {self.access_token}",
                     "Accept": "application/json", "Content-Type": "application/json"},
            method=method,
        )
        return send_request(self.opener, request, timeout)


class RefreshTokenSession:
    """Renew access through Google and keep the access token in memory only."""

    def __init__(self, *, client_id, client_secret, refresh_token):
        self.form = {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        self.opener = build_opener(NoRedirect())
        self.session = None
        self.renew_at = 0

    def refresh(self, timeout):
        request = Request(
            OAUTH_TOKEN_URL,
            data=urlencode(self.form).encode("ascii"),
            headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        started_at = monotonic()
        try:
            response = send_request(self.opener, request, timeout)
        except OSError as error:
            raise TrackerError("Could not reach Google to refresh the access token.") from error

        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if not response.ok:
            reason = payload.get("error")
            if reason == "invalid_grant":
                raise TrackerError("Google rejected the refresh token. Reauthorize with the same OAuth client and set a new refresh token.")
            if reason in ("invalid_client", "unauthorized_client"):
                raise TrackerError("Google rejected the OAuth client. Check its client ID and secret.")
            raise TrackerError(f"Google OAuth refresh failed with HTTP {response.status_code}.")

        access_token = payload.get("access_token")
        expires_in = payload.get("expires_in")
        if not isinstance(access_token, str) or type(expires_in) is not int or expires_in <= 0:
            raise TrackerError("Google returned an incomplete access token response.")
        self.session = AccessTokenSession(access_token)
        self.renew_at = started_at + expires_in - min(60, expires_in // 10)

    def request(self, method, url, timeout, **kwargs):
        if self.session is None or monotonic() >= self.renew_at:
            self.refresh(timeout)
        response = self.session.request(method, url, timeout, **kwargs)
        if response.status_code == 401:
            # Google rejected authorization. Refresh and retry the request once.
            self.refresh(timeout)
            response = self.session.request(method, url, timeout, **kwargs)
        return response


def normalize_access_token(value):
    value = value.strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    if value.startswith(("1//", "4/")):
        raise TrackerError("Copy the Access token field from Step 2, rather than the refresh token or authorization code.")
    if not re.fullmatch(r"[A-Za-z0-9._~+/\-]+=*", value):
        raise TrackerError("Paste only the Access token value from Step 2, without quotes or extra text.")
    return value


def prompt_secret(label):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            value = getpass(f"{label} (input hidden): ").strip()
    except (EOFError, GetPassWarning) as error:
        raise TrackerError("Run this prompt in an interactive terminal with hidden input.") from error
    return value


def prompt_access_token():
    access_token = prompt_secret("Paste Google OAuth access token")
    if not access_token:
        raise TrackerError("An access token is required.")
    return access_token


def refresh_config_from_env():
    refresh_config = {key: os.environ.get(name, "").strip() for key, name in REFRESH_ENV.items()}
    if not any(refresh_config.values()):
        return None
    missing = [name for key, name in REFRESH_ENV.items() if not refresh_config[key]]
    if missing:
        raise TrackerError("Incomplete OAuth refresh configuration. Set " + ", ".join(missing) + ".")
    return refresh_config


def authorize(credential_file=None, token_file=None):
    """Use explicit OAuth settings, saved native credentials, or desktop fallback."""
    refresh_config = refresh_config_from_env()
    if refresh_config:
        return RefreshTokenSession(**refresh_config)

    access_token = os.environ.get(ACCESS_TOKEN_ENV, "").strip()
    if access_token:
        return AccessTokenSession(access_token)
    if credential_file is None and token_file is None:
        refresh_config = saved_refresh_config()
        if refresh_config:
            return RefreshTokenSession(**refresh_config)
    credential_file = Path(credential_file or CONFIG_DIR / "credentials.json").expanduser()
    token_file = Path(token_file or CONFIG_DIR / "token.json").expanduser()
    if not token_file.is_file() and not credential_file.is_file():
        raise TrackerError(
            "Authenticated access requires OAuth. Use save-auth with a native credential vault, set the refresh environment variables, "
            f"use --prompt-token or {ACCESS_TOKEN_ENV}, or pass a Desktop app OAuth client JSON via --credentials."
        )
    try:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as error:
        raise TrackerError("Install the dependency: python -m pip install google-auth-oauthlib") from error

    if token_file.is_file():
        try:
            credentials = Credentials.from_authorized_user_file(str(token_file), [SCOPE])
        except ValueError as error:
            raise TrackerError(f"Invalid token file: {token_file}. Use a different --token path to sign in again.") from error
    else:
        try:
            flow = InstalledAppFlow.from_client_secrets_file(
                str(credential_file), scopes=[SCOPE], autogenerate_code_verifier=True
            )
            credentials = flow.run_local_server(port=0, timeout_seconds=180)
        except Exception as error:
            raise TrackerError("Google sign-in did not finish. Check the Desktop app OAuth setup and try again.") from error

        token_file.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=token_file.parent, delete=False) as temp:
            temp.write(credentials.to_json())
        temporary_path = Path(temp.name)
        try:
            temporary_path.replace(token_file)
        finally:
            temporary_path.unlink(missing_ok=True)
    return AuthorizedSession(credentials)


def cell_data(field, value):
    """Use literal Sheets values, with native dates and percentages."""
    if isinstance(value, date) and field in DATE_FIELDS:
        value = value.isoformat()
    if value is None or value == "":
        return {}
    if field in DATE_FIELDS:
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() != value:
                raise ValueError
        except (TypeError, ValueError) as error:
            raise TrackerError(f"{COLUMNS[field]} must use YYYY-MM-DD.") from error
        return {
            "userEnteredValue": {"numberValue": (parsed - SHEETS_EPOCH).days},
            "userEnteredFormat": {"numberFormat": DATE_FORMAT},
        }
    if field == "match_score":
        try:
            percent = float(str(value).strip().removesuffix("%"))
        except ValueError:
            percent = -1
        if not 0 <= percent <= 100:
            raise TrackerError("Match Score must be between 0 and 100, e.g. 95 or 95%.")
        return {
            "userEnteredValue": {"numberValue": percent / 100},
            "userEnteredFormat": {"numberFormat": {
                "type": "PERCENT", "pattern": "0%" if percent.is_integer() else "0.00%"
            }},
        }
    return {"userEnteredValue": {"stringValue": str(value)}}


class Tracker:
    """Operate on the 17 tracker columns, resolving existing rows by Application ID."""

    def __init__(self, session, spreadsheet_id=SPREADSHEET_ID, gid=0):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", spreadsheet_id):
            raise TrackerError("Use the spreadsheet ID from the URL, between /d/ and /edit.")
        self.session = session
        self.gid = gid
        self.spreadsheet_id = spreadsheet_id
        self.url = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}"
        if session is None:
            self.tab = f"tab gid {gid}"
            return
        metadata = self.request("GET", params={"fields": "sheets(properties(sheetId,title,sheetType))"})
        for sheet in metadata.get("sheets", []):
            properties = sheet["properties"]
            if properties["sheetId"] == gid and properties.get("sheetType") == "GRID":
                self.tab = "'" + properties["title"].replace("'", "''") + "'"
                break
        else:
            raise TrackerError(f"No spreadsheet grid found for gid {gid}.")

    @classmethod
    def public(cls, spreadsheet_id=SPREADSHEET_ID, gid=0):
        """Read a link-shared sheet using its public CSV export."""
        return cls(None, spreadsheet_id, gid)

    @classmethod
    def connect(cls, credentials=None, token=None,
                spreadsheet_id=SPREADSHEET_ID, gid=0):
        return cls(authorize(credentials, token), spreadsheet_id, gid)

    def require_writer(self):
        if self.session is None:
            raise TrackerError("Live writes require authorization. Use Tracker.connect() or --dry-run.")

    def request(self, method, suffix="", **kwargs):
        try:
            response = self.session.request(method, self.url + suffix, timeout=30, **kwargs)
        except TrackerError:
            raise
        except Exception as error:
            if type(error).__name__ == "RefreshError":
                raise TrackerError("Google authorization expired. Use a new --token path to sign in again.") from error
            message = "Could not reach Google Sheets."
            if method == "POST":
                message += " Check the application ID in the sheet before retrying the write."
            raise TrackerError(message) from error
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if not response.ok:
            detail = payload.get("error", {}).get("message", "No error message returned.")
            if response.status_code == 401 and isinstance(self.session, AccessTokenSession):
                detail = "Google did not accept this access token. Get a fresh Access token from Step 2 of OAuth Playground."
            elif response.status_code == 401 and isinstance(self.session, RefreshTokenSession):
                detail = "Google Sheets rejected the renewed access token. Check the account and Sheets edit scope used during authorization."
            raise TrackerError(f"Google Sheets returned HTTP {response.status_code}: {detail}")
        return payload

    def public_rows(self):
        query = urlencode({"format": "csv", "gid": self.gid})
        url = f"https://docs.google.com/spreadsheets/d/{self.spreadsheet_id}/export?{query}"
        try:
            with build_opener(GoogleCSVRedirect).open(url, timeout=30) as response:
                if response.headers.get_content_type() == "text/html":
                    raise TrackerError("Google returned a webpage instead of CSV. Use authenticated access if export is restricted.")
                with TextIOWrapper(response, encoding="utf-8-sig", newline="") as stream:
                    return [row[:len(COLUMNS)] for row in csv.reader(stream, strict=True)]
        except HTTPError as error:
            raise TrackerError(
                f"Public CSV export returned HTTP {error.code}. Check link access or use --credentials."
            ) from error
        except (URLError, OSError, UnicodeError, csv.Error) as error:
            raise TrackerError("Could not read the Google Sheets CSV export.") from error

    def values(self, address):
        a1_range = quote(f"{self.tab}!{address}", safe="")
        return self.request("GET", f"/values/{a1_range}", params={
            "valueRenderOption": "FORMATTED_VALUE"
        }).get("values", [])

    def records(self):
        values = self.public_rows() if self.session is None else self.values("A1:Q")
        if not values or [str(cell).strip() for cell in values[0]] != list(COLUMNS.values()):
            raise TrackerError(f"Unexpected columns in {self.tab}!A1:Q1. Check that this is the Jobs tracker tab.")
        for row_number, cells in enumerate(values[1:], start=2):
            padded = cells + [""] * (len(COLUMNS) - len(cells))
            row = dict(zip(COLUMNS, padded))
            if str(row["application_id"]).strip():
                yield row_number, row

    def list_applications(self, *, status=None, company=None):
        return [row for _, row in self.records()
                if (status is None or str(row["status"]).casefold() == status.casefold())
                and (company is None or company.casefold() in str(row["company"]).casefold())]

    def find(self, application_id, *, required=True):
        application_id = "" if application_id is None else str(application_id).strip()
        if not application_id:
            raise TrackerError("Application ID is required.")
        matches = [(n, row) for n, row in self.records()
                   if str(row["application_id"]).strip().casefold() == application_id.casefold()]
        if len(matches) > 1:
            raise TrackerError(f"Duplicate Application ID {application_id!r}. Resolve the duplicate in the sheet first.")
        if matches:
            return matches[0]
        if required:
            raise TrackerError(f"Application ID {application_id!r} was not found.")
        return None

    def get_application(self, application_id):
        return self.find(application_id)[1]

    def add_application(self, application_id, *, company, job_title, status="Pending", dry_run=False, **fields):
        """Append a row. A new application defaults to Pending."""
        if not dry_run:
            self.require_writer()
        application_id = "" if application_id is None else str(application_id).strip()
        values = dict(application_id=application_id, company=company, job_title=job_title, status=status, **fields)
        for field in ("application_id", "company", "job_title", "status"):
            if values[field] is None or not str(values[field]).strip():
                raise TrackerError(f"{COLUMNS[field]} is required when adding a row.")
        self.check_fields(fields)
        cells = [cell_data(field, values.get(field)) for field in COLUMNS]
        if self.find(application_id, required=False) is not None:
            raise TrackerError(f"Application ID {application_id!r} already exists. Use update.")
        if not dry_run:
            self.request("POST", ":batchUpdate", json={"requests": [{"appendCells": {
                "sheetId": self.gid,
                "rows": [{"values": cells}],
                "fields": "userEnteredValue,userEnteredFormat.numberFormat",
            }}]})
        return values

    def update_application(self, application_id, *, dry_run=False, **changes):
        """Update only named fields. Use an empty string or None to clear a field."""
        if not dry_run:
            self.require_writer()
        self.check_fields(changes)
        if not changes:
            raise TrackerError("Provide at least one field to update.")
        row_number, row = self.find(application_id)
        requests = []
        for column, field in enumerate(COLUMNS):
            if field not in changes:
                continue
            cell = cell_data(field, changes[field])
            fields = "userEnteredValue"
            if "userEnteredFormat" in cell:
                fields += ",userEnteredFormat.numberFormat"
            requests.append({"updateCells": {
                "start": {"sheetId": self.gid, "rowIndex": row_number - 1, "columnIndex": column},
                "rows": [{"values": [cell]}],
                "fields": fields,
            }})
        if not dry_run:
            if self.values(f"A{row_number}") != [[row["application_id"]]]:
                raise TrackerError("The selected row moved. Run the update again to locate it by ID.")
            self.request("POST", ":batchUpdate", json={"requests": requests})
        return {"application_id": row["application_id"], **changes}

    @staticmethod
    def check_fields(fields):
        unknown = fields.keys() - (COLUMNS.keys() - {"application_id"})
        if unknown:
            raise TrackerError("Unknown or immutable fields: " + ", ".join(sorted(unknown)))


def make_parser():
    parser = argparse.ArgumentParser(
        description="Read and update the Google Sheets Jobs tracker.",
        epilog="For automatic OAuth refresh, set " + ", ".join(REFRESH_ENV.values()) + ", then run save-auth. "
               "Public reads and dry runs need no credentials. For a one-off write, use --prompt-token.",
    )
    parser.add_argument("--credentials", type=Path, help="Use authenticated access with this desktop OAuth client JSON")
    parser.add_argument("--token", type=Path, help="Use authenticated access with this OAuth token cache")
    parser.add_argument("--prompt-token", action="store_true", help="Enter an OAuth access token with hidden input")
    parser.add_argument("--spreadsheet-id", default=SPREADSHEET_ID, help="Use a different spreadsheet, such as a test copy")
    parser.add_argument("--gid", type=int, default=0, help="Tab ID from the URL (default: 0)")
    commands = parser.add_subparsers(dest="command", required=True)

    listing = commands.add_parser("list", help="List and optionally filter applications")
    listing.add_argument("--status", help="Exact status, e.g. Applied")
    listing.add_argument("--company", help="Company name or part of the name")
    listing.add_argument("--json", action="store_true", help="Print complete rows as JSON")
    show = commands.add_parser("show", help="Show all fields for an Application ID")
    show.add_argument("application_id")
    save_auth = commands.add_parser("save-auth", help="Verify and save OAuth in the native credential store")
    save_auth.add_argument("--prompt", action="store_true", help="Enter OAuth values once using hidden prompts")
    commands.add_parser("auth-status", help="Verify the saved OAuth entry against the sheet without editing it")

    for command, help_text in [("add", "Append an application with a unique ID"),
                               ("update", "Change specific fields for an existing ID")]:
        subparser = commands.add_parser(command, help=help_text)
        subparser.add_argument("application_id")
        subparser.add_argument("--dry-run", action="store_true", help="Check and preview without writing")
        for field, label in list(COLUMNS.items())[1:]:
            help_text = label + (" (YYYY-MM-DD)" if field in DATE_FIELDS else "")
            subparser.add_argument("--" + field.replace("_", "-"), help=help_text,
                                   required=command == "add" and field in {"company", "job_title"})
    return parser


def main(argv=None):
    args = make_parser().parse_args(argv)
    try:
        if args.command in {"save-auth", "auth-status"}:
            if args.command == "auth-status":
                config = saved_refresh_config()
                if config is None:
                    raise TrackerError("No saved OAuth setup. Run save-auth in the terminal with your refresh variables set.")
            elif args.prompt:
                config = {key: prompt_secret(f"OAuth {key.replace('_', ' ')}") for key in REFRESH_ENV}
                if not all(config.values()):
                    raise TrackerError("All three OAuth values are required.")
            else:
                config = refresh_config_from_env()
                if config is None:
                    raise TrackerError("Run save-auth in the terminal with your OAuth refresh variables set. If it was closed, use save-auth --prompt.")
            Tracker(RefreshTokenSession(**config), args.spreadsheet_id, args.gid)
            if args.command == "save-auth":
                save_refresh_config(config)
                print("Saved verified OAuth setup in the native credential store.")
            else:
                print("Saved OAuth setup verified against the Google Sheet. No sheet changes made.")
            return 0
        live_write = args.command in {"add", "update"} and not args.dry_run
        use_auth = live_write or args.credentials or args.token or os.environ.get(ACCESS_TOKEN_ENV, "").strip()
        if args.prompt_token:
            tracker = Tracker(AccessTokenSession(prompt_access_token()), args.spreadsheet_id, args.gid)
        elif use_auth:
            tracker = Tracker.connect(args.credentials, args.token, args.spreadsheet_id, args.gid)
        else:
            tracker = Tracker.public(args.spreadsheet_id, args.gid)
        if args.command == "list":
            rows = tracker.list_applications(status=args.status, company=args.company)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for row in rows:
                    print(" | ".join(str(row[k] or "—") for k in
                                     ("application_id", "date_applied", "company", "job_title", "status")))
                print(f"{len(rows)} matching application(s)")
            return 0
        if args.command == "show":
            result = tracker.get_application(args.application_id)
        else:
            fields = {k: getattr(args, k) for k in list(COLUMNS)[1:] if getattr(args, k) is not None}
            action = tracker.add_application if args.command == "add" else tracker.update_application
            result = action(args.application_id, dry_run=args.dry_run, **fields)
            print("Preview only" if args.dry_run else "Saved to Google Sheets", file=sys.stderr)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except (TrackerError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled. If a write was already sent, check the sheet before retrying.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
