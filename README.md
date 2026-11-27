# 180 AI Outreach

Cold outreach where the AI can't send anything, and can't claim anything it can't prove.

I built this for 180 Degrees Consulting Delft & Rotterdam, a student consultancy. It finds
nonprofits and small organisations that could use a paid AI-automation project, researches each one
from its own website, writes a short tailored email, checks it twice, and sends it under hard limits.
Claude does the research and drafting. Plain Python does everything else.

`Python 3` · `Gmail API` · `Google Apps Script` · `Claude (research and drafting only)` · `324 offline self-tests`

## The day in five lines

```
research   researcher agent reads the organisation's own pages, writes a card with a FIT/REJECT verdict
draft      Claude fills a template; every sentence about us carries [claim:ID], every fact about them [src:URL]
lint       lint_email.py checks each claim against the evidence ledger, plus banned phrases and numbers
check      a second agent (checker) reads the draft against the card and the ledger: PASS or FAIL
send       send.py, plain Python, sends inside a window with caps and gaps; replies sync back
```

## One email, end to end

```mermaid
flowchart TD
    A["Public registers<br/>CBF, ANBI, Aedes, Social Enterprise NL"] --> B["enrich.py<br/>score from the org's own site"]
    B -->|score clears the gate| C["researcher agent<br/>card: workflow, funding, verdict"]
    C -->|FIT| D["Claude drafts from a template"]
    D --> E{"lint_email.py<br/>claims vs ledger"}
    E -->|ERROR| D
    E -->|ok| F{"checker agent<br/>second reader"}
    F -->|FAIL| D
    F -->|PASS| G["gmail_draft.py<br/>footer and opt-out added in code"]
    G --> H["send.py ready"]
    H --> I{"send.py run<br/>every rule re-checked"}
    I -->|held| H
    I -->|sent| J["Gmail"]
    J --> K["sync: replies, bounces, opt-outs"]
    K -->|opt-out or bounce| L["suppression list"]
    K -->|no reply after 5 days| M["followups.py<br/>same thread, same checks"]
    M --> I
    K -->|reply| N["reply desk<br/>drafts, Manuel approves"]

    classDef llm fill:#fde68a,stroke:#b45309,color:#111
    classDef code fill:#e5e7eb,stroke:#374151,color:#111
    class C,D,F llm
    class B,E,G,H,I,K,L,M code
```

Yellow steps use a model. Grey steps are deterministic Python and spend no tokens. A model session
stops at `send.py ready`. Only `send.py run`, started by the scheduler or by a person, can send.

## Three things worth a look

**1. Most of the system spends no LLM tokens.** None of the 39 scripts in `tools/` calls a model.
Scraping published contacts (`firm_contacts.py`), scoring an organisation from its site (`enrich.py`),
linting, sending, reply classification, follow-ups, pacing and reporting are all plain code. The model
does the two jobs that need judgement: reading an organisation's site, and writing the email.

**2. Claims are checked against an evidence ledger, not against the model's confidence.**
`tenants/<t>/ledger.yaml` lists the only things an email may say about the sender, each with a source.
A draft tags every such sentence `[claim:ID]` and every fact about the recipient `[src:URL]`. The linter
rejects unknown or unusable IDs, time-saving numbers, and sales filler. Here it is on a draft in
[`examples/`](examples/draft-bad.txt):

```
$ python tools/lint_email.py examples/draft-bad.txt
ERROR  banned phrase: 'hope this finds you well'
ERROR  usage or time-saving number: never in outreach
ERROR  claim ID not in ledger: SAVES-40
$ echo $?
1
```

The draft said "Our automations cut admin time by 40% for every client. [claim:SAVES-40]". There is
no such entry in the ledger, so it can't go out. `send.py` runs the same lint again just before
each send, so a draft edited after review is caught too.

**3. Sending is guarded in code, and it pauses itself.** `send.py run` re-checks every rule after
the random gap, inside a sender lock, so the state is current at the moment of sending:

```mermaid
flowchart TD
    T["touch is ready"] --> S{"STOP file?"}
    S -->|no| W{"send day, inside<br/>08:30-16:30?"}
    W -->|yes| C{"under today's cap?<br/>ramp by date"}
    C -->|yes| O{"org not emailed today,<br/>not suppressed, not claimed?"}
    O -->|yes| L{"lint still clean,<br/>approved if needed?"}
    L -->|yes| M["mark sending, send, log"]
    M --> P{"bounces over 3%<br/>of the last 100?"}
    P -->|yes| Q["write STOP: auto-pause"]
    S -->|yes| X["hold until the next pass"]
    W -->|no| X
    C -->|no| X
    O -->|no| X
    L -->|no| X
```

Other rules, each covered by a self-test: one run at a time; an address must be printed on the
organisation's own domain and have a mail server (MX check); a personal Gmail login is refused as
the sender; one follow-up per address; four days between two people at the same organisation; a cap
step-up is held while bounces are at 2% or more.

## Try it in two minutes

No Gmail account, no API key, no real data. The self-test copies the tenant config to a temp folder,
stubs Gmail and runs the tools in-process.

```
pip install -r requirements.txt
python tools/selftest.py                          # 324 passed, 0 failed
python tools/lint_email.py examples/draft-bad.txt # exit 1, three errors
python tools/lint_email.py examples/draft-good.txt
```

The Apps Script reply desk has its own tests: `node cloud/apps-script/test/core.test.js`.

## Pipeline

| Stage | Tool | Model? |
|---|---|---|
| Build a candidate list from public registers | `tools/sources/*.py`, `import_lists.py` | no |
| Score an organisation from its own site | `enrich.py` | no |
| Research and verdict, a few orgs per call | `.claude/agents/researcher.md` | Haiku |
| Record orgs, contacts and touches; assign A/B arm | `pipeline.py` | no |
| Draft from a template and the card | Claude session | yes |
| Lint claims, sources, phrases, links | `lint_email.py` | no |
| Second reader on each draft | `.claude/agents/checker.md` | Haiku |
| Gmail draft with footer and opt-out | `gmail_draft.py` | no |
| Send with caps, window, gaps, auto-pause | `send.py`, `tick.py`, `pacing.py` | no |
| Sync and classify replies, bounces, opt-outs | `gmail_draft.py sync`, `replies.py` | no |
| Follow-ups in the same thread | `followups.py` | no |
| Reply desk in the cloud (offers times, books calls) | `cloud/apps-script/` | no |
| Replies and positives by arm and tier | `stats.py`, `report.py` | no |

## Design decisions

| Decision | Why | Trade-off |
|---|---|---|
| A YAML ledger of true claims, checked by code | A model asked "is this true?" will usually say yes. A lookup can't be talked round. | New wording needs a ledger entry first, so drafts are less varied. |
| The model never sends | A prompt can be wrong; a missing permission can't. The session ends at `ready`. | Someone has to run or schedule `send.py run`. |
| Addresses only from the organisation's own pages | No guessed `firstname@` patterns, fewer bounces, and a clear lawful basis ([`docs/lawful-basis.md`](docs/lawful-basis.md)). | Fewer contacts per organisation, often only `info@`. |
| Every rule re-checked at send time | Drafts wait hours. Caps, suppression and STOP can change meanwhile. | A little slower per send. |
| Footer and opt-out added in code | A model can forget or reword them. | The template can't place them. |
| Cheap model for research and checking, behind a test bench | Research is the token cost. `verdict_harness.py` scores any model's FIT/REJECT against hand-checked cards before it is trusted. | Needs labelled cards to compare against. |

## Data and responsible use

- This public copy holds no lead data. The real targets, cards, pipeline, drafts and send logs live in
  gitignored folders (`tenants/*/private`, `drafts`, `state`, `calls`) and never leave the machine.
- Every email names the page where the address was found and carries a one-line opt-out. An opt-out
  suppresses the whole domain; a bounce suppresses the address.
- `tools/prepush_check.py` flags private folders, real addresses and contact names before a push
  (as a `pre-push` hook it blocks the push).

## What isn't measured yet

- Reply rates. `stats.py` splits replies by A/B arm and tier, but the sample is still too small to
  report a number, so there isn't one here.
- The checker agent has no labelled set of bad drafts yet, so its catch rate is unknown.
- A failed run is found by reading logs. Next step: emit one trace per email (research, draft, lint,
  check, send as spans) so a bad draft can be followed back to the card that caused it.

## Repo map

| Path | What it is |
|---|---|
| `tools/` | All scripts. Each file's docstring says what it does and how to run it. |
| `tools/selftest.py` | 324 offline checks of every rule against a throwaway tenant. |
| `.claude/agents/` | The researcher and checker agents (Claude Code subagents). |
| `CLAUDE.md` | Rules every Claude session follows in this repo: never send, never approve, claims only from the ledger. |
| `tenants/180dc-delft-rotterdam/` | Tenant config: sender, limits, ledger, templates. Targets and pipeline ship empty. |
| `cloud/apps-script/` | Reply desk that runs in the sending Google account: reads replies, offers times, books calls. |
| `examples/` | A fictional draft that fails the lint, and its fixed version. |
| `docs/` | The build spec with its decisions, setup, runbook, enrichment notes, lawful basis. |

Built by Manuel Suhrcke, Erasmus University Rotterdam.
