# Data Model

Two tables, both introduced in `supabase/migrations/20260803000000_email_automation.sql`.
ORM in `backend/app/models/email_automation.py`.

## `email_ingest_settings`

One row per BU (`tenant_id` is the primary key). What Carmen wrote through
`PUT /api/v1/carmen/settings` / `.../settings/token`.

| Column | Type | Added by | Meaning |
|---|---|---|---|
| `tenant_id` | `uuid` PK, FK → `tenants(id)` | `20260803000000` | The BU this row belongs to |
| `ingest_tag` | `varchar(32)`, **nullable** | `20260803000000`, dropped `20260805000000`, re-added nullable `20260806000000` | The `+tag` in the ingest address. See [Schema drift](#schema-drift-worth-knowing) below |
| `enabled` | `boolean not null default false` | `20260803000000` | Whether the feature is switched on |
| `enabled_at` | `timestamptz`, nullable | `20260818010000` | The last off→on edge. Mail that arrived before it is `skipped / ingest_paused` instead of replayed — switching off means the BU is keying those documents by hand. Null = no filtering |
| `owner_emails` | `jsonb not null default '[]'` | `20260807010000` | Optional sender allow-list — empty accepts any sender. Encrypted at rest since 2026-10-29 (`{"enc": …}`, decision #49); only Python reads it (`sender_allowed`) |
| `tax_ids` | `jsonb not null default '[]'` | `20260803000000` | This BU's registered tax IDs — unique across all BUs |
| `rules` | `jsonb not null default '[]'` | `20260803000000` | Bank → filename-pattern rules; `pdf_password_enc` inside each is Fernet-encrypted |
| `carmen_token_enc` | `text`, nullable | `20260803000000` | Fernet-encrypted posting credential |
| `carmen_uri` | `text`, nullable | `20260804000000` | Origin this BU posts to; falls back to `https://<tenants.host>` when empty |
| `carmen_token_fp` | `varchar(16)`, nullable | `20260804000000` | First 8 hex of `sha256(token)` — names the credential without revealing it |
| `carmen_token_verified_at` | `timestamptz`, nullable | `20260804000000` | Last time the token was proven live; cleared (not deleted) only when Carmen refuses it — a real post's 401/403 or the daily check's. A check Carmen does not answer leaves it. NULL is what lets a link's token replace the stored one (decision-log #45) |
| `gmail_confirm_code` | `varchar(32)`, nullable | `20260807000000` | Kept as a fallback; expect `null` — see [06-decision-log.md](06-decision-log.md) |
| `gmail_confirm_at` | `timestamptz`, nullable | `20260807000000` | When a confirmation code was last seen |
| `gmail_confirmed_at` | `timestamptz`, nullable | `20260807020000` | When the poll followed the confirmation **link** and Google accepted it — the real "forward is live" signal today |
| `settings_saved_at` | `timestamptz`, nullable | `20261021000000` | When a person last saved these settings. Written **only** by `save_settings`. Opens the per-minute Gmail-confirmation sweep for 24 hours (`tags_awaiting_confirmation`), and is the `version` that refuses a save from a stale copy (decision-log #64). Not `updated_at`: the daily credential check moves that on every enabled row (decision-log #46) |
| `auto_post` | `boolean not null default false` | `20260829000000` | Post a **clean** document without a human — one `_review_flags()` had nothing to say about. Anything flagged parks either way (decision #24). **Default false**: a BU switching the feature on gets review on everything, and turns it off once it trusts the queue. Written **only** by `PUT /api/v1/carmen/settings` (behind `#/CreditCardOCR/email-settings`, decision-log #34) since 2026-09-08, and it is the one field there that **merges on omit** — absent keeps the stored value. The dedicated `PUT /api/v1/email/settings/auto-post` is gone: two writers meant an unrelated settings save reset the switch |
| `created_by` / `updated_by` / `created_at` / `updated_at` | via `TimestampMixin` + `WriterMixin` | `20260803000000` | Standard audit columns |

**Index:** `uq_email_ingest_tag` — unique on `ingest_tag` **where `ingest_tag is not null`**
(a partial index, so multiple BUs may simultaneously have no tag yet).

### Schema drift worth knowing

The original migration declared `ingest_tag varchar(32) not null unique`. Three days later,
`20260805000000` dropped the column entirely (a short-lived design that routed on tax ID
alone, see [06-decision-log.md #4](06-decision-log.md)), and `20260806000000` re-added it
**nullable**, with a partial unique index instead of a plain one. The ORM at
`models/email_automation.py` matches the *current* shape (nullable and partial-unique).
If you read only the first migration file, the column looks mandatory when
it no longer is.

## `email_documents`

One row per `(message, attachment)` ever looked at. It is the seen-message ledger and the audit
trail for every outcome, `reason_code` taxonomy included.

| Column | Type | Meaning |
|---|---|---|
| `id` | `uuid` PK | |
| `tenant_id` | `uuid not null`, FK → `tenants` | |
| `message_id` | `varchar(500) not null` | RFC-822 `Message-ID`, or `no-id-<uid>` when a message has none |
| `attachment` | `varchar(255) not null default ''` | Filename, truncated to 255 chars |
| `status` | `varchar(20) not null default 'received'` | `received` \| `pending_review` \| `posted` \| `rejected` \| `failed` \| `skipped` |
| `task_id` | `uuid`, FK → `ocr_tasks(id)`, nullable | Set once extraction has created a task |
| `bank_code` | `varchar(20)`, nullable | Recorded even on failure — see below |
| `doc_no` | `varchar(100)`, nullable | The document number, once known |
| `jv_no` | `varchar(50)`, nullable | Carmen's JV reference, once posted |
| `reason_code` | `varchar(50)`, nullable | Stable identifier — see the taxonomy below |
| `error_message` | `text`, nullable | Human-readable detail |
| `attempts` | `integer not null default 0` | Always `1` in practice — see [Not built](02-architecture.md#not-built)-adjacent note in 05-operations |
| `review_payload` | `jsonb`, nullable | The extracted document a reviewer edits, **only while `pending_review`**. Cleared by `_finish()` on every terminal transition. Keys: `extracted`, `flags`, `unmapped`, `guessed`, and `suggested` — the last being the dept/acc the AI chose, which since decision #25 lives here and nowhere else until a human approves ([shape](07-human-in-the-loop.md)). **Encrypted at rest** (decision #49): stored as `{"enc": <Fernet token>, "doc_type": …}` by `models/encrypted_json.py`, so `doc_type` is the only key SQL can read (`ar_reconcile.latest_real_sample` filters on it); raw-SQL readers decode with `read_stored()` |
| `reviewed_by` | `varchar(36)`, nullable | `carmen_user_id` of whoever approved or rejected it. No FK — there is no users table, and the id is opaque to us |
| `reviewed_by_name` | `varchar(100)`, nullable | Their username, from the same session claims. Stored because an opaque uuid answers nobody's question about who posted a JV |
| `reviewed_at` | `timestamptz`, nullable | When they did |
| `posting_started_at` | `timestamptz`, nullable | **The approve/reject claim.** Set by `_claim_for_review`'s compare-and-set (`UPDATE … WHERE status='pending_review' AND (null OR older than POSTING_CLAIM_TTL)`), given back by `_release_claim` on every exit before Carmen accepts, cleared by `_finish`. Non-null and younger than 5 min = someone is acting on the row; a second approve/reject gets 409. A timestamp rather than a status so no tab or count moves, and a claim left by a dead process expires instead of stranding the document. Replaced a `FOR UPDATE` that was released before `post_gljv` ran (DEF-1, 2026-09-24 QA) |
| `dismissed_at` | `timestamptz`, nullable | **Unused.** Nothing has written it since §18, and nothing has read it since the queue's dot was dropped (§24). The 2026-09-03 migration back-dated every historical `failed`/`rejected`/`skipped` row as dismissed so that pile would not light the dot. The gesture it was added for is gone: dismissal existed to stop `review` filling with rows it could never clear (§13 #54), and `review` holds only `pending_review` now. Not a soft delete, and this table has no `deleted_at` for it to be confused with |
| `auth_verdict` | `varchar(100)`, nullable | Our own MX's verdict on the sender, from the topmost `Authentication-Results` header only if its authserv-id is `mx.google.com` (`imap.auth_verdict`), e.g. `dmarc=pass dkim=pass spf=softfail`. Stamped per message by `_record_auth` after `_process_message`. **Measurement only** — no gate reads it until real auto-forwards have been seen to pass (item 26 in `backend/db/queries.sql`) |

**Retention** (`fn_purge_email_documents`, pg_cron `email-documents-purge` daily 03:50 UTC): `skipped` rows are deleted at 90 days; every other status except `pending_review` is scrubbed at 90 days (`review_payload`, `reviewed_by`, `reviewed_by_name`, `error_message` nulled, `attachment` → `scrubbed:<id>` because it is part of the unique key — screens read `shown_attachment()`) and deleted at 2 years. `pending_review` never expires: it was charged and only a human retires it, and it is capped at 50 per BU. A deliberate exception to "soft delete everywhere": this is a processing ledger, Carmen holds the JV. Safe for dedupe because 90 days ≫ `IMAP_HOLD_DAYS`. `job_runs` rows go at 90 days in the same job.

**Indexes:** `uq_email_documents_message` is unique on `(tenant_id, message_id, attachment)`.
**This index is the dedupe.** It is not a constraint that happens to also prevent duplicates.
`ix_email_documents_tenant_created` is on `(tenant_id, created_at desc)`, for the per-BU
document-history read. `ix_email_documents_pending` is partial, `(tenant_id, created_at)
WHERE status = 'pending_review'`, because the queue screen and the 50-document backlog cap
both ask only that question. The partial index stays small however long the ledger gets.

The backlog cap writes **no row at all**. Past 50 pending, the mail is handed back unread
by the same `_HOLD` path that runs out of credits, so nothing is charged and the message
replays on the poll after someone clears the queue. There is no `reason_code` for it
because there is no ledger row to carry one.

`bank_code` and `doc_no` are deliberately recorded on failed rows too. Several BUs failing
on the same issuer at once is the only early warning that a bank changed its report format,
and that pattern is invisible if a failed row forgets which bank it came from.

### Why `email_documents` is its own table

From the migration header (`20260803000000_email_automation.sql`):

> `ocr_tasks` / `credit_cards` are both created **after** a document credit is charged, so
> a mail that fails earlier (wrong PDF password, no attachment, unknown tag) leaves no
> trace anywhere — and the next poll would pick it up again forever. This table is the
> "we have seen this message" ledger, keyed on the RFC-822 Message-ID.

Concretely, `unsupported_attachment`, `sender_not_allowed`, `no_rule_match`,
`unreadable_document` and `wrong_pdf_password` all happen *before* `consume_document()`. If
the only record of a message were `ocr_tasks`, none of those five outcomes would ever be
written down, and the same doomed attachment would be re-fetched and re-rejected on every
poll indefinitely.

The migration header named `unsupported_attachment`, but the code did not raise it
until 2026-08-18. A mail whose every attachment was refused (an `.xlsx`, a `.rar`, a `.zip`
of CSVs) left `_process_message` on the same line as a mail carrying no file at all, so
nothing was written anywhere. A message that names **no file at all** is still a free silent
skip, because a bank's "your statement is ready" notice must not fill the ledger.

## Relationships

```
tenants ──1:1── email_ingest_settings
tenants ──1:N── email_documents
email_documents ──0:1── ocr_tasks ──0:1── credit_cards
                                              │
                                    submitted_at stamped by
                                    _mark_submitted() after posting
```

`email_documents.task_id` is only set once extraction has run. A pre-charge `skipped` row
has `task_id = null`. A posted row also touches `llm_usage_logs` (the extraction
call), `credit_ledger` (the charge, and any refund), and one `job_runs` row per poll
(`job_name = "email-ingest"`), not per document.

## `reason_code` taxonomy

Everything else in this folder points back to this table. It was cross-checked against
every `_Skip` raised in `email_automation/pipeline.py` and the `except` clauses at the foot of
its `_run_document()`.

| `reason_code` | Raised from | Charged first? | Refunded? | Final `status` |
|---|---|---|---|---|
| `unsupported_attachment` | `_attachments()` refused every named part — wrong extension, an empty part, or a `.zip` holding nothing readable | No | — | `skipped` |
| `ingest_paused` | The message arrived before `email_ingest_settings.enabled_at` — the BU had automation switched off and was keying those documents by hand. **Also** per attachment: `match_rules()` is empty but would match with every rule active, i.e. only a switched-off rule names the file (that bank is off) | No | — | `skipped` |
| `sender_not_allowed` | `sender_allowed()` fails | No | — | `skipped` |
| `no_rule_match` | `match_rules()` returns empty, and no switched-off rule names the file either (hidden from the BU's queue) | No | — | `skipped` |
| `unreadable_document` | `_open_or_fail()` — bad magic bytes or corrupt PDF | No | — | `skipped` |
| `wrong_pdf_password` | `_open_or_fail()` — every password tried, none worked | No | — | `skipped` |
| `unreadable_document` | `create_task` / `extract_stateless` / `finalize_extraction` threw — **inside the refund boundary** | Yes | **Yes** — the only refund left in the pipeline | `failed` |
| `unreadable_document` | anything else unhandled — the generic `except` | Yes | No | `failed` |
| `duplicate_document` | `_already_pending()` — an identical document is already in the queue. Raises no notification: the queued copy is the one to act on (CA-102 M-027) | Yes | No | `failed` |
| `tax_id_mismatch` | `foreign_tax_id()` finds a conflict | Yes | No | **`pending_review`** |
| `duplicate_document` | `extracted.is_duplicate` | Yes | No | **`pending_review`** |
| `duplicate_document` | `_possibly_posted()` — a document this BU posted **on the same date** has a number that contains this one or is contained in it (a misread that added or dropped characters; F-7, 2026-09-25). "Possibly already posted to Carmen as `<number>`": not refused, because nothing proves they are the same statement, but never auto-posted | Yes | No | **`pending_review`** |
| `mapping_incomplete` | GL mapping still missing after the AI-fill attempt (auto-post only — with review on it parks with the gap named) | Yes | No | **`pending_review`** |
| `unreadable_document` | `build_jv_rows()` produces no postable amount | Yes | No | **`pending_review`** |
| `carmen_unauthorized` | No posting credential, or no Carmen host known for the BU | Yes | No | **`pending_review`** |
| `carmen_unauthorized` | `CarmenAPIError` 401/403 — also flags the credential via `mark_token_unverified` | Yes | No | **`pending_review`** |
| `carmen_rejected` | `post_gljv()` returns a non-zero `Code` | Yes | No | **`pending_review`** |
| `carmen_rejected` | `CarmenAPIError` — transport/network failure. The message carries *check whether the JV posted before approving* | Yes | No | **`pending_review`** |
| `rejected_by_reviewer` | A human rejected it in the queue; the optional free-text reason lands in `error_message` | Yes | **No** — the vision call ran, and that is what the credit paid for | `rejected` |
| *(none)* | Full pipeline completes | Yes | — | `posted` |

The rule, stated once: **the charge follows the vision call, not the outcome.** A pre-charge
exit is the customer's own configuration answering "not this file", and it is filed `skipped`.
Once `finalize_extraction` has returned, the model has run and been billed to us, so the
document keeps its charge no matter what happens next. A duplicate, a foreign tax ID, an
unmappable account and a Carmen refusal are all decisions taken *about a document we
successfully read*, not failures to read it.

**How the six `skipped` reasons reach a reader (2026-09-04, §18).** The charge is a billing
fact, and the queue no longer sorts on it. **Volume** decides:

- `no_rule_match` and `unreadable_document` fire per *attachment* on mail that was
  legitimately this BU's, such as the signature logo or the summary PDF inside every bank zip. They made up 97 of
  one dev BU's 140 rows. They are in no status chip. `today` and `all` list them, and that is
  where a too-narrow filename pattern is diagnosed. `NOTIFIABLE_SKIPS`
  already made the same call for the bell.
- `wrong_pdf_password`, `sender_not_allowed`, `unsupported_attachment` and `ingest_paused`
  are ordinary rows under `Not posted`, one per attachment, carrying `Open settings` where
  a setting clears them. Folding them into one row per reason was built and
  removed twice (see §18 #85).

`unreadable_document` is suppressed **only** where `status = 'skipped'`. The same code on a
`failed` row was written by the generic handler or inside the refund boundary. That is a
crash, and it stays a red row on `Not posted`.

**Its corollary, added 2026-09-03: a document we charged for stays reviewable.** Every
`pending_review` in the table above used to be `failed`. That threw away a reading the
customer had paid for and left re-scanning the same file by hand as the only recovery. Now the
reading is kept, the reason is recorded on the row, and the document lands in the queue,
where a person can clear it. `_park_or_finish()` in
`pipeline.py` is the whole of that rule.

Three post-extraction cases stay terminal, each for its own reason:

- The **generic `except`** stays terminal because it can fire *after* `post_gljv` returned zero
  (`_mark_submitted` and `_post_input_tax` both run past that point), and an Approve button
  on a JV already in Carmen's books invites a double post.
- The **refund boundary** stays terminal because the money went back and there is no reading to park.
  `_charge_and_extract()` only ever returns the reading, so that is true by construction.
- **`_already_pending`** stays terminal because the reviewable copy is already in the queue, and parking a
  second would put two identical rows in front of the reviewer. This is the only `_Skip`
  raised with `reviewable=False`.

The single exception is the **refund boundary**, `_charge_and_extract()`: the `try` wrapping
`create_task` + `extract_stateless` + `finalize_extraction`. Everything in it can fail
without the model ever running, for example a dead pool connection or an OpenRouter socket that never
opened. That is our failure to deliver, so the credit goes back. `_Skip` therefore
carries no refund flag at all. If you want one, the case belongs inside
that boundary instead.

This deliberately matches the wizard, which has always charged for a duplicate.
`finalize_extraction` sets an `is_duplicate` flag rather than raising, so the wizard user
pays for the read and sees the warning. Ingest used to refund the same event, so the
two pipelines disagreed about what a document costs.

**Published but not currently raised.** `../CARMEN_INTEGRATION.md §3.3` lists
`out_of_credits`, `bank_not_identified` and `unbalanced_jv` alongside the codes above as the
full contract vocabulary. None of the three appears in the current pipeline. Running out of
credits fails earlier, inside `consume_document()`, before a `_Skip` with a `reason_code` is
even constructed. A bank identification failure degrades to the generic prompt and does not
stop the run. `build_jv_rows()` produces either a balanced set of rows or none at all, and none is
`unreadable_document`. Treat those three codes as reserved for future use. A
caller does not need to handle them today.

## Migration lineage

The table lists migrations in order, with the reason for each. It is also the fastest way to understand
how the design changed (full narrative in [06-decision-log.md](06-decision-log.md)):

| Migration | What it did |
|---|---|
| `20260803000000_email_automation.sql` | Both tables created |
| `20260804000000_email_carmen_token.sql` | Per-BU Carmen posting credential: `carmen_uri`, `carmen_token_fp`, `carmen_token_verified_at` |
| `20260804010000_credit_cards_submitted_unique.sql` | Partial unique `(tenant_id, bank_code, doc_no) WHERE submitted_at IS NOT NULL` on `credit_cards` — added after the same report, forwarded both automatically and by hand, posted two JVs (found 2026-08-04, docs `RE2026-05269`, JVs 966/967) |
| `20260805000000_email_drop_ingest_tag.sql` | **Dropped** `ingest_tag` — routed on tax ID alone instead (premise: a manual forward "carries no trace of the original recipient" — later found false) |
| `20260805010000_banks_tax_invoice_identity.sql` | `banks.legal_name` / `.tax_id` / `.address` — the issuer identity the input-tax (ACTX) record needs, previously only available to the wizard's frontend constant |
| `20260806000000_email_ingest_tag.sql` | **Re-added** `ingest_tag`, nullable, with a partial unique index; tax ID demoted to a second factor. The reversal that matters most — see decision log |
| `20260807000000_email_gmail_confirm_code.sql` | `gmail_confirm_code`, `gmail_confirm_at` |
| `20260807010000_email_owner_emails.sql` | `owner_emails` — the optional sender allow-list |
| `20260807020000_email_gmail_auto_confirm.sql` | `gmail_confirmed_at` — the real completion signal, once it was found Google no longer prints a code |
| `20260829000000_email_review_queue.sql` | Human-in-the-loop: `review_payload`, `reviewed_by`, `reviewed_at`, the partial pending index, and `auto_post` on the settings table |
| `20260829010000_email_review_reviewer_name.sql` | `reviewed_by_name` — added a day later, as its own migration, because `20260829000000` had already been applied |
| `20260923000000_email_documents_retention.sql` | `fn_purge_email_documents` + its daily schedule (scrub 90 d, delete 2 y, `skipped` at 90 d, `job_runs` at 90 d), and `auth_verdict` for measuring DMARC before any gate uses it |
| `20260925000000_email_documents_posting_claim.sql` | `posting_started_at` — the expiring approve/reject claim that stops two reviewers posting one document twice |

## Deliberately not stored

Attachment bytes and message bodies are not stored, beyond the ephemeral in-memory read needed to find a
Gmail confirmation link. This is consistent with the wider "no file storage,
extract-and-display" pattern documented in the root `CLAUDE.md` (*Key Design Decisions* →
**No file storage**).

Line items are the one exception, and a narrow one. `review_payload` holds the extracted
document, line items included, **while it is waiting for a human**, because there is
nothing else to show them and no second extraction to fall back on. The system clears it the
moment the document reaches a terminal state, so the steady state is still "no line items
stored". While it waits it is encrypted at rest (decision #49), so a database reader sees a token, not the document. That is why a resolved row in the queue shows the JV it became and not an
amount. The amount is gone, and rendering `0.00` would show a wrong number instead
of a missing one.
