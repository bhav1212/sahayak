import email
import json
from concurrent.futures import ThreadPoolExecutor
from email import policy

import httpx
import pytest
from icalendar import Calendar

from sahayak import services
from sahayak.actions import DeskError, parse
from sahayak.desk import Desk
from sahayak.planner import plan


@pytest.fixture
def desk(tmp_path, monkeypatch):
    for k in (
        "CALDAV_URL",
        "CALDAV_USER",
        "CALDAV_PASSWORD",
        "IMAP_HOST",
        "IMAP_USER",
        "IMAP_PASSWORD",
        "SEARXNG_URL",
    ):
        monkeypatch.delenv(k, raising=False)
    return Desk(tmp_path)


def test_approval_is_durable_and_claimed_only_once(desk):
    key = desk.propose(parse("note Review the synthetic release checklist"))
    assert not (desk.home / "notes").exists()

    def decide(_):
        try:
            return Desk(desk.home).decide(key, True)
        except DeskError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(decide, range(2)))
    assert sum(r.startswith("Saved ") for r in results) == 1
    files = list((desk.home / "notes").glob("*.md"))
    assert len(files) == 1
    files[0].write_text("Edited outside the assistant\n")
    assert (
        desk.decide(desk.propose(parse("notes")), True)
        == "Edited outside the assistant"
    )
    assert Desk(desk.home).rows()[1]["state"] == "done"


def test_decline_and_reopen_do_not_write(desk):
    key = desk.propose(parse("draft reader@example.org | Hello | Review this."))
    desk.decide(key, False)
    with pytest.raises(DeskError, match="Already decided"):
        Desk(desk.home).decide(key, True)
    assert not (desk.home / "drafts").exists()


def test_offline_calendar_mail_and_reminders(desk):
    for command in [
        "book 2030-04-02T10:00+02:00 | 30 | Review, then decide",
        "draft reader@example.org | Hello | Review this.",
        "remind 2030-04-02T09:00+02:00 | Read the agenda",
    ]:
        desk.decide(desk.propose(parse(command)), True)
    cal = Calendar.from_ical(next((desk.home / "calendar").glob("*.ics")).read_bytes())
    event = cal.walk("VEVENT")[0]
    assert (event.decoded("dtend") - event.decoded("dtstart")).total_seconds() == 1800
    assert "Review, then decide" in desk.decide(desk.propose(parse("calendar")), True)
    draft = email.message_from_bytes(
        next((desk.home / "drafts").glob("*.eml")).read_bytes(), policy=policy.default
    )
    assert draft["To"] == "reader@example.org"
    assert draft.get_content().strip() == "Review this."
    assert "Read the agenda" in desk.decide(desk.propose(parse("reminders")), True)


@pytest.mark.parametrize(
    "command",
    [
        "book 2030-04-02 | 10 | Ambiguous local time",
        "book 2030-04-02T10:00Z | 0 | Empty slot",
        "draft reader@example.org | Hello\nBcc: other | Body",
        "send reader@example.org",
        "delete notes",
        "pay 10",
    ],
)
def test_unsupported_or_ambiguous_requests_never_enter_queue(desk, command):
    with pytest.raises(DeskError):
        desk.propose(parse(command))
    assert desk.rows() == []


def test_changed_destination_requires_new_approval(desk, monkeypatch):
    key = desk.propose(parse("book 2030-04-02T10:00Z | 30 | Private slot"))
    monkeypatch.setenv("CALDAV_URL", "https://calendar.example.test/alice/")
    with pytest.raises(DeskError, match="Destination changed"):
        desk.decide(key, True)
    assert desk.rows()[0]["state"] == "failed"


def test_caldav_put_and_report(desk, monkeypatch):
    monkeypatch.setenv("CALDAV_URL", "https://calendar.example.test/events/")
    stored = []

    def handle(request):
        if request.method == "PUT":
            assert request.headers["If-None-Match"] == "*"
            stored.append(request.content)
            return httpx.Response(201)
        assert request.method == "REPORT"
        return httpx.Response(
            207,
            content=b"""<d:multistatus xmlns:d="DAV:"
            xmlns:c="urn:ietf:params:xml:ns:caldav"><c:calendar-data>"""
            + stored[0]
            + b"</c:calendar-data></d:multistatus>",
        )

    client = httpx.Client
    monkeypatch.setattr(
        services.httpx,
        "Client",
        lambda **opts: client(transport=httpx.MockTransport(handle), **opts),
    )
    key = desk.propose(parse("book 2030-04-02T10:00Z | 20 | Planning"))
    assert not stored
    desk.decide(key, True)
    assert "Planning" in desk.decide(desk.propose(parse("calendar")), True)


def test_search_only_after_approval(desk, monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "http://127.0.0.1:8080")
    calls = []

    def get(url, *, params, timeout):
        calls.append((url, params))
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"results": [{"title": "Packaging", "url": "https://example.org"}]},
        )

    monkeypatch.setattr(services.httpx, "get", get)
    key = desk.propose(parse("search package guide"))
    assert not calls
    assert "Packaging" in desk.decide(key, True)
    assert calls == [
        ("http://127.0.0.1:8080/search", {"q": "package guide", "format": "json"})
    ]


def test_imap_drafts_and_header_only_read(desk, monkeypatch):
    for k, v in {
        "IMAP_HOST": "imap.example.test",
        "IMAP_USER": "demo",
        "IMAP_PASSWORD": "fixture",
        "IMAP_DRAFTS": "[Gmail]/Drafts",
    }.items():
        monkeypatch.setenv(k, v)
    saved = []

    class Mailbox:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, password):
            assert user == "demo"

        def append(self, box, flags, date, data):
            assert box == '"[Gmail]/Drafts"' and flags == r"(\Draft)"
            saved.append(data)
            return "OK", []

        def select(self, box, readonly):
            assert box == "INBOX" and readonly
            return "OK", []

        def uid(self, method, *args):
            if method == "search":
                return "OK", [b"42"]
            assert "BODY.PEEK" in args[1]
            return "OK", [
                (b"42", b"From: reader@example.org\r\nSubject: Agenda\r\n\r\n")
            ]

    monkeypatch.setattr(
        services.imaplib, "IMAP4_SSL", lambda *args, **kwargs: Mailbox()
    )
    key = desk.propose(parse("draft reader@example.org | Agenda | Demo"))
    assert not saved
    desk.decide(key, True)
    assert b"Subject: Agenda" in saved[0]
    assert "Agenda" in desk.decide(desk.propose(parse("inbox")), True)


def test_hosted_model_requires_explicit_opt_in(monkeypatch):
    monkeypatch.setenv("SAHAYAK_MODEL", "anthropic/example")
    monkeypatch.delenv("SAHAYAK_ALLOW_HOSTED_MODEL", raising=False)
    with pytest.raises(DeskError, match="ALLOW_HOSTED"):
        plan("Remember this")


def test_broken_search_is_logged_without_leaking_query(desk, monkeypatch):
    monkeypatch.setenv("SEARXNG_URL", "http://localhost:8080")

    def fail(*args, **kwargs):
        raise httpx.ReadTimeout("fake-private-query")

    monkeypatch.setattr(services.httpx, "get", fail)
    key = desk.propose(parse("search private query"))
    with pytest.raises(DeskError, match="ReadTimeout"):
        desk.decide(key, True)
    row = desk.rows()[0]
    assert row["state"] == "failed" and "fake-private-query" not in row["result"]
    assert json.loads(row["fields"])["text"] == "private query"


def test_action_summary_omits_private_fields_and_pending_actions():
    import csv
    import io

    from sahayak.desk import action_summary

    row = dict(
        created="2030-04-02 09:00:00",
        kind="draft",
        state="rejected",
        target="person@example.org",
        fields="private body",
        result="tool output",
        reason="private reason",
        id="private id",
    )
    records = [row, dict(row, state="pending"), dict(row, state="done", kind="note")]
    header = ["Created (UTC)", "Action", "Decision"]
    assert list(csv.reader(io.StringIO(action_summary(records)))) == [
        header,
        [row["created"], "draft", "rejected"],
        [row["created"], "note", "done"],
    ]
    assert list(csv.reader(io.StringIO(action_summary([])))) == [header]
