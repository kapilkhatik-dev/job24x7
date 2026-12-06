"""Ingest links from official job alerts and explicitly supplied URLs."""
import email
import imaplib
import json
import os
import re
import ssl
from datetime import date, timedelta
from email import policy
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

PLATFORMS = {
    "linkedin": "LinkedIn",
    "naukri": "Naukri",
    "ashby": "Ashby",
    "wellfound": "Wellfound",
    "instahyre": "Instahyre",
    "cutshort": "Cutshort",
    "indeed": "Indeed",
    "himalayas": "Himalayas",
    "japan-dev": "Japan Dev",
    "welcome-to-the-jungle": "Welcome to the Jungle",
}
DOMAINS = {
    "linkedin": ("linkedin.com", r"(?:/comm)?/jobs/view/[^/]+"),
    "naukri": ("naukri.com", r"/job-listings?[/\-].+"),
    "ashby": ("jobs.ashbyhq.com", r"/[^/]+/[a-f0-9-]{36}(?:/application)?"),
    "wellfound": ("wellfound.com", r"/jobs/[^/]+"),
    "instahyre": ("instahyre.com", r"/(?:job-[^/]+|(?:jobs?|opportunity)/[^/]+)"),
    "cutshort": ("cutshort.io", r"/job/[^/]+(?:/[^/]+)*"),
    "indeed": ("indeed.com", r"/(?:viewjob|rc/clk)"),
    "himalayas": ("himalayas.app", r"/companies/[^/]+/jobs/[^/]+"),
    "japan-dev": ("japan-dev.com", r"/jobs/[^/]+/[^/]+"),
    "welcome-to-the-jungle": (
        "welcometothejungle.com",
        r"/(?:jobs/[^/]+|(?:[^/]+/)?companies/[^/]+/jobs/[^/]+)",
    ),
}
MAX_MESSAGE = 2_000_000
URLS = re.compile(r'https://[^\s<>"\']+')

def posting_url(raw, depth=0):
    """Recognize a job permalink without opening a tracker or redirect URL."""
    if not isinstance(raw, str) or len(raw) > 4096 or depth > 1:
        return None
    try:
        url = urlsplit(raw.strip().rstrip(").,;"))
        host = (url.hostname or "").lower()
        if url.scheme != "https" or url.username or url.password or url.port not in (None, 443):
            return None
    except ValueError:
        return None
    for key, (domain, pattern) in DOMAINS.items():
        if host != domain and not host.endswith("." + domain):
            continue
        if re.fullmatch(pattern, url.path.rstrip("/"), re.IGNORECASE):
            query = ""
            path = url.path.rstrip("/")
            if key == "linkedin" and path.lower().startswith("/comm/"):
                path = path[5:]
            if key == "indeed":
                token = parse_qs(url.query).get("jk", [""])[0]
                if not re.fullmatch(r"[a-z0-9]{8,32}", token, re.IGNORECASE):
                    return None
                query = urlencode({"jk": token})
                path = "/viewjob"
            return key, urlunsplit(("https", host, path, query, ""))
        for query_key in ("url", "target", "redirect", "redirectUrl"):
            target = parse_qs(url.query).get(query_key, [""])[0]
            if target:
                result = posting_url(target, depth + 1)
                if result:
                    return result
    return None


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results = []
        self.href = None
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.text = []

    def handle_data(self, data):
        if self.href is not None:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.results.append((self.href, " ".join(" ".join(self.text).split())[:160]))
            self.href = None


def extract_message(raw):
    msg = email.message_from_bytes(raw, policy=policy.default)
    entries = []
    for part in msg.walk():
        if part.get_content_disposition() == "attachment":
            continue
        kind = part.get_content_type()
        if kind not in {"text/html", "text/plain"}:
            continue
        body = part.get_content()
        if kind == "text/html":
            parser = Links()
            parser.feed(body)
            entries.extend(parser.results[:200])
        else:
            entries.extend((m.group(), "") for m in list(URLS.finditer(body))[:200])
    return entries


def inbox_rows(folder):
    if not folder.exists():
        return [], "not-configured", []
    rows, errors = [], []
    for suffix in (".eml", ".json"):
        for item in sorted(folder.glob(f"*{suffix}"))[-100:]:
            try:
                if not item.is_file():
                    continue
                with item.open("rb") as stream:
                    raw = stream.read(MAX_MESSAGE + 1)
                if len(raw) > MAX_MESSAGE:
                    raise ValueError("Alert file exceeds size limit")
                if suffix == ".eml":
                    rows.extend(extract_message(raw))
                    continue
                records = json.loads(raw.decode("utf-8-sig"))
                if not isinstance(records, list):
                    raise TypeError("Expected a JSON array")
                parsed = []
                for line in records[:1000]:
                    if not isinstance(line, dict) or not isinstance(line.get("url"), str):
                        raise TypeError("Expected a URL for each job")
                    parsed.append((line["url"], str(line.get("title") or "")[:160]))
                rows.extend(parsed)
            except (OSError, ValueError, LookupError, RecursionError, TypeError, email.errors.MessageError) as error:
                errors.append({"file": item.name, "error": type(error).__name__})
    return rows, "partial" if errors else "read", errors


def mailbox_rows():
    """Read one explicitly configured IMAP folder without changing mail state."""
    host = os.environ.get("JOB24X7_IMAP_HOST")
    if not host:
        return [], "not-configured"
    user = os.environ.get("JOB24X7_IMAP_USER")
    password = os.environ.get("JOB24X7_IMAP_PASSWORD")
    folder = os.environ.get("JOB24X7_IMAP_FOLDER")
    if not user or not password or not folder:
        return [], "missing-configuration"
    if any(char in folder for char in ('"', '\\', '\r', '\n')):
        return [], "invalid-folder"
    try:
        with imaplib.IMAP4_SSL(host, ssl_context=ssl.create_default_context(), timeout=20) as box:
            box.login(user, password)
            status, _ = box.select('"' + folder + '"', readonly=True)
            if status != "OK":
                return [], "folder-unavailable"
            since = (date.today() - timedelta(days=3)).strftime("%d-%b-%Y")
            status, result = box.uid("SEARCH", None, "SINCE", since)
            if status != "OK":
                return [], "search-failed"
            rows = []
            partial = False
            for uid in result[0].split()[-30:]:
                status, payload = box.uid("FETCH", uid, "(BODY.PEEK[]<0.2000001>)")
                if status != "OK":
                    partial = True
                    continue
                for part in payload:
                    if isinstance(part, tuple) and len(part[1]) <= MAX_MESSAGE:
                        try:
                            rows.extend(extract_message(part[1]))
                        except (ValueError, LookupError, TypeError):
                            partial = True
            return rows, "partial" if partial else "read"
    except (OSError, ValueError, imaplib.IMAP4.error):
        return [], "connection-failed"


def collect_alerts(inbox, include_mail=True):
    local, local_status, errors = inbox_rows(Path(inbox))
    remote, mail_status = mailbox_rows() if include_mail else ([], "disabled")
    by_platform = {key: {} for key in PLATFORMS}
    for raw, title in local + remote:
        matched = posting_url(raw)
        if matched:
            key, url = matched
            known = by_platform[key].get(url)
            if not known or (title and not known["title"]):
                by_platform[key][url] = {"url": url, "title": title}
    return {key: list(rows.values()) for key, rows in by_platform.items()}, {
        "local_alerts": local_status, "imap": mail_status, "file_errors": errors,
    }
