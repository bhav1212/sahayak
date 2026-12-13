from __future__ import annotations

import imaplib
import os
import ssl
from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from defusedxml import ElementTree
from icalendar import Calendar, Event

from .actions import Action, DeskError


def service_url(name: str) -> str:
    raw = os.getenv(name, "").rstrip("/")
    if not raw:
        raise DeskError(f"Configure {name} in .env to use this tool.")
    url = urlsplit(raw)
    if (
        not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
        or not (
            url.scheme == "https"
            or (
                url.scheme == "http"
                and url.hostname in {"localhost", "127.0.0.1", "::1"}
            )
        )
    ):
        raise DeskError(
            f"{name} must be HTTPS (or loopback HTTP), without embedded credentials."
        )
    return raw


def destination(kind: str) -> str:
    if kind in {"book", "calendar"} and os.getenv("CALDAV_URL"):
        return service_url("CALDAV_URL")
    if kind in {"draft", "inbox"} and os.getenv("IMAP_HOST"):
        return f"IMAP: {os.environ['IMAP_HOST']} / {os.getenv('IMAP_USER', '')} / " + (
            os.getenv("IMAP_DRAFTS", "Drafts") if kind == "draft" else "INBOX"
        )
    if kind == "inbox":
        raise DeskError(
            "Configure IMAP_HOST, IMAP_USER and IMAP_PASSWORD to read an inbox."
        )
    if kind == "search":
        return service_url("SEARXNG_URL")
    return "This device"


def event_bytes(fields: dict[str, str], key: str) -> bytes:
    start = datetime.fromisoformat(fields["when"])
    event = Event()
    for prop, value in {
        "uid": f"{key}@sahayak.local",
        "dtstamp": datetime.now(UTC),
        "summary": fields["title"],
        "dtstart": start.astimezone(UTC),
        "dtend": (start + timedelta(minutes=int(fields["minutes"]))).astimezone(UTC),
    }.items():
        event.add(prop, value)
    cal = Calendar()
    cal.add("prodid", "-//Sahayak contributors//Approval desk//EN")
    cal.add("version", "2.0")
    cal.add_component(event)
    return cal.to_ical()


def summaries(data: bytes | str) -> list[str]:
    return [
        f"{e.decoded('dtstart')} | {e.get('summary', '(untitled)')}"
        for e in Calendar.from_ical(data).walk("VEVENT")
    ]


def calendar_tool(home: Path, action: Action, key: str) -> str:
    folder = home / "calendar"
    if not os.getenv("CALDAV_URL"):
        folder.mkdir(exist_ok=True)
        if action.kind == "book":
            target = folder / f"{key}.ics"
            target.write_bytes(event_bytes(action.fields, key))
            return f"Saved calendar/{target.name}"
        rows = [r for f in folder.glob("*.ics") for r in summaries(f.read_bytes())]
    else:
        url = service_url("CALDAV_URL") + "/"
        creds = (os.getenv("CALDAV_USER", ""), os.getenv("CALDAV_PASSWORD", ""))
        with httpx.Client(auth=creds, timeout=15, follow_redirects=False) as client:
            if action.kind == "book":
                response = client.put(
                    url + key + ".ics",
                    content=event_bytes(action.fields, key),
                    headers={"Content-Type": "text/calendar", "If-None-Match": "*"},
                )
                response.raise_for_status()
                return "Created one event in the approved CalDAV calendar."
            query = """<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
            <d:prop><c:calendar-data/></d:prop><c:filter><c:comp-filter name="VCALENDAR">
            <c:comp-filter name="VEVENT"/></c:comp-filter></c:filter></c:calendar-query>"""
            result = client.request(
                "REPORT",
                url,
                content=query,
                headers={"Depth": "1", "Content-Type": "application/xml"},
            )
            result.raise_for_status()
            root = ElementTree.fromstring(result.content)
            rows = [
                s
                for node in root.iter("{urn:ietf:params:xml:ns:caldav}calendar-data")
                if node.text
                for s in summaries(node.text)
            ]
    return "\n".join(sorted(rows)[:50]) or "No events."


def mail_tool(home: Path, action: Action, key: str) -> str:
    if action.kind == "draft":
        message = EmailMessage(policy=policy.SMTP)
        message["To"], message["Subject"] = (
            action.fields["to"],
            action.fields["subject"],
        )
        message.set_content(action.fields["body"])
        if not os.getenv("IMAP_HOST"):
            folder = home / "drafts"
            folder.mkdir(exist_ok=True)
            path = folder / f"{key}.eml"
            path.write_bytes(message.as_bytes())
            return f"Saved drafts/{path.name}. Nothing was sent."
    if not all(os.getenv(k) for k in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD")):
        raise DeskError("Complete the IMAP settings in .env.")
    with imaplib.IMAP4_SSL(
        os.environ["IMAP_HOST"], ssl_context=ssl.create_default_context(), timeout=15
    ) as conn:
        conn.login(os.environ["IMAP_USER"], os.environ["IMAP_PASSWORD"])
        if action.kind == "draft":
            mailbox = os.getenv("IMAP_DRAFTS", "Drafts")
            if any(c in mailbox for c in '\r\n"\\'):
                raise DeskError("Invalid IMAP_DRAFTS mailbox name.")
            status, _ = conn.append(
                f'"{mailbox}"', r"(\Draft)", None, message.as_bytes()
            )
            if status != "OK":
                raise DeskError("The mail server did not confirm the draft.")
            return "Saved to the approved IMAP drafts folder. Nothing was sent."
        status, _ = conn.select("INBOX", readonly=True)
        if status != "OK":
            raise DeskError("Cannot open the inbox read-only.")
        status, ids = conn.uid("search", None, "ALL")
        if status != "OK":
            raise DeskError("The inbox search failed.")
        rows = []
        for uid in reversed(ids[0].split()[-10:]):
            status, data = conn.uid(
                "fetch", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])"
            )
            if status != "OK" or not data or not isinstance(data[0], tuple):
                raise DeskError("The mail server did not return the requested headers.")
            headers = BytesParser(policy=policy.default).parsebytes(data[0][1])
            rows.append(
                f"{headers.get('Date', '')} | {headers.get('From', '')} | {headers.get('Subject', '')}"
            )
        return "\n".join(rows) or "No messages."


def reminder_order(text: str) -> tuple[bool, datetime]:
    header = text.partition("\n")[0]
    if header.startswith("Due:"):
        try:
            due = datetime.fromisoformat(header[4:].strip())
            if due.tzinfo is not None:
                return False, due.astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    # Keep hand-edited reminders with missing or invalid dates visible at the end.
    return True, datetime.max.replace(tzinfo=UTC)


def execute(home: Path, action: Action, key: str) -> str:
    if action.kind in {"calendar", "book"}:
        return calendar_tool(home, action, key)
    if action.kind in {"inbox", "draft"}:
        return mail_tool(home, action, key)
    if action.kind == "search":
        response = httpx.get(
            service_url("SEARXNG_URL") + "/search",
            params={"q": action.fields["text"], "format": "json"},
            timeout=15,
        )
        response.raise_for_status()
        rows = response.json()["results"]
        return (
            "\n\n".join(f"{r['title']}\n{r['url']}" for r in rows[:8])
            or "No search results."
        )
    if action.kind not in {"note", "notes", "remind", "reminders"}:
        raise DeskError("Unsupported action.")
    folder = home / ("notes" if action.kind in {"note", "notes"} else "reminders")
    folder.mkdir(exist_ok=True)
    if action.kind in {"note", "remind"}:
        target = folder / f"{key}.md"
        text = action.fields["text"]
        if action.kind == "remind":
            text = f"Due: {action.fields['when']}\n\n{text}"
        target.write_text(text + "\n", encoding="utf-8")
        return f"Saved {folder.name}/{target.name}"
    entries = [
        p.read_text(encoding="utf-8").strip()
        for p in sorted(folder.glob("*.md"))
        if not p.is_symlink()
    ]
    if action.kind == "reminders":
        entries.sort(key=reminder_order)
    return "\n\n".join(entries) or f"No {folder.name} yet."
