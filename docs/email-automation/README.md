# Email Automation

> **Status: built, merged to `main`, live-tested end to end.** `email-ingest` (every 10
> minutes) and `email-confirm` (every minute) are scheduled by migration
> `20260817000000_email_ingest_cron.sql`; `email-token-health` (daily 02:15 UTC) by
> `20260828000000_email_token_health_cron.sql`.
> See [05-operations.md](05-operations.md#scheduling) for the exact SQL, and for the
> launcher-cache trap that leaves `job_run_details` empty after a `db push`.

## What it does, in one paragraph

Banks email commission and fee reports to hotels. Today a user downloads the PDF and
uploads it into the Credit Card OCR wizard by hand. Email Automation removes that step for
one document type: the customer sets up a mail-forward rule once, and every report after
that is read, extracted, GL-mapped and queued for one click of approval in that business
unit's own Carmen ERP. Once the BU turns review off, the report is posted with nobody in between.
Each business unit (BU) gets its own `AIAGENT+<tag>@carmensoftware.com`
address. The tag in the address, not the document's contents, tells the system
which BU's books to write to. The system reads the tag before any LLM call, so it costs nothing.

## Where this fits

This is the inbound half of a wider "documents in, JV out" pattern shared with the
Credit Card OCR wizard (`CLAUDE.md`, section *Credit Card OCR (4-step wizard)*). It uses the same extraction
code, GL-mapping service, Carmen posting call and `credit_cards` table. Two things differ:
how the document arrives, and who stands between it and Carmen.

Since 2026-08-28 that second point is a per-BU switch, not a property of the pipeline.
`auto_post` defaults to **off**, so a document waits in a queue for a human. A BU turns
review off once it has seen enough to stop watching. Since 2026-09-04 the switch covers
only the documents we read cleanly. Anything the queue would have printed a reason for
waits for a person under either setting. See
[07-human-in-the-loop.md](07-human-in-the-loop.md).

## Doc map

| File | Read this for |
|---|---|
| [01-requirements.md](01-requirements.md) | What the feature must do, who it's for, the business rules |
| [02-architecture.md](02-architecture.md) | How it works — sequence diagrams for every flow, the cost/refund gate ladder |
| [03-api-reference.md](03-api-reference.md) | All 16 endpoints across both routers, auth model, error shapes |
| [04-data-model.md](04-data-model.md) | The two tables, migration lineage, the `reason_code` taxonomy |
| [05-operations.md](05-operations.md) | Env vars, cron, observability, runbook, tests, known gaps |
| [06-decision-log.md](06-decision-log.md) | What was decided, why, and what was tried and reverted |
| [07-human-in-the-loop.md](07-human-in-the-loop.md) | The review step before posting, the `auto_post` switch, and the two screens that replaced the wizard entry. Written as the design; built as written |

Two documents live outside this folder because their audience is the Carmen
ERP development team, not an OCR-app developer:

| File | Audience | Covers |
|---|---|---|
| [`../CARMEN_INTEGRATION.md`](../CARMEN_INTEGRATION.md) | Carmen devs (English) | The integration *contract*: why the API is shaped this way, the settings API, the proposed (unbuilt) webhooks, JV posting |
| [`../CARMEN_API_SPEC.md`](../CARMEN_API_SPEC.md) | Carmen devs (Thai) | Endpoint-by-endpoint reference for the 6 customer-facing routes, with the error-code table |

This folder is for someone extending or debugging our side: the ingest
pipeline, the data model and operations. It links to those two documents instead of
repeating them. Where this folder and `CARMEN_INTEGRATION.md` describe the same endpoint,
this folder adds the two cron-only routes that neither of the other documents covers.

## Glossary

| Term | Meaning |
|---|---|
| **BU** / **tenant** | A business unit, identified by the pair `(host, bu_code)` — the same identity `/auth/exchange` resolves at login. One Carmen installation can have several BUs. |
| **Ingest tag** | Random 8-hex string issued to a BU the first time it successfully enables the feature, e.g. `a1b2c3d4`. Never reissued. |
| **Ingest address** | `AIAGENT+<tag>@carmensoftware.com` — the address the customer forwards mail to. `null` until a tag exists. |
| **Rule** | One BU's mapping of a bank to filename patterns, an optional sender hint, and an optional PDF password. Decides whether an attachment is processed at all. |
| **`owner_emails`** | Optional second admission layer — the customer's own addresses. Empty = accept any sender. |
| **Posting credential** | A per-BU Carmen API token with no expiry, used to post JVs with nobody logged in. |
| **Ledger** | The `email_documents` table — one row per (message, attachment) ever looked at; the dedupe key and the audit trail. |
| **Claim** | The atomic insert into the ledger that both dedupes and marks "processing has started" for one attachment. |
| **Arrival mode** | *Auto-forward* (a mailbox rule the bank's mail never touches a human) vs *manual forward* (an employee forwards it by hand). Both produce the same tag; only the sender identity and bank detection differ. |
| **Entitlement** | Whether the BU has a live monthly package — checked at write time and again on every poll, since a lapsed package doesn't rewrite settings. |

## Source files

| Path | Role |
|---|---|
| `backend/app/services/email_automation/ingest.py` | The IMAP poll and forwarding-confirmation sweep: routes each attachment to its BU and hands it to the pipeline |
| `backend/app/services/email_automation/pipeline.py` | One document end to end: open, charge, extract, GL-map, post — `_run_document()` is the outline, one function per step below it; `_charge_and_extract()` is the refund boundary |
| `backend/app/services/email_automation/ledger.py` | Every `email_documents` state write: claim, park, finish, dedupe, `_review_flags()` |
| `backend/app/services/email_automation/review.py` | The human's two verbs: `approve_document()` / `reject_document()` |
| `backend/app/services/email_automation/ingest_settings.py` | Settings store and its validation, tag allocation, tax-ID checks, readiness |
| `backend/app/services/email_automation/credential.py` | The two secrets (PDF passwords, Carmen posting token): decrypt, verify, store, token health |
| `backend/app/routers/email_automation/settings_api.py` | The Settings API + the four cron-triggered `/email-ingest/*` routes |
| `backend/app/routers/email_automation/review.py` | The review queue's own API, on our session JWT rather than the customer's Carmen token |
| `backend/app/models/email_automation.py` | ORM: `EmailIngestSettings`, `EmailDocument` |
| `backend/app/models/schemas/email_automation.py` | Request payloads: `RuleIn`, `SettingsIn`, `TokenIn` |
| `frontend/src/features/email-settings/pages/EmailSettings.tsx` + `frontend/src/hooks/email-settings/` + `frontend/src/features/email-settings/api/emailAutomation.ts` | The customer's settings screen at `#/CreditCardOCR/email-settings`, opened from Carmen's menu (decision-log #34) — see [02-architecture.md](02-architecture.md#frontend-surface) |
| `frontend/src/features/credit-card/pages/ReviewQueue.tsx` + `ReviewDocument.tsx` + `features/credit-card/hooks/useReviewQueue.ts` + `features/credit-card/api/emailReview.ts` | The customer-facing queue at `#/CreditCardOCR` and the review page behind it |
| `scripts/qa/email_ingest_e2e.py` | End-to-end script against the real dev mailbox + database |
| `supabase/migrations/20260803000000_email_automation.sql` and eight migrations after it | Schema — full lineage in [04-data-model.md](04-data-model.md#migration-lineage) |
