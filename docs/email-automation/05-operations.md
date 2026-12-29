# Operations

## Config

All in `backend/app/config.py`, documented at `backend/.env.example`.

| Var | Default | Effect |
|---|---|---|
| `EMAIL_INGEST_ADDRESS` | `ocr@carmensoftware.com` | The bare mailbox address. Each BU's actual ingest address is `<user>+<tag>@<domain>` derived from this. |
| `IMAP_HOST` | `""` | **Empty disables the feature entirely** — `run_ingest()` returns `{"status": "disabled"}` without touching a mailbox. This is the master switch. |
| `IMAP_PORT` | `993` | |
| `IMAP_USER` | `""` | |
| `IMAP_PASSWORD` | `""` | |
| `IMAP_FOLDER` | `INBOX` | Quoted automatically before use (`_quoted_folder()`) so a folder name containing a space works |
| `IMAP_BATCH_SIZE` | `10` | Messages per poll, not per day. Sets the practical floor on the cron interval — see [Scheduling](#scheduling). The batch is taken from the **newest** matching UIDs, so held-back mail can never crowd out mail arriving now |
| `IMAP_HOLD_DAYS` | `14` | How far back `SEARCH … SINCE` looks, i.e. the retry window for mail handed back unread (BU switched off, package lapsed, module disabled, out of credits). Switch back on inside the window and the backlog replays; past it a held message drops out of every poll, and the daily `email-mailbox-purge` moves it — like every other message older than the window, processed or not — to the Trash (decision-log #50; Gmail empties the Trash after 30 days). Raising it also lengthens how long unwanted mail is re-fetched each poll; lowering it below the longest plausible poller outage means real mail can age out |
| `CARMEN_DEV_TOKEN` | `""` | Read **only** when `APP_DEBUG=true`. Never used in production — one shared credential would post every BU's JVs under the same identity, exactly what the per-BU token exists to avoid |

Shared vars this feature also depends on:

| Var | Role here |
|---|---|
| `MAX_FILE_SIZE_MB` | The IMAP `SEARCH … SMALLER` byte cap — the only size limit the ingest path has, since the interactive-upload size check in `shared/file.py` is never called from this path |
| `SESSION_ENCRYPTION_KEY` | Fernet key for both secrets stored in `email_ingest_settings` (PDF passwords, Carmen token) |
| `INTERNAL_JOB_TOKEN` | Bearer token both `/email-ingest/*` routes accept via `require_maintenance_auth` |
| `ALLOWED_CARMEN_HOSTS` | SSRF allowlist — also gates the Settings API itself; a host not on the list gets `422 invalid_uri` on every call for that BU |

## Deployment gap

`render.yaml` declares **no** `IMAP_*` or `EMAIL_*` variable. Grepping it for either
returns nothing. The live dev `.env` points `IMAP_HOST` at `imap.gmail.com` with folder
`ocr-test`, using a personal Gmail address as the shared mailbox. Before this goes to
production, add the `IMAP_*` / `EMAIL_INGEST_ADDRESS` vars to `render.yaml`, and provision
a real mailbox at the address customers are told to forward to
(`AIAGENT+<tag>@carmensoftware.com` per `../CARMEN_INTEGRATION.md §2.5`, not the dev Gmail
address).

## Scheduling

**All four jobs are scheduled.** `20260817000000_email_ingest_cron.sql` schedules
`email-ingest` every 10 minutes and `email-confirm` every minute.
`20260828000000_email_token_health_cron.sql` schedules `email-token-health` daily at 02:15
UTC (09:15 ICT, before the working day and after the overnight commission mail). It re-proves
every BU with email on or a live PMS key, because the credential is the BU's one.
`20261030000100_email_mailbox_purge_cron.sql` schedules `email-mailbox-purge` daily at 04:00
UTC, which calls `POST /api/v1/carmen/email-ingest/purge` (job token). `?dry_run=true` counts
and moves nothing, so run that by hand first in a new environment. The SQL below
is what the migrations run. It is reproduced because you re-issue it by hand when the
launcher cache goes stale (see below), and because it is documented as a docstring on
`check_token_health()` (`routers/email_automation/settings_api.py`):

```sql
select cron.schedule('email-ingest', '*/10 * * * *', $$
select net.http_post(
    url     := (select value #>> '{}' from system_configs
                 where key_name = 'app.base_url' limit 1)
               || '/api/v1/carmen/email-ingest/run',
    headers := jsonb_build_object(
        'Content-Type', 'application/json',
        'Authorization', 'Bearer ' || (select decrypted_secret
            from vault.decrypted_secrets where name = 'internal_job_token' limit 1)),
    body    := '{}'::jsonb);
$$);

select cron.schedule('email-token-health', '15 2 * * *', $$
select net.http_post(
    url     := (select value #>> '{}' from system_configs
                 where key_name = 'app.base_url' limit 1)
               || '/api/v1/carmen/email-ingest/health',
    headers := jsonb_build_object(
        'Content-Type', 'application/json',
        'Authorization', 'Bearer ' || (select decrypted_secret
            from vault.decrypted_secrets where name = 'internal_job_token' limit 1)),
    body    := '{}'::jsonb);
$$);
```

**Schedule the ingest poll at 10 minutes, not 5.** Attachments within a message are
processed serially, so a full `IMAP_BATCH_SIZE` batch costs roughly
`batch × (one vision call + two Carmen posts)` ≈ 3–5 minutes. Some banks send commission
daily. Across ~100 BUs that is ~300 messages a day, arriving mostly in one overnight
window. A 10-minute poll has a capacity of ~1,440 messages a day (144 polls × `IMAP_BATCH_SIZE` 10), so it
absorbs that load without polls routinely overlapping on a small instance.

**Use `value #>> '{}'`, never `trim(both '"' from value)`.** This substitution
silently disabled every HTTP-callback cron job for months. See
`supabase/migrations/20260715010000_fix_cron_sql_bugs.sql`. Copy the SQL above verbatim
and do not retype it.

**If `job_run_details` stays empty after scheduling**, pg_cron's launcher may not have
reloaded after `supabase db push` applied the schedule. This is a recurring trap on this project
(see the `pgcron_stale_launcher_cache` memory note). Re-issue one `cron.schedule`
call directly from the Supabase SQL Editor.

## Switching a mailbox to the `$OcrDone` queue (one-off, 2026-09-25)

The poll reads "mail without `$OcrDone`", not `UNSEEN`. On a mailbox that predates that,
nothing carries the flag yet. **Before the first poll of the new code**, run:

```bash
python scripts/ops/imap_mark_done_backfill.py            # dry run: counts only
python scripts/ops/imap_mark_done_backfill.py --apply
```

It flags every mail older than the hold window as done. No poll can reach those, and without
the flag they all count as `beyond_window` and raise the alert. Mail **inside** the window is
left pending on purpose. The first polls re-read it newest first, anything already decided
dedupes on `email_documents` for free, and anything the old `UNSEEN` queue lost because a
person had opened it is found and processed. `--seen-as-done` also flags in-window `\Seen`
mail (old behaviour, no re-reading, no recovery). The script reads `backend/.env`, so point that at
the mailbox you mean. Dev, 2026-09-25 dry run: 209 old → done, 86 in-window left pending.

## Observability today

| Where | What it shows |
|---|---|
| `#/admin/jobs` | One row per poll, `job_name = "email-ingest"`, `rows_affected` = documents posted that poll |
| `#/admin/anomalies` | `email_ingest_unrouted` — WARN, tenant `"system"`, raised when a single poll has ≥5 messages with no resolvable tag |
| `#/admin/anomalies` | `email_ingest_beyond_window` — WARN, tenant `"system"`, raised when any pending mail (no `$OcrDone`) is already older than `IMAP_HOLD_DAYS`. Deduped while the alert is open, so a standing backlog raises one alert, not one per poll. This is the only signal that a poller outage longer than the window ate real mail |
| `GET /api/v1/carmen/settings` | Per-BU `status.documents_total` / `status.last_received_at` (an aggregate `COUNT`/`MAX` over `email_documents`) |
| `cron.job_run_details` (`email-documents-purge`) | Daily 03:50 UTC retention: `skipped` deleted at 90 d, other terminal rows scrubbed at 90 d and deleted at 2 y, `pending_review` untouched, `job_runs` at 90 d — see [04-data-model.md](04-data-model.md#email_documents) |

**`#/admin/email` reads `email_documents`.** It offers a list, filters by `status` / `reason_code` /
tenant / date, per-row detail (error, Message-ID, bank, task), and the two manual buttons
(Poll documents, Check confirmations). The `held` and `beyond-window` counts appear in the
poll toast. Neither leaves a row in the table, so the toast is the only place a growing backlog is
visible.

## Running with review on

`auto_post` defaults to `false`, so a new BU's documents stop at `pending_review` instead of
posting. **A BU with `auto_post` on still parks anything flagged** (decision #24). A queue on a
BU you believe is fully automated is the feature working, not a fault. It has three operational
consequences:

- **`rows_affected` on `#/admin/jobs` counts posted documents, so it reads `0` for a BU in
  review** even on a poll that worked perfectly. The poll summary carries `pending_review`
  separately, and that is the number that moves. Before you read a run of zeroes as a broken poll,
  check whether the BUs involved have review on.
- **The backlog cap is 50 pending per BU.** Past it, mail is handed back unread. No ledger
  row is written, nothing is charged, and the mail replays on the poll after someone clears the queue. The cap is
  bounded by `IMAP_HOLD_DAYS`, so a BU that ignores its queue for longer than the hold
  window loses the offer, and `email_ingest_beyond_window` is the alert that says so.
- **Nobody tells the customer their queue is waiting.** There is no outbound mail in this
  codebase (see [Not built](02-architecture.md#not-built)), and only someone already in the app sees the
  in-app bell. We can see the queue depth in
  `#/admin/email` (filter `status = pending_review`). The customer sees it only when they open the
  page.

```sql
-- who is sitting on a queue nobody is reading
select tenant_id, count(*), min(created_at) as oldest
from email_documents
where status = 'pending_review'
group by tenant_id
order by oldest;
```

Use SQL directly only when you need something the page does not group by:

```sql
select message_id, attachment, status, reason_code, error_message, created_at
from email_documents
where tenant_id = :tenant_id
order by created_at desc
limit 50;
```

## Runbook

| Symptom | Likely cause | Check |
|---|---|---|
| Every poll shows `FAILED` on `#/admin/jobs` | IMAP folder name has a space and isn't being quoted, or credentials are wrong | Confirm `_quoted_folder()` is in the code path you're running (it should be — check the app version deployed); test `IMAP_USER`/`IMAP_PASSWORD` directly against `IMAP_HOST` |
| Zero messages, ever | `IMAP_HOST` empty (feature off), wrong `IMAP_FOLDER`, or the server rejected `SEARCH … SMALLER` and there's nothing pending | Check `run_ingest()`'s return isn't `{"status":"disabled"}`; confirm the folder actually holds mail without `$OcrDone` (`UID SEARCH NOT KEYWORD $OcrDone`) inside the hold window |
| Messages arrive but land as `unrouted` | The tag isn't present in `Delivered-To` / `X-Original-To` / `Envelope-To` / `Received: … for` | Dump the raw headers of one such message; confirm the customer copied the address from the settings screen rather than typing it |
| A BU's documents are all `no_rule_match` | `filename_patterns` too narrow for how this bank actually names its files | Point the customer at "start broad, narrow later" — `.pdf` accepts everything from that bank as an escape hatch |
| A previously-working BU starts failing with `carmen_unauthorized` | Carmen token expired, was rotated, or was revoked on Carmen's side without the OFF/ON cycle. Since decision-log #35 every open of Carmen's menu rotates it, so also check whether the settings page showed *"New token from Carmen not stored"* | Since 2026-08-28 the pipeline itself clears `verified_at` on the first 401, so `GET /settings/token` already says "unproven" — the fix is a fresh token, then replay the failed documents. `POST /email-ingest/health` re-checks every BU at once. Opening email settings from Carmen's menu replaces the token only once it is refused (decision-log #45); to switch to another user's token while the stored one still works, paste it on the settings page |
| A BU fails with `carmen_rejected` | Carmen read the JV and declined it — the `error_message` carries Carmen's own `Code` and text | Read the row's message first: it is Carmen's verdict verbatim, not our summary of it. Before 2026-08-28 this reason also absorbed every HTTP-level refusal, so older rows saying "Carmen rejected the JV" with no detail are usually dead tokens, not bad JVs |
| `gmail_confirmed_at` stays null despite the customer insisting they set up the forward | Google changed the confirmation link format — `auto_confirm_forwarding()` targets an undocumented interface | Check application logs for `"Could not follow the confirmation link"`; this is the one failure mode that breaks silently by design |
| A BU switched the feature back on and the mail from the off period is not posted | **Expected since 2026-08-18.** Mail older than `enabled_at` is recorded `skipped / ingest_paused` and never scanned: switching the feature off means the customer keyed those documents by hand, and a manual Carmen entry is invisible to the duplicate guard, so replaying the backlog posted everything twice | Filter `#/admin/email` on reason `ingest_paused` — that list *is* the set of documents they must key themselves. To ingest one anyway: re-send it (a fresh arrival time), since the `$OcrDone` flag and the ledger row both make the original a no-op |
| A BU switched the feature back on and nothing arrives at all | Their mail was held while off and `IMAP_HOLD_DAYS` has since passed, or it was deleted / moved out of the polled label. Reading it no longer matters (since 2026-09-25 the queue is `$OcrDone`, not `\Seen`) | If the messages are still in the label they are either past the window (send them again) or already carry `$OcrDone` — `scripts/dev/reset_email_test.py --unread` clears it on dev. Held mail writes no `email_documents` row by design (a ledger row would dedupe it out of ever being retried), so the only live signal is the `held` count in the poll toast on `#/admin/email` |
| A customer forwarded something and there is no row at all | Their attachment was a type this module cannot read (`.xlsx`, `.rar`, a `.zip` of CSVs), or the mail named no file whatsoever | Filter `#/admin/email` on reason `unsupported_attachment` — since 2026-08-18 a mail whose every attachment was refused writes one `skipped` row per rejected filename, free. **Still no row?** Then the mail named no file at all (a "your statement is ready" notice), or it never reached us: check `unrouted` on that poll and the raw `Delivered-To` header |
| A credit was charged but nothing posted | Look at the `email_documents` row for that message — `reason_code` explains exactly which post-charge gate stopped it | Query as above; cross-reference against [04-data-model.md's taxonomy](04-data-model.md#reason_code-taxonomy) for whether it should have refunded |

## Testing

| Suite | Covers |
|---|---|
| `backend/tests/unit/test_email_ingest_routing.py` | Tag extraction (incl. the Gmail-omits-`Delivered-To` case), `To:` never used as a source, `resolve_by_tag`, `foreign_tax_id`, `gmail_confirm_code`, `sender_allowed`, `match_rules` |
| `backend/tests/unit/test_email_ingest_pipeline.py` | Happy path, `submitted_at` stamping, AI GL-mapping fill, refund behaviour, Carmen decline vs. transport failure, owner-address gate, no-rule-match cost, tax-ID parking, atomic claim dedupe, tag routing, Gmail confirm + off-Google link refusal, `run_ingest` summary/`job_runs`/unrouted alert, magic-byte gate, attachment cap, folder quoting, UID-not-sequence-number addressing, crash-mid-poll hand-back, unsupported-attachment rows, duplicate-filename disambiguation, beyond-window counting |
| `backend/tests/unit/test_email_pipeline_contract.py` | What one document's run hands to everything around it: whose config, queue and register are read, which pool a failed read is refunded to, what the row of a stopped document still says, the JV body and token Carmen receives, and that a crash after Carmen took the JV never offers a second Approve |
| `backend/tests/unit/test_email_settings_service.py` | Validation matrix, encrypted-password round trip, dev-token-only-in-debug, token never echoed, entitlement gates, SSRF origin, pattern requirement, bank-TIN rejection, tag lifecycle |
| `backend/tests/integration/test_email_automation_router.py` | `_caller` shapes, rate limiting, rejection memoization, `_resolve` proof semantics, `_tenant_host` spellings, route wiring |
| `scripts/qa/email_multibu_loadtest.py` | Many documents from many BUs in one batch, against the dev DB and a real LLM: per-BU attribution of every row written, exact charging, tokens and USD per document, serial poll throughput vs the 10-minute tick, a concurrency probe, and the overlapping-poll guard. Carmen is a dry run — five `carmen_service` calls are patched, nothing is posted |

### Multi-BU load test

```bash
# 1. put real bank documents in backend/example_field/  (gitignored)
# 2. stop uvicorn — Supavisor caps the project at 15 connections
python scripts/qa/email_multibu_loadtest.py --mode batch --bus 5 --gates --dry-check   # free rehearsal
python scripts/qa/email_multibu_loadtest.py --mode batch --bus 5 --gates > report.md   # real LLM
python scripts/qa/email_multibu_loadtest.py --mode concurrent --levels 1,2,4,8
python scripts/qa/email_multibu_loadtest.py --mode overlap
python scripts/qa/email_multibu_loadtest.py --mode cleanup     # only if a run died mid-way
```

`--dry-check` swaps both LLM calls for canned answers, so you can prove the harness
before spending any money. Mail goes to a `LoadTest` folder that the script creates, never to
`AR Agent`, which the deployed cron is polling. The script deletes scratch tenants and their rows
in a `finally`, after it prints the numbers. The script refuses to start if
`DATABASE_URL` points at production.

Run the whole feature's test surface:

```bash
cd backend && venv\Scripts\activate
pytest tests/unit/test_email_ingest_routing.py tests/unit/test_email_ingest_pipeline.py tests/unit/test_email_pipeline_contract.py tests/unit/test_email_settings_service.py tests/integration/test_email_automation_router.py -q
```

If the process hangs silently at startup instead of failing, the cause is usually a stuck
Windows `Winmgmt` service on this machine, not a test problem. Restart the service instead of
debugging the test suite.

**`scripts/qa/email_ingest_e2e.py`** runs 17 free-path and 3 paid-path cases against the real
dev mailbox and database. It delivers test messages with IMAP `APPEND` and not SMTP
(there is no SMTP send path in this codebase), so it can write a `Delivered-To`
header the way a real inbound hop would. It asserts that the free-path run leaves
`llm_usage_logs`, `ocr_tasks` and `credit_ledger` completely untouched. It changes
`email_ingest_settings` via raw SQL and restores it in a `finally` block. Running
ad-hoc scripts like this one against the dev database while `uvicorn` is also running can
hit Supabase's 15-connection session-pool cap (`EMAXCONNSESSION`). Connect on port `6543`
with `statement_cache_size=0` and do not raise the app's own pool size.

## Known gaps / roadmap

Everything below is a real, currently absent piece. It is listed here so nobody rediscovers
it by surprise.

- **No webhooks to Carmen.** `../CARMEN_INTEGRATION.md §3` (`document.posted`,
  `document.failed`) is a proposal, and nothing in this repo sends a signed outbound POST.
- **No retry of a failed document.** There is a single pass and one attempt, and a human has to re-forward.
- **Nothing notifies a BU that documents are waiting for them.** See *Running with review
  on* above. The 50-document cap exists because a queue nobody reads would
  otherwise keep charging for documents nobody has looked at.
- **Sender authentication is measured, not enforced.** `email_documents.auth_verdict`
  records our MX's dmarc/dkim/spf verdict (since 2026-09-23). After ~2 weeks, run
  `backend/db/queries.sql` item 26. If real auto-forwards pass DMARC, the next step is
  refusing `dmarc!=pass` for BUs that set `owner_emails`. Until then `sender_allowed`
  reads spoofable headers only.
- **The admin-JWT auth path is unreachable from any UI.** `_caller()` accepts
  `Bearer <admin JWT>` so operators can fix a customer's settings without a
  Carmen token, but `EmailSettings.tsx` only ever sends the raw Carmen token. No
  screen exercises the admin branch.
- **No i18n on `#/CreditCardOCR/email-settings`.** The page is English-only by design. CLAUDE.md makes English the
  default for a new surface, and the user kept it that way when the page became the
  customer's screen (decision-log #34).
- **No in-app link to `#/CreditCardOCR/email-settings` except the fix buttons.** Carmen's menu is the front
  door. Until Carmen ships it, send a BU that needs setup the URL
  `#/CreditCardOCR/email-settings?token=…&bu=…&uri=…`, or set it for them via the admin-JWT path.
- **Attachments within a message are processed serially**, not in parallel. This sets
  the ≥10-minute poll floor above. Parallelizing per message is the documented next
  step if daily-commission-bank backlogs start showing up in `job_runs`.
- **No outbound SMTP anywhere in this codebase.** See
  [02-architecture.md, Not built](02-architecture.md#not-built).
