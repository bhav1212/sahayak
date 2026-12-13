# Sahayak

![Status: alpha](https://img.shields.io/badge/status-alpha-205782)

A local-first personal assistant that prepares actions and waits for your approval.

![Sahayak running locally, with a calendar proposal awaiting approval and a previous decision in the action log](docs/approval-desk.png)

## The problem

A chat transcript is not a good place to discover that an assistant already booked a meeting. Sahayak separates proposing from doing: inspect the time, recipient, text and destination, then approve or decline. The model never gets an execution tool.

## Features

- Chat-style command input works offline, without an account or model. Optional natural-language planning translates one request into one reviewable command.
- Save and reread plain Markdown notes and dated reminders; edit the files in your own editor. Reminders are a list, not push notifications.
- Create and list local calendar events (`.ics`) or connect a CalDAV collection. Create local email drafts (`.eml`) or append to an IMAP drafts mailbox. Inbox triage shows the latest ten message headers without marking them read.
- Search through a configured SearXNG instance. The exact query and destination are shown before approval.
- Persistent approval queue and local action log. No sending email, deleting, purchasing, unattended retries or background bookings.

## Quickstart

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git, then:

```sh
git clone https://github.com/bhav1212/sahayak.git
cd sahayak
uv run --locked streamlit run app.py
```

Open <http://127.0.0.1:8501>. Type `note Review the release checklist`. Before approval no note exists. Click **Approve**, then enter `notes` and approve the read to see it. Inspect `.sahayak/notes/` in your editor. Try `book 2030-04-02T10:00+02:00 | 30 | Checklist review` and decline it: the decision survives a restart and no event is created.

## Offline Markdown note walkthrough

Use Command mode in the local desk from the quickstart. This example uses only
an invented note and needs no model, connector or account.

1. Enter `note Project A: review the sample checklist`. Inspect the proposed
   note and its **This device** destination. Before approval, no Markdown file
   is written.
2. Click **Approve**. The result names the saved file as `notes/<id>.md`.
   Open that file under `.sahayak/notes/` in your editor. If you set
   `SAHAYAK_HOME`, use its `notes/` directory instead.
3. Replace its contents with `Project A: sample checklist reviewed.` and save
   the file as UTF-8 Markdown. Keep the filename and `.md` extension.
4. Return to the desk, enter `notes`, inspect the read proposal, and click
   **Approve** again. The result includes `Project A: sample checklist reviewed.`
   because the desk reads the saved file, including edits made outside the app.

Declining the initial note proposal writes no note. After an external edit,
submit a fresh `notes` request; an earlier action-log result is a record of that
read, not a live preview. Use synthetic content when sharing a walkthrough and
keep your data directory private.

## Configuration and privacy

**Local by default.** The server binds to loopback; the command-mode quickstart sends no documents, notes or requests to an external model. Keep the app on your own machine: it is not an authenticated multi-user server. Run from the repository directory to pick up its Streamlit settings. Data in `.sahayak/` is not encrypted; use an encrypted disk and restrict access to the OS account. The queue database retains reviewed payloads and tool results, including any mail headers you chose to read.

For optional connectors, copy `.env.example` to `.env`, edit it locally, and restart. Do not share either the data directory or `.env`.

| Tool | Setup | What leaves the device |
|---|---|---|
| Markdown / reminders | Optional `SAHAYAK_HOME` for storage | Nothing |
| Calendar | `CALDAV_URL` (the calendar **collection**), `CALDAV_USER`, `CALDAV_PASSWORD` | Approved CalDAV read or event; local `.ics` otherwise |
| Mail | `IMAP_HOST`, `IMAP_USER`, `IMAP_PASSWORD`, `IMAP_DRAFTS` (e.g. `[Gmail]/Drafts`) | Approved header read or draft over TLS. Use an app password if supported; OAuth-only accounts are not supported. |
| Web search | `SEARXNG_URL` for an instance you operate or may use; enable its JSON format | Approved query to the configured instance and its search providers |
| Natural language | Run `uv run --extra model streamlit run app.py`; start Ollama and pull `llama3.2` first | In Natural language mode, only the new request goes to loopback Ollama by default; no inbox or log context |

Set `SAHAYAK_MODEL` to a [LiteLLM model identifier](https://docs.litellm.ai/docs/providers). Hosted use, e.g. `openai/gpt-4o-mini`, also requires the provider's API key and `SAHAYAK_ALLOW_HOSTED_MODEL=true`. Hosted calls may incur costs. Review the model's translation just as you would a typed command.

## Architecture

```mermaid
flowchart LR
  Chat --> Parser
  Chat -->|optional| Planner[LiteLLM planner]
  Planner --> Parser
  Parser --> Queue[(SQLite queue)]
  Queue --> Decision{Human approval}
  Decision -->|yes| Tools[Files / CalDAV / IMAP / search]
  Decision -->|no| Log[Action log]
  Tools --> Log
```

An approval claims the row before I/O. If the process stops mid-operation it stays `executing`: inspect the destination before submitting a fresh request. A network timeout is not proof that the remote service did nothing.

## Roadmap

Gmail OAuth, desktop reminder notifications, and an exportable action log. Voice and messaging bridges are not implemented.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Use synthetic notes, calendars and mail; never attach a real inbox, credential or personal document.

## License

[MIT](LICENSE).
