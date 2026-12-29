# Scoutline

**An agent researches each lead and drafts the email. You approve in one click. Nothing sends without you.**

Give Scoutline an ideal-customer profile and your offer. It finds leads, deduplicates them against your database, reads each
company's own website and recent news, writes a short personalised email whose every claim links to a source, runs a checker
for unverifiable claims and spammy phrasing, and puts the draft in an approval queue. You approve, edit or reject. Only
approved emails are sent, through a rate-limited, opt-out-enforcing sender, and every step is logged as a CRM activity record.

**Live sandbox:** https://scoutline.hamzacodes.dev. It runs on **fictional sample companies with a rule-based stand-in for
the language model and a dry-run mailer**: nothing is fetched from the internet and no email is ever delivered. It shows the
full workflow and the safety rules; it does not show real writing quality (see [What is measured](#what-is-measured-and-what-is-not)).

**Setting up a server?** Follow the [quick steps](#quick-steps).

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
Haiku calls that verify the facts and the claims. At the published Sonnet 5.6 price of $2 / $10 per million tokens, about 25k input and 1.5k output tokens
would cost roughly $0.065, which is why the default ceiling is $0.10. That is an estimate, not a measurement.

## Run it on your computer

```bash
cp .env.example .env        # set SCOUTLINE_DB_PASSWORD (openssl rand -hex 24) and SCOUTLINE_SECRET (openssl rand -hex 32)
docker network create ingress_default    # once: the compose file expects this network
docker compose --env-file .env up -d --build
# UI http://localhost:8815   API http://localhost:8814/docs
```

It starts in **sandbox mode** by default. Python packages are locked in `constraints.txt`; the command to refresh it is at the top of that file.
For a server, and for real mode, see [Deploy on a new server](#deploy-on-a-new-server).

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

## Deploy on a new server

This installs the public sandbox, the same as the live site. It takes seven steps.

✅ = run on an empty Docker machine on 2026-12-29 with made-up secrets. ⚠️ = not tested on a clean machine.

### Quick steps

1. Set up the server first: do steps 1 to 8 of the [homelab guide](https://github.com/devhamza246/homelab#set-up-a-new-server) (private repository). ⚠️
2. Download the code: ✅
   ```bash
   git clone https://github.com/devhamza246/scoutline.git /mnt/Data/Github/scoutline
   ```
3. Go into the folder. Run all later commands there: ✅
   ```bash
   cd /mnt/Data/Github/scoutline
   ```
4. Create the settings file. Paste the whole block: ✅
   ```bash
   (umask 077; cat > .env <<S
   SCOUTLINE_DB_PASSWORD=$(openssl rand -hex 24)
   SCOUTLINE_SECRET=$(openssl rand -hex 32)
   SCOUTLINE_PUBLIC_URL=https://scoutline.hamzacodes.dev
   SCOUTLINE_DEMO_MODE=1
   SCOUTLINE_DAILY_SEND_CAP=500
   S
   )
   ```
   It makes the password and the secret for you. You do not need any accounts or API keys.
5. Start the app: ✅
   ```bash
   scripts/deploy-server.sh
   ```
   Wait for the last line: `Deployed scoutline` and a commit number.
6. Check it on the server: ✅
   ```bash
   docker compose ps
   curl http://127.0.0.1:8814/healthz
   ```
   You should see five containers, all `healthy`, and then `{"status":"ok"}`.
7. Check it from outside: open https://scoutline.hamzacodes.dev and press **Find and research leads**. Drafts appear under **Approval queue** after a few seconds. ⚠️

Done. Something wrong? See [Check and fix](#check-and-fix). The rest of this section is detail you can skip.

### Required settings

Quick step 4 fills in both. Never commit `.env`.

| Setting | What it is | Where to get it |
|---|---|---|
| `SCOUTLINE_DB_PASSWORD` | Password of Scoutline's own database. Letters and digits only. Changing it here later does not change the database | `openssl rand -hex 24` |
| `SCOUTLINE_SECRET` | Signs opt-out links and visitor ids. Changing it breaks opt-out links already sent | `openssl rand -hex 32` |

### Optional settings

The app starts without these. Quick step 4 sets the first three to match the live site.

| Setting | Default | What it is |
|---|---|---|
| `SCOUTLINE_PUBLIC_URL` | `http://localhost:8814` | Public address, used in opt-out links |
| `SCOUTLINE_DEMO_MODE` | `1` | `1` = sandbox. `0` = real mode |
| `SCOUTLINE_DAILY_SEND_CAP` | `25` | Emails per day (in the sandbox: per visitor, and never delivered) |
| `SCOUTLINE_KEEP_DATA` | `0` | `1` = never wipe the database, even in sandbox mode |
| `SCOUTLINE_RETENTION_DAYS` | `0` | Delete leads after this many days. `0` keeps them |
| `SCOUTLINE_MIN_SEND_INTERVAL_S` | `30` | Seconds between real emails |
| `SCOUTLINE_PER_DOMAIN_COOLDOWN_DAYS` | `30` | Days before the same company can be emailed again |
| `SCOUTLINE_MAX_LEADS_PER_ICP` | `10` | Leads per search |
| `SCOUTLINE_MAX_CSV_LEADS` | `50` | Leads per CSV import |
| `SCOUTLINE_MAX_COST_PER_LEAD_USD` | `0.10` | A lead that costs more is stopped |
| `SCOUTLINE_RESEARCH_MODEL`, `SCOUTLINE_DRAFT_MODEL` | `claude-sonnet-5-6` | Claude models for research and writing |
| `SCOUTLINE_FAST_MODEL` | `claude-haiku-5-5` | Claude model for the verifier |
| `SCOUTLINE_FETCH_TIMEOUT_S` | `8.0` | Seconds to wait for a web page |
| `SCOUTLINE_USER_AGENT` | `ScoutlineBot/0.1 (+repository link)` | How the page fetcher names itself |
| `SCOUTLINE_API_PORT`, `SCOUTLINE_UI_PORT` | `8814`, `8815` | Ports on the server itself (`127.0.0.1` only) |
| `POSTGRES_DATA_DIR` | Docker volume | Full path of the folder for the database files, for a faster disk. Stop the app and copy the files there first, otherwise it starts with an empty database |

Real mode needs more settings, see [Real mode](#real-mode). Do not put `SCOUTLINE_IMAGE_TAG` in `.env`: the deploy script sets it.
Compose sets `DATABASE_URL`, `REDIS_URL` and `SCOUTLINE_API_URL`. `SCOUTLINE_LLM_MODE`, `SCOUTLINE_CASSETTE` and `SCOUTLINE_EAGER` are only for tests.

### Database and data ✅

You do not need to do anything. The first start creates the volume `scoutline_pgdata`, and the API creates and updates the tables each time it starts.
There is no seed step: the sample companies are in the code, and a visitor's search copies them into that visitor's workspace.
The sandbox wipes all of it every six hours. Redis keeps nothing on disk.

A copy that held real leads is different: its volume contains the opt-out list and must be moved, together with its old `.env`
(homelab guide, "Bring data from the old server"). ⚠️

### Check and fix

More checks, on the server: ✅

```bash
curl -sS http://127.0.0.1:8814/api/status    # contains "demo_mode":true and "mailer":"dry-run"
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8815/    # 200
```

| Problem | What to do |
|---|---|
| `network ingress_default ... could not be found` | Homelab step 8 is not done |
| A container is not healthy | Read its log: `docker logs scoutline-api` (or `scoutline-worker`, `scoutline-ui`) |
| The site shows `502` | Nginx cannot reach the containers. Check `docker compose ps` |
| The site shows `530` | The Cloudflare tunnel is down. See homelab step 8 |
| No drafts appear | The worker is not running. Read `docker logs scoutline-worker` |

The deploy script updates the code to the newest `main` and pulls the image that CI built for it. The image is public, so no `docker login` is needed.
If the pull fails, the script builds the image on the server instead. ⚠️

### Later deploys and rollback

Deploying is manual. Merge to `main`, wait until CI is green (it publishes the image), then on the server:

```bash
scripts/deploy-server.sh                     # newest main ✅
scripts/deploy-server.sh <FULL_COMMIT_SHA>   # rollback: the image and compose file of that commit ✅
```

- After changing `.env`, run the script again. It restarts only what changed. ✅
- Images exist for commits on `main` from `8970de0` (2026-12-20) on. `SCOUTLINE_IMAGE_MODE=build` in front of the command builds on the server instead of pulling. ⚠️
- **A rollback does not undo database changes.** Going back to before `e403edf` also needs the old unique indexes, see "Rollback" in the
  [workspaces design](docs/superpowers/specs/2026-12-23-demo-workspaces-design.md). ⚠️
- The next run without a commit goes to the newest `main` again, so revert the bad change there first.
- `docker compose down` stops the app and keeps the database. Adding `-v` deletes it.

### Real mode

⚠️ The live services (Claude, Apollo, SendGrid) have never been used with this code. Do not switch the public sandbox over: use a separate copy.

1. Set `SCOUTLINE_DEMO_MODE=0` and `SCOUTLINE_KEEP_DATA=1`.
2. Set the settings marked "to start" below.
3. Put a login in front of the UI. It holds the API token, so anyone who can open it can see the lead data and approve drafts.
4. To send emails, also set the ones marked "to send", and a public https `SCOUTLINE_PUBLIC_URL`. Start with `SCOUTLINE_SENDGRID_SANDBOX=1`.
5. Look at `/api/status`. `sending_blockers` lists what is still missing.

| Setting | Needed | What it is, where to get it |
|---|---|---|
| `SCOUTLINE_API_TOKEN` | to start | Protects the API: `openssl rand -hex 32` |
| `ANTHROPIC_API_KEY` | to start | Claude Console, API keys. Costs money per lead |
| `APOLLO_API_KEY` | optional | Finds leads: Apollo's API settings. Without it, import a CSV |
| `SENDGRID_API_KEY` | to send | SendGrid, Settings, API Keys |
| `SCOUTLINE_FROM_EMAIL` | to send | Sender address. It must be verified in SendGrid |
| `SCOUTLINE_FROM_NAME` | to send | Sender name |
| `SCOUTLINE_POSTAL_ADDRESS` | to send | Your postal address, added to every email (required by CAN-SPAM) |
| `SCOUTLINE_SENDING_ENABLED` | to send | `1` = allow real sending |
| `SCOUTLINE_SENDGRID_SANDBOX` | optional | `1` = SendGrid checks each email but does not deliver it |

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
