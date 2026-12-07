"""Google Calendar and Gmail through Google's official APIs (free).

One-time setup (see README): put the OAuth client file from Google Cloud at google_credentials.json and run
google_setup.bat; it opens your browser to sign in and saves google_token.json. Maggie refreshes it herself.
"""
import base64
import threading
from datetime import datetime, timedelta
from email.message import EmailMessage

from . import config

CREDENTIALS = config.ROOT / "google_credentials.json"
TOKEN = config.ROOT / "google_token.json"
SCOPES = ["https://www.googleapis.com/auth/calendar.events",
          "https://www.googleapis.com/auth/gmail.readonly",
          "https://www.googleapis.com/auth/gmail.compose"]
_lock = threading.Lock()
_services = {}


class NotConnected(Exception):
    pass


def connected() -> bool:
    return TOKEN.exists()


def _creds():
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not TOKEN.exists():
        raise NotConnected("Google isn't connected yet. Run google_setup.bat once.")
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError:
            raise NotConnected("The Google sign-in has expired. Run google_setup.bat again to sign in.")
        TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return creds


def service(name: str):
    from googleapiclient.discovery import build

    with _lock:
        creds = _creds()
        key = (name, creds.token)
        if key not in _services:
            _services.clear()
            _services[key] = build(name, "v1" if name == "gmail" else "v3", credentials=creds, cache_discovery=False)
        return _services[key]


def sign_in():
    """Interactive first sign-in (google_setup.bat)."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not CREDENTIALS.exists():
        raise FileNotFoundError(f"Put the OAuth client file from Google Cloud at {CREDENTIALS}")
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return creds


# ---------------------------------------------------------------- calendar

def _local_tz() -> str:
    return datetime.now().astimezone().isoformat()[-6:]  # e.g. +05:30


def _rfc3339(dt: str) -> str:
    d = datetime.fromisoformat(dt)
    if d.tzinfo is None:
        d = d.astimezone()
    return d.isoformat()


def calendar_list(start: str, end: str, limit: int = 20):
    cal = service("calendar")
    items = cal.events().list(calendarId="primary", timeMin=_rfc3339(start), timeMax=_rfc3339(end),
                              singleEvents=True, orderBy="startTime", maxResults=limit).execute().get("items", [])
    out = []
    for e in items:
        s = e.get("start", {})
        out.append({"title": e.get("summary", "(no title)"), "start": s.get("dateTime") or s.get("date"),
                    "location": e.get("location", ""), "all_day": "date" in s})
    return out


def calendar_add(title: str, start: str, minutes: int = 60, notes: str = "", location: str = ""):
    cal = service("calendar")
    s = datetime.fromisoformat(start)
    if s.tzinfo is None:
        s = s.astimezone()
    body = {"summary": title, "description": notes, "location": location,
            "start": {"dateTime": s.isoformat()}, "end": {"dateTime": (s + timedelta(minutes=minutes)).isoformat()}}
    e = cal.events().insert(calendarId="primary", body=body).execute()
    return e.get("htmlLink", "")


# ---------------------------------------------------------------- gmail

def _header(msg, name):
    for h in msg.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def _body(payload) -> str:
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="replace")
    for part in payload.get("parts", []) or []:
        text = _body(part)
        if text:
            return text
    return ""


def gmail_search(query: str = "in:inbox", limit: int = 5):
    g = service("gmail")
    ids = g.users().messages().list(userId="me", q=query, maxResults=limit).execute().get("messages", [])
    out = []
    for m in ids:
        msg = g.users().messages().get(userId="me", id=m["id"], format="metadata",
                                       metadataHeaders=["From", "Subject", "Date"]).execute()
        out.append({"id": m["id"], "from": _header(msg, "From"), "subject": _header(msg, "Subject"),
                    "date": _header(msg, "Date"), "preview": msg.get("snippet", ""),
                    "unread": "UNREAD" in msg.get("labelIds", [])})
    return out


def gmail_read(message_id: str) -> dict:
    g = service("gmail")
    msg = g.users().messages().get(userId="me", id=message_id, format="full").execute()
    return {"from": _header(msg, "From"), "to": _header(msg, "To"), "subject": _header(msg, "Subject"),
            "date": _header(msg, "Date"), "body": _body(msg.get("payload", {}))[:4000]}


def _raw(to, subject, body):
    m = EmailMessage()
    m["To"], m["Subject"] = to, subject
    m.set_content(body)
    return {"raw": base64.urlsafe_b64encode(m.as_bytes()).decode()}


def gmail_draft(to, subject, body):
    service("gmail").users().drafts().create(userId="me", body={"message": _raw(to, subject, body)}).execute()


def gmail_send(to, subject, body):
    service("gmail").users().messages().send(userId="me", body=_raw(to, subject, body)).execute()
