# Client outreach kit: rules for every session

Outreach that wins paid AI-automation projects for a tenant. Today the only tenant is 180DC Delft &
Rotterdam (`tenants/180dc-delft-rotterdam/`); the agreed plan is `docs/build-spec.md`, the daily
procedure `docs/runbook.md`. Tools pick the tenant from `OUTREACH_TENANT` (default 180dc-delft-rotterdam).

## Never
- Send outreach. Only `tools/send.py run` sends first emails and follow-ups, started by the scheduler or
  by Manuel. A session ends its work on an email with `python tools/send.py ready --touch ID`.
  The one exception is an approved reply (below).
- Approve. `send.py approve` is Manuel's, said by him for those touch IDs in this session.
- Use an address that is not printed on the organisation's own pages. Never guess or build one.
- Claim anything about the sender that is not in the tenant `ledger.yaml` with `usable: true`
  (tag `[claim:ID]`), or anything about a recipient without its page (`[src:URL]`).
- Name a client (any current or past client) in an email.
- Write the footer, opt-out or "where we found your address" into a body. `gmail_draft.py` adds them.
- Contact an organisation that `registry.py check` blocks, or that is on the suppression list.
- Send a reply to a human, or a calendar invite, that Manuel has not approved in chat in this session.
  The reply desk (`/replies`, `tools/replies.py`) drafts it into the Gmail thread; after Manuel names it
  ("send 1 and 2", "10:00 for Elin") run `replies.py approve --thread T --said "<his words>"`, then
  `replies.py send` / `invite`. The approval is tied to the exact draft text, expires after 12 h and sends
  once. Never approve on his behalf, never reuse an approval from an earlier session, never answer a
  decline or an opt-out. (Rule changed with Manuel's confirmation, 2026-11-25.)
  Second way, by mail (Manuel said yes in chat, 2026-11-26): the cloud desk (`cloud/apps-script`) sends a draft
  or his own times when HE answers its ping from his personal Gmail ("send", "Thu 14:00", "cancel"); only from
  PING_TO, Gmail DKIM/DMARC pass, a one-time code under 48 h old, and the prospect has not written since. A
  session never sends such a mail for him, never replies to a ping, never edits that check to let more through.
  Third way, auto-send (Manuel said yes in chat, 2026-11-27): the cloud desk itself sends three fixed-template mails,
  nothing else: the offer of held times on a clear yes, the confirmation + Meet invite when they pick an offered time
  or propose one free on both calendars, and one reminder with the booking link after 2 full working days without an
  answer to an offer. Off with Script Property AUTO_SEND = 0. Questions, maybes, German threads and unclear picks stay
  with Manuel. A session never widens what the desk sends by itself without his words in chat.
- Hand-edit `pipeline.yaml` while a tool could do it. Use `tools/pipeline.py`; if you must edit,
  take `python tools/writer_lock.py acquire --seat claude` first and release after.
- Commit anything in `tenants/*/private/`, `tenants/*/drafts/`, `tenants/*/state/` or `data/`.

## Token rules
- Research goes to the `researcher` agent (Haiku), several organisations per call. Never research in
  the main session. A card is written once to `tenants/<t>/cards/<org-id>.md` and never redone.
- The batch check goes to the `checker` agent (Haiku), once per batch of drafts.
- Don't read whole state files. Use `outreach_due.py`, `send.py status`, `stats.py`, `pipeline.py show`.
- Web search at most 3 results; prefer one narrow WebFetch.

## Writing
- Start from the template the `pipeline.py add-touch` output names, in the organisation's language
  (English, or German with Sie for DE/AT/CH; no Dutch).
- First line of a first email: `Subject: ...`. Follow-ups have no subject line.
- First email up to 125 words, follow-up up to 60, one question (the call ask), one link (booking).
- No usage numbers, no attachments, no AI-pitch words. Their workflow in their words.
- Tier 2 may guess a workflow typical of their sector, worded as a guess, never as something seen.
