# Scoutline

**An agent researches each lead and drafts the email. You approve in one click. Nothing sends without you.**

Give Scoutline an ideal-customer profile and your offer. It finds leads, deduplicates them against your database, reads each
company's own website and recent news, writes a short personalised email whose every claim links to a source, runs a checker
for unverifiable claims and spammy phrasing, and puts the draft in an approval queue. You approve, edit or reject. Only
approved emails are sent, through a rate-limited, opt-out-enforcing sender, and every step is logged as a CRM activity record.

**Live sandbox:** https://scoutline.hamzacodes.dev. It runs on **fictional sample companies with a rule-based stand-in for
the language model and a dry-run mailer**: nothing is fetched from the internet and no email is ever delivered. It shows the
full workflow and the safety rules; it does not show real writing quality (see [What is measured](#what-is-measured-and-what-is-not)).

## How it works

```mermaid
flowchart LR
  ICP[ICP + offer] --> Q[Celery job]
  Q --> S[Lead source<br/>Apollo or sample]
  S --> D{Compliance + dedupe<br/>business email, suppression,<br/>duplicates, company cooldown}
  D --> R[Research agent<br/>tool loop: fetch_page, search_news,<br/>record_fact]
  R -- "facts verified:<br/>quote must be in a fetched page" --> B[(Brief + source links)]
  B --> W[Draft agent<br/>claims mapped to fact ids]
  W --> C[Checker<br/>unsourced claims, numbers,<br/>spam, placeholders]
  C --> A[[Approval queue<br/>approve / edit / reject]]
  A -- approved only --> M[Sender<br/>caps, interval, suppression,<br/>opt-out link, postal address]
  M --> G[SendGrid or dry-run]
  A & M & R --> L[(Postgres: leads, briefs, drafts,<br/>events = CRM log)]
```

1. **ICP and sourcing.** A form takes industry, company size, job titles and your offer; a Celery job asks the lead source
   (Apollo, or the sample source) for candidates and drops anything non-compliant or duplicate before it is stored.
2. **Research agent.** A tool-using loop with three tools: `fetch_page` (the lead's own site, plus news URLs the search
   returned), `search_news`, and `record_fact`. **Source traceability is enforced by code, not by asking the model nicely:**
   `record_fact` accepts a fact only if its quote occurs verbatim in a page that was actually fetched this session and every
   number in the statement appears in that quote. A fabricated fact is rejected back to the model and never reaches the brief.
   A page that redirects to another site is not used as evidence.
3. **Draft agent.** Writes the email from the brief and your offer and lists each claim with the fact ids behind it.
4. **Verifier.** A separate model call judges whether each fact really follows from its quote, and each claim in the email from the
   quotes it cites. Unsupported facts are dropped; an unsupported claim blocks approval. No clear verdict counts as "not supported".
5. **Checker.** Deterministic rules: any sentence that makes a claim about the prospect must map to a recorded fact; numbers
   must be traceable; no placeholders, false familiarity ("as we discussed"), deceptive subjects, spam phrases or links.
   Blocking flags stop approval unless the reviewer explicitly overrides.
6. **Approval queue.** The reviewer sees the draft next to the brief with source links, edits inline (the checker re-runs) and
   approves or rejects. Approving saves and approves exactly the text on screen; an override never covers a problem the reviewer has not seen.
7. **Sending.** Only approved drafts. Every send re-checks the rules at send time (below).

## Compliance and safety (enforced in code, tested)

| Rule | Where |
|---|---|
| Nothing sends without approval | `send_draft` refuses any draft that is not `approved`; approval is a separate API call |
| Business emails only | personal-mailbox and disposable domains rejected at sourcing and at send time |
| Opt-out in every email | signed one-click link + `List-Unsubscribe` and `List-Unsubscribe-Post` headers; a GET never unsubscribes anyone (link scanners), the confirm POST does |
| Postal address | appended to every email; real sending refuses to start without one (CAN-SPAM) |
| Suppression list | email and whole-domain entries; checked at sourcing and again at send time; opt-outs cancel pending drafts |
| Interrupted work | a worker crash never re-sends an email: the draft is marked failed for a person to check. Interrupted research is queued again, up to 3 times |
| Rate limits | daily cap, minimum interval between sends, one email per company per 30 days; a rate-limited draft stays approved and is retried |
| No accidental real sending | needs `SCOUTLINE_SENDING_ENABLED=1`, SendGrid key, from address, postal address, API token, a secret of at least 32 characters and a public https address for the opt-out link; otherwise the dry-run mailer is used. Reserved/test domains (`.example`, `.test`) can never be delivered |
| Agent cannot be steered by web pages | page text is untrusted data; the agent has no tool that sends or writes; `fetch_page` is limited to the company's domain and URLs the news search returned |
| SSRF-safe fetching | public IPs only, re-validated after each redirect, the connection pinned to the validated address, default ports only, size/time limits, robots.txt honoured (also after a redirect; an unreadable one means no), one request per second per host |

GDPR/CAN-SPAM notes: this is B2B outreach to work addresses with a clear opt-out and sender identity. Whether outreach to a
given person is lawful (for example under GDPR "legitimate interest" or national rules such as Germany's) depends on their
jurisdiction and your situation; configure the suppression list and ICP accordingly and take legal advice before sending at scale.

## What is measured, and what is not

Honest status against the targets in the brief:

| Target | Status |
|---|---|
| Research + draft under 60 s per lead | **Pipeline measured, real model not yet.** With the rule-based sandbox model the 31-lead suite runs at p95 under 0.1 s. The real figure depends on Claude and the fetches; the app stores per-lead research and draft time and the Results tab reports average, p50 and p95 |
| Under $0.10 per lead | **Not yet measured**: needs the real model. Cost is metered per call and stored per lead, with a hard per-lead ceiling (default $0.10) that fails a runaway lead |
| At least 80% of drafts approved without edits (blind review of 30) | **Not yet run.** `python -m eval.blind_review export` produces an anonymised, shuffled CSV and `score` reports the rate with a 95% interval; it needs the real model's drafts and a human reviewer |
| Every claim in a draft traces to a source link | **Verified**: enforced by `record_fact` verification and the checker; tests assert it for every sample lead, and the Gauge suite gates it in CI |
| Nothing sends without approval; rate limit and opt-out enforced | **Verified** by tests, including double-send protection and suppression at send time |
| Runs under Gauge in CI | **Done** for the agent path (31/31 on the baseline); results are also in the hosted Gauge dashboard |
| Real integrations | **Apollo and SendGrid adapters are written to their public API docs and unit-tested against mocked HTTP, but have not been run against the live services** (no keys yet). Expect to adjust field names on the first real run |

### A sample draft (from the sandbox's rule-based model, so it reads like a template)

```
Subject: Quick question for Harborline Freight

Hi Mara,

I saw that Harborline Freight opened a second warehouse in Antwerp in October 2026 to cut delivery times in Belgium.
I also noticed that Harborline Freight hired a Head of Partnerships in September 2026 to grow its carrier network.
I'm reaching out because we help B2B teams reach the right buyers with researched, personalised outreach.

Would a short call next week be useful?

Best,
Alex
```
Sources: f1, f2 → `https://harborline.example/news` (verbatim quotes verified against the fetched page). Checker: clean.
`harborline.example` is a fictional company on a reserved domain.

### Cost breakdown (to be filled in with the real model)

Per-lead cost is stored (`leads.cost_usd`, tokens in and out) and summed in the Results tab. Expected shape: one research loop of
up to 8 tool turns on Sonnet (the dominant cost, mostly page text as input tokens), one draft call on Sonnet, and two short
Haiku calls that verify the facts and the claims. At the published Sonnet 5.5 price of $2 / $10 per million tokens, about 25k input and 1.5k output tokens
would cost roughly $0.065, which is why the default ceiling is $0.10. That is an estimate, not a measurement.

## Run it

```bash
cp .env.example .env        # set SCOUTLINE_DB_PASSWORD and SCOUTLINE_SECRET (openssl rand -hex 32)
docker compose --env-file .env up -d --build
# UI http://localhost:8815   API http://localhost:8814/docs
```

On the server, `scripts/deploy-server.sh [FULL_SHA]` pulls the image CI built and scanned for that commit
(`ghcr.io/devhamza246/scoutline-app:<sha>`) instead of rebuilding; it falls back to building that commit locally, and
`SCOUTLINE_IMAGE_MODE=build` forces that. The image and the compose file both come from the given commit, so an older SHA is a rollback.
Python packages are locked in `constraints.txt`; the command to refresh it is at the top of that file.

It starts in **sandbox mode** by default. For real use set `SCOUTLINE_DEMO_MODE=0` and add `ANTHROPIC_API_KEY`, `APOLLO_API_KEY`,
and for sending `SENDGRID_API_KEY`, `SCOUTLINE_FROM_EMAIL`, `SCOUTLINE_FROM_NAME`, `SCOUTLINE_POSTAL_ADDRESS`,
`SCOUTLINE_API_TOKEN` and `SCOUTLINE_SENDING_ENABLED=1`. The API refuses to start in
real mode without a token, and then needs it for reads too. Put the UI behind authentication: it holds the token, so anyone who can
open it can see the lead data and approve drafts. Use `SCOUTLINE_SENDGRID_SANDBOX=1` to validate SendGrid setup without delivering.

### Holding real people's data

- `SCOUTLINE_KEEP_DATA=1` stops demo mode from wiping the database. Set it on any copy that has ever held real leads.
- `SCOUTLINE_RETENTION_DAYS` deletes leads, briefs and drafts after that many days (default 0, keep). Leads the company cooldown still needs stay until it ends.
- The Activity tab (or `POST /api/people/forget`) deletes one person's data and strips the address from the log. The opt-out list always survives.
- An approval belongs to the mailer it was given for. If you switch from dry run to real sending, drafts that were still waiting need a new approval.

### No Apollo? Import your own leads from a CSV

In real mode (not the public sandbox) the first tab has a CSV upload, and the API has `POST /api/leads/import` with `{name, offer, csv}`.
Any export with an **Email** column and a **Company** or **Website** column works; headers are matched loosely (`Work Email`,
`Organisation`, `Job Title`, `Number of Employees`, a single `Name` column, comma/semicolon/tab separated, UTF-8 with or without a BOM).
A template is in [`examples/leads-template.csv`](examples/leads-template.csv).

- Rows go through the **same compliance gate** as every other source: personal mailboxes, duplicates (in the file and in the database),
  suppressed addresses and recently contacted companies are skipped, and each skipped row comes back with its reason (nothing is dropped silently).
- The company website defaults to the work-email domain, so a bare list of work emails plus company names is enough.
- Capped at `SCOUTLINE_MAX_CSV_LEADS` (default 50) leads per import, because every researched lead spends model credits.
- Disabled in the public sandbox on purpose: a shared demo should never hold real people's data. Only import contacts you have a lawful basis to approach.

## Tests and evaluation

```bash
pip install -e ".[ui,dev]" "git+https://github.com/devhamza246/gauge.git"
docker run -d -e POSTGRES_PASSWORD=testadmin -p 127.0.0.1:55433:5432 postgres:16-alpine
pytest                                   # fetch/SSRF, fact verification, checker, pipeline, sending rules, CSV import, API, eval
gauge ci -c eval/gauge.yml               # agent-path regression gate against eval/gauge-baseline.json
python -m eval.blind_review export --n 30   # then fill in the verdicts and run `score`
```

## Known limits

- One workspace in real mode, no auth model beyond one API token (multi-user is out of scope for v1).
- News search uses Google News RSS (titles and dates only), so facts from news are headline-level; the company's own pages carry the detail.
- The checker is rules plus the fact-verification guarantee; it cannot judge whether a true fact is a good hook. That is what the human reviewer is for.
- In the public sandbox each visitor gets a private workspace, identified by the `?w=` id in the page address: anyone with the full address can open it. Everything is wiped every six hours.
- No reply handling or follow-ups, no LinkedIn automation, no HubSpot/Salesforce sync (v2).

MIT licensed.

---

More on how Scoutline was designed and what it does: [Scoutline project write-up on hamzacodes.dev](https://hamzacodes.dev/projects/scoutline).

Built by Hamza Hameed, Python backend & AI engineer in Lahore - [hamzacodes.dev](https://hamzacodes.dev)
