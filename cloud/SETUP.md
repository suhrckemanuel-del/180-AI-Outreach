---
type: setup
date: 2026-11-26
tags: [180dc, outreach, replies, apps-script, calendar]
ai-first: true
---

# Cloud reply desk: what Manuel clicks (about 15 minutes, once)

For future Claude: the cloud desk (`cloud/apps-script/`) runs every 10 minutes inside the 180DC Google account, PC
on or off. On a clear yes it drafts an offer with the 3 earliest free slots into the Gmail thread, holds those
slots on the 180DC calendar ("Hold: <org>", 48 h), and mails Manuel's personal Gmail. When they pick a slot it
drafts the confirmation and prepares the invite. It sends only when Manuel answers its mail from his personal Gmail
("send", "Thu 14:00", "cancel"; see "Answering by mail" below), or via "send 1" / "book 1" in chat, through
`tools/replies.py` (CLAUDE.md approval rule, unchanged). Decisions behind it: Manuel 2026-11-26 (Apps Script,
calendar holds, ping to personal Gmail, last call day Wed 23 Dec).

Three parts: A (personal calendar), B (the cloud script), C (the PC login). Do them in this order.

## A. Share your personal calendar with the 180DC account (2 min)

So slots are free on BOTH calendars. One read-only share, nothing else.

1. On a computer, open calendar.google.com signed in as your **personal** Google account.
2. Left column, under "My calendars", hover your own calendar (your name) > the three dots > **Settings and sharing**.
3. Section "Share with specific people or groups" > **+ Add people and groups** > type `outreach@180dc.example` >
   permission **See all event details** > **Send**.
   (Details, not just free/busy: the code needs the title to see an all-day "no calls" day. With free/busy only it
   still works, but it cannot see "no calls" days there and says so.)
4. Same page, section "Integrate calendar": copy the **Calendar ID** (for a personal Gmail it is your Gmail address).
   You need it in B6 and C2.

Conventions the code follows on both calendars: every timed event blocks its time, tentative or marked "free";
an event you declined does not. An all-day event blocks the whole day only when its title contains "no calls";
birthdays and other all-day reminders never block.

## B. Install the cloud script on the 180DC account (10 min)

1. Open **script.google.com**. Top right must show **outreach@180dc.example** (switch account if not).
2. **New project**. Click "Untitled project" and name it `180DC reply desk`.
3. Gear icon (**Project Settings**): tick **Show "appsscript.json" manifest file in editor**; time zone
   **(GMT+01:00) Amsterdam**.
4. Back in the editor (`< >` icon): open `appsscript.json`, replace everything with the content of
   `cloud/apps-script/appsscript.json`.
5. Rename `Code.gs` to `Main` and paste `cloud/apps-script/Main.js` into it. Then **+** > Script > `Core`, paste
   `Core.js`; **+** > Script > `Config`, paste `Config.js`. Save (Ctrl+S).
6. Gear icon > **Script Properties** > **Add script property**, twice:
   - `PING_TO` = your personal Gmail address (where the pings go)
   - `BUSY_CALENDARS` = the Calendar ID from A4
7. Editor: in the function menu at the top pick **setup** > **Run**. Google asks for permission:
   **Review permissions** > pick outreach@180dc.example > if it says "Google hasn't verified this app": **Advanced** >
   **Go to 180DC reply desk** (it is your own script) > **Allow**. It asks for Gmail, Calendar, sending mail as you
   (only the pings) and running on a schedule.
8. The log at the bottom ends with `setup done`, and a mail "[180DC replies] setup done" reaches your personal Gmail.
   Read its lines: `calendar errors: none` and your Calendar ID with a number of events. If it says
   `not readable`, the share in A3 has not arrived yet (or the 180DC admin blocks outside calendars): tell Claude.
9. Optional: pick **dryRun** > Run. The log lists what it would do with the replies in the inbox now, and changes
   nothing.

Kill switch: pick **pause** > Run (or set Script Property `PAUSED` = `1`); **resume** undoes it.
`DRY_RUN` = `1` makes the 10-minute run log only.

Updating later (a rule in tenant.yaml or a reply template changed): run `python tools/cloud_config.py` on the PC,
then paste the new `Config.js` over the `Config` file in the editor. The self-test fails while Config.js is stale.
With clasp instead of pasting: `npm i -g @google/clasp`, `clasp login` (180DC account), turn on "Google Apps
Script API" at script.google.com/home/usersettings, then in `cloud/apps-script`: `clasp clone <script id>` once
and `clasp push` after each change (`.claspignore` keeps the node tests out; `.clasp.json` is gitignored).

## C. The PC login gets the calendar (1 min)

`/replies`, "send 1" and "book 1" run on the PC and need to read both calendars and the holds.

1. In this folder: `python tools/gmail_draft.py auth`. In the browser pick **outreach@180dc.example** and allow
   (Gmail and Calendar).
2. Create `tenants/180dc-delft-rotterdam/private/calendars.private.yaml` (gitignored) with one line:
   `busy_calendars: [<the Calendar ID from A4>]`
3. Check: `python tools/replies.py slots --earliest 3` prints three slots and "checked 180DC calendar: N events;
   <your calendar>: M events". `python tools/cloud_dryrun.py` shows what the cloud would do with today's inbox.

## Your phone

The pings come from outreach@180dc.example to your personal Gmail, so the Gmail app on your phone notifies as for
any mail. Subjects start with `[180DC replies]`: "<org> said yes: draft ready (...)", "<org> picked ...: book it",
"<org> replied: needs you". Each has the thread link. From the phone you can open the draft in the 180DC Gmail
and send it yourself; then the holds simply run their 48 h, and the next reply (their pick) is handled as usual.

## Answering by mail (Manuel 2026-11-26)

Each "said yes" / "picked" mail shows the exact answer that is ready and ends with a code like `#A1B2C3`. Reply to it
from your personal Gmail with one of:
- `send`: sends it as shown; for a pick it also sends the calendar invite with a Meet link and frees the other holds.
- `Thu 14:00` (or `Thu 14:00 or Fri 10:00`, `3 Dec 10am`, `tomorrow 9:30`): sends your own time(s) instead, after
  checking them free on both calendars. When they pick, you get the next mail.
- `cancel`: nothing is sent.
Within 10 minutes the desk answers in the same mail thread: SENT / INVITED, or "Nothing sent: <why>". It only acts on
your own address with Gmail's signature check passed, a code under 48 h old, once per answer, and never when the
prospect wrote again in the meantime. The call brief is still written on the PC by `/replies`.

## Test it end to end (5 minutes, you play the prospect)

1. Apps Script editor, Main.js.gs: dropdown **testStart** > Run. A mail "TEST: a possible project..." reaches your
   personal Gmail.
2. Answer it from your personal Gmail: `Yes, happy to have a call`.
3. Within 10 minutes: a mail "[180DC replies] gmail.com said yes: draft ready (...) #CODE" with 3 free times from
   both calendars, and "Hold: gmail.com" on the 180DC calendar. (Or run **run** in the editor to skip the wait.)
4. Reply to that mail `send`: the offer arrives in your Gmail. Answer it with one of the times ("Tuesday 10:00 works").
5. Next mail: "... picked ...: book it #CODE". Reply `send`: confirmation + calendar invite with Meet arrive.
6. Clean up: delete the test event from the 180DC calendar, then **testCleanup** > Run.
