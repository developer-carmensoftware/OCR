# API Reference

There are two routers with two auth models. Keep them apart.

`backend/app/routers/email_automation/settings_api.py` (prefix `/api/v1/carmen`, tag `Email Automation`)
answers **Carmen's server**, authenticated by replaying the customer's own Carmen token.
Seven routes are the Settings/notifications API that Carmen calls. Six of them are also documented, in Thai, for
Carmen's own developers in [`../CARMEN_API_SPEC.md`](../CARMEN_API_SPEC.md). The two ingest
routes are cron-only and appear in no other document.

`backend/app/routers/email_automation/review.py` (prefix `/api/v1/email`, tag `Email Review`) answers
**our own frontend** at `#/CreditCardOCR`. The user already holds a session JWT there, so the router
uses `get_current_session` like every other tenant-facing route in the app. The
human-in-the-loop queue reads and writes through it. See
[07-human-in-the-loop.md](07-human-in-the-loop.md).

## Endpoints

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/api/v1/carmen/bank-codes` | Caller (see below) | Valid `bank_code` values for a rule — not tenant-scoped |
| GET | `/api/v1/carmen/settings?uri=&bu=` | Caller | Read a BU's current settings |
| PUT | `/api/v1/carmen/settings` | Caller | Replace a BU's settings wholesale |
| PUT | `/api/v1/carmen/settings/token` | Caller | Store the Carmen posting credential (its own endpoint, not part of a settings edit). With `from_link: true` (the settings page offering the token Carmen's menu link carried) it replaces the stored one only if that one no longer works; without it, it replaces outright (decision-log #45) |
| GET | `/api/v1/carmen/settings/token?uri=&bu=` | Caller | Credential status — never the value |
| DELETE | `/api/v1/carmen/settings/token?uri=&bu=` | Caller | Drop our copy (does **not** revoke it on Carmen's side) |
| GET | `/api/v1/carmen/notifications?uri=&bu=&since=` | Caller | `{"has_notification": bool}` — a badge, not a feed. **Interim poll substitute** for the unbuilt webhook (`../CARMEN_INTEGRATION.md §3.2`) |
| POST | `/api/v1/carmen/email-ingest/run?limit=1..100` | `require_maintenance_auth` | Run one mailbox poll |
| POST | `/api/v1/carmen/email-ingest/confirmations` | `require_maintenance_auth` | Follow any Gmail forwarding-confirmation link in the mailbox. The `email-confirm` cron runs it every minute |
| POST | `/api/v1/carmen/email-ingest/purge?dry_run=` | `require_maintenance_auth` | Move mail older than `IMAP_HOLD_DAYS` (14) to the Trash. The `email-mailbox-purge` cron runs it daily; `dry_run` only counts |
| POST | `/api/v1/carmen/email-ingest/health` | `require_maintenance_auth` | Re-verify every enabled BU's stored credential |

### The review queue (`/api/v1/email`, session JWT)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/email/documents?tab=&limit=&offset=` | `Page[ReviewDocument]` for this BU, newest first |
| GET | `/api/v1/email/documents/{id}` | One document plus the `review_payload` the screen edits |
| GET | `/api/v1/email/status` | Which of the queue's four states to paint, plus a count per tab |
| POST | `/api/v1/email/documents/{id}/approve` | Post what the reviewer checked → `{jv_no, tax_note}` |
| POST | `/api/v1/email/documents/{id}/reject` | Terminal, optional reason → `204` |

> `auto_post` is **read** here (`GET /email/status`) and written nowhere in this app. It is
> one field of the BU's settings, and `PUT /api/v1/carmen/settings` is its only writer,
> behind the settings screen `#/CreditCardOCR/email-settings` (decision-log #34). The `PUT /api/v1/email/settings/auto-post` that used to sit
> in this table was deleted on 2026-09-08. With two writers for one boolean, an unrelated
> settings save could turn review back on behind the customer's back
> ([CARMEN_INTEGRATION.md §2.7](../CARMEN_INTEGRATION.md)).

`tab` is one of `review` · `posted` · `problem` · `skipped`. It names a group of ledger
statuses, not one status. `problem` is `failed` + `rejected` (they differ in who decided,
which the row shows, but not in what is owed). `skipped` absorbs `received`, so a row
stuck mid-flight is still findable. An unknown value falls back to `review`.

> ⚠️ **`GET /email/documents` is not what the screen reads.** It is the older, email-only
> list, and its four `TABS` are not the chips. The queue has used the activity table below
> since 2026-08-31, and the browser deliberately ignores `/email/status`'s per-tab `counts`
> (`emailReview.ts`). Nothing has been deleted, because approve and reject still live on
> this router. The vocabulary below is the live one.

### The activity table (`/api/v1/credit-card`, session JWT)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/credit-card/activity?filter=&limit=&offset=` | `ActivityPage` — email documents **and** manual scans, newest first, plus `counts` per filter |
| POST | `/api/v1/credit-card/activity/{card_id}/input-tax` | File the ACTX a posted card still owes (`input_tax_owed`), manual or email (decision #48), from the sums stamped with its JV and the caller's own Carmen token. Optional body `LateInputTaxIn`: `vendor_name`, `tax_id`, `profile_code`, `branch_no`, `period` ("YYYY-MM", one of the GET's `periods`). 204 / 404 / 409 nothing left to file / 400 with the reason (incl. a period outside the claim window, or the window closed) / 422 malformed period |
| POST | `/api/v1/credit-card/activity/{card_id}/input-tax/keyed` | "Keyed in Carmen already": settles it with no Carmen call (`input_tax_keyed`, `input_tax_by`). Still allowed after the claim window closes. 204 / 404 / 409 as above |
| GET | `/api/v1/credit-card/activity/{card_id}/input-tax` | `{owed}` alone when nothing is owed — the manual wizard asks before it offers a posted draft back. When owed, also the late dialog's prefill: `doc_no`, `doc_date`, `bank_code`, `branch_no`, `commis_amt`, `tax_amt`, the bank's registered `vendor_name`/`tax_id`, `periods` (oldest = default) and `expired`. 404 for a deleted or another BU's card. `card_id` is on every activity row that has a card; an email row's own `id` is its ledger row |

This table is what `#/CreditCardOCR` actually lists. It is a wider question than
`GET /email/documents`, which still exists and is still email-only. Each row carries
`source: email|manual`. A manual row is a `credit_cards` entry with `submitted_at IS NOT
NULL` and no `email_documents` row pointing at its task. Email ingest writes both, so
without that anti-join one forwarded statement is listed under each source.

**`filter` is `all` · `today` · `review` · `success` · `unposted`**. An unknown value falls back to
`all`. Two are chips on screen, `review` and `all`. The All chip's dropdown narrows
the log to `today`, `success` or `unposted` (§24). They are **not** a grouping of statuses.
`_chip_expr()` in `services/credit_card/activity.py` is the single definition, as a SQL `CASE` the
list filters on and the counts group by:

| filter | what is in it |
|---|---|
| `today` | every row since midnight ICT, whatever became of it. Cuts across the others, which is why it is left out of `counts["all"]` |
| `review` | a document waiting for somebody's decision: `pending_review`, and nothing else (§18 #82). The only chip with a number on screen |
| `success` | `posted`. Manual scans land here too — they are only listed once posted |
| `unposted` | **it did not become a JV**: rejections, charged failures, a `received` row the pipeline never finished, and the pre-charge refusals a person can clear from settings — all of them as ordinary rows, one per attachment |
| `all` | no predicate at all — the module's log, and the only view holding the bucket below |

One more **bucket has no filter of its own**. Volume fills it, not the
charge (§18 #83). It cannot be passed as `filter`, appears in `counts`, and is listed in
place under `today` and `all`:

| bucket | what is in it |
|---|---|
| `noise` | `status = 'skipped'` **and** `reason_code = 'unreadable_document'` — fires per *attachment* on legitimate mail. The status test is load-bearing: the same code on a `failed` row is a crash inside the refund boundary |

The **four ledger buckets** partition the ledger. Each row is in exactly one, so `counts["all"]` is a
true total and not a sum of overlapping piles.

**No dot** (§24). `attention`, `unseen` and `POST /activity/seen` are gone, and
`email_queue_seen` went with them (migration `20261028000000`).

**No dismissal** (§18 #86). `dismissed_at` survives as a column that nothing reads or writes any
more. Both `POST /activity/{id}/dismiss` and the per-cause `POST /activity/dismiss` are gone.
A row under `Not posted` accumulates there like every failure and rejection beside it.

See [`07-human-in-the-loop.md §9`](07-human-in-the-loop.md) for the table, §12 for the chips
and the dot, §13 for the re-key on who can act, §14 for the charge split and `all`'s return,
§18 for the noise arm and the narrowed `review`, §24 for the two chips.

**`auto_post` is a field of `PUT /api/v1/carmen/settings` and has no route of its own**
(§21 #98, 2026-09-08). It used to have one, on the reasoning that the settings endpoint is a
full replace, so flipping the switch through it would rewrite the BU's rules and PDF
passwords. That is true, and the answer was to send them back unchanged, which the
settings screen does anyway. The separate route actually bought a **second writer**,
and that let an ordinary settings save reset the switch. The field now merges on
omit, so a caller that does not send it changes nothing.

## Auth model

Two callers are accepted (`_caller()`, `routers/email_automation/settings_api.py`):

1. **`Bearer <admin JWT>`** is our own operator path, for fixing a customer's settings
   without asking them for a token. The router decodes it with `decode_admin_principal`
   (`admin/deps.py`) and applies the same two checks as every other admin surface:
   - The principal must carry **`configs:write`**, on the reads too. It is deliberately not
     `configs:read`, because the seeded `viewer` role holds every `*:read` permission and
     a GET here returns the BU's `ingest_address`, which *is* the capability to post a
     document into that BU's Carmen books (`_fresh_tag`, "guessable is a bypass").
   - `tenant_scope` is enforced in `_resolve()`. A scoped operator may act on that tenant
     and no other. `tenant_scope == ""` is global, unchanged.

   A signed token on its own authorises nothing. This path proves nothing against Carmen,
   because there is no customer token to prove, so the permission and the scope *are* its boundary.
2. **Anything else is taken verbatim as a Carmen token.** It has the same
   `Authorization: <token>` shape as every other call in Carmen's world, with an optional
   `CarmenToken ` prefix stripped for compatibility. There is no API key. The token *is*
   the credential, and the router proves it by calling the customer's own Carmen
   (`_resolve()` → `_validate_token()`), not by checking a signature we hold.

`uri` + `bu` in the request body or query are not a claim checked against a scope.
They are what the token is proven *against*. A valid token for host X can manage any BU
under X, because one host is always one corporate group. See
[02-architecture.md, Diagram 3](02-architecture.md#diagram-3--settings-api-auth-proof-not-assertion)
for the full sequence.

### Abuse guards on the unauthenticated probe surface

A request with an invalid token still costs a DB read, a DNS lookup and an outbound HTTP
call before it's known to be junk. Three layers keep that cheap (`routers/email_automation/settings_api.py`):

1. `_token_is_plausible()`. A Carmen token is `<hash>|<user_uuid>`. Requiring the `|`
   separator and a length ≤ 512 drops random junk with no I/O.
2. `_settings_limiter` (20 calls/60s per IP) then `_probe_ceiling` (300 calls/60s global).
   A per-IP limit alone fails against distributed traffic. The global ceiling also stops
   this endpoint being used to flood a customer's own Carmen.
3. A 30-second negative cache of rejected `(token, origin)` pairs. **Successes are never
   cached.** A stale "yes" would be a security hole, because the token could be revoked a minute
   later. A stale "no" costs nothing, because a real user re-authenticates and gets a
   different token.

None of this stops a volumetric DDoS, which belongs at the network edge. It stops a small
amount of junk traffic from costing a large amount of work.

## Status codes

| Status | When | Client should |
|---|---|---|
| `401` | Header missing/malformed, or Carmen rejected the token | Re-login to Carmen — do not retry |
| `502` | We could not reach that Carmen at all | Transient — retry |
| `429` | Rate limit exceeded | Back off |
| `400` | Unknown `(host, bu)` — that BU has never signed into the OCR app, or `uri` names a host with no tenant | Fix the request; not retryable as-is |
| `409` | Tax ID already registered to a different BU. `errors[]` names the field (`tax_id_taken`) | Surface to the user — usually a copy-paste mistake |
| `409` `code: settings_changed` | Someone saved after the caller's copy was read (`version`, below). Nothing was saved | Read again, then redo the change |
| `422` | Per-field validation failure | Render `errors[]` inline |

`401` and `502` are deliberately distinct. `401` means the user's Carmen session expired.
`502` means their own Carmen server is unreachable. Showing one for the other blames the
user's login for a problem that isn't theirs.

## `422` error shape

```jsonc
{
  "detail": "Tax ID checksum does not match",   // first message — fallback for clients that don't read errors[]
  "errors": [
    { "field": "tax_ids[0]", "code": "invalid_checksum", "message": "Tax ID must be 13 digits with a valid check digit" }
  ]
}
```

Validation codes, all raised from `save_settings()` (`email_automation/ingest_settings.py`) /
`set_token()` (`email_automation/credential.py`):

| Code | Field | Meaning |
|---|---|---|
| `invalid_email` | `owner_emails[i]` | Doesn't look like an address |
| `invalid_checksum` | `tax_ids[i]` | Not 13 digits with a valid Thai check digit |
| `reserved_tax_id` | `tax_ids[i]` | That number belongs to a bank, not a customer |
| `required` | `rules[i].filename_patterns`, `rules[i].merchant_id` or `tax_ids` | Missing something that's mandatory — patterns on every rule but KBANK's, a merchant on a settlement rule |
| `invalid` | `rules[i].doc_type`, `rules[i].merchant_id` | An unknown document type; a merchant ID of fewer than 6 digits |
| `no_settlement_layout` | `rules[i].doc_type` | `ar_reconcile` on a bank with no settlement-report layout, or on a rule with no bank |
| `unsupported_bank` | `rules[i].bank_code` | Not in the active `banks` table |
| `duplicate_bank` | `rules[i].bank_code` | Two rules name the same bank (or two `null`/"Other" rules) |
| `not_entitled` | `enabled` | Switching on without an active monthly package. A BU already on whose package lapsed can still save |
| `tax_id_taken` | `tax_ids[i]` | Registered to another BU. Arrives on a `409`, not a `422` |
| `token_rejected` | `token` | Carmen itself returned non-200 for this token |
| `invalid_uri` | `carmen_uri` | The **stored** origin failed the SSRF check — not something the caller can fix by resending `uri` differently |

## `PUT /settings` — full-replace semantics

The payload replaces the BU's rule list wholesale. **Send the complete current list, not
a delta.** A rule's `pdf_password` field is the one exception to "whatever you send is what
gets stored". Omit it to keep the existing password, send `""` to clear it, or send a value to
set it (`_merge_rule()`, `email_automation/ingest_settings.py`).

**`version` guards against a stale copy** (decision-log #64). `GET` returns it, and a `PUT`
that sends it back is refused with `409 settings_changed` when someone has saved since. Our
screen always sends it. A caller that leaves it out gets no check.

**A save is judged against the stored row.** A rule sent back as it is stored is not
validated again, and a lapsed package refuses only the off→on switch (`_is_stored_rule()`,
`save_settings()`).

The ingest tag is allocated inside this call and only here, the first time `enabled` is
set `true` for a BU that doesn't already have one (`save_settings()`). It is never
reissued afterward, including across disable → re-enable or a lapsed package.

## `PUT /settings/token`

`uri` here is an identity input only. The router uses it to look up the tenant by `(host, bu)` and then
discards it. The origin the token is verified against, and later posts to, is always rebuilt
from `tenants.host` (`_safe_carmen_uri()`) and never taken from the payload. A caller can
therefore never verify against one Carmen and have JVs posted to another. The token is checked with a
live `GET /Carmen.API/api/interface/department` call **before** anything is written. A
rejected token leaves the database untouched.

```jsonc
// Response — everything safe to show, never the secret
{
  "configured": true,
  "fingerprint": "9c1f3a2b",
  "carmen_uri": "https://hotelgroup.carmenwork.com",
  "verified_at": "2026-08-04T03:15:00Z"
}
```

`DELETE` removes only our copy. Carmen must revoke the credential on its own side, because a
credential we deleted is still live everywhere else.

## `GET /settings` response shape

```jsonc
{
  "host": "hotelgroup.carmenwork.com",
  "bu": "hq",
  "version": "2026-12-29T08:15:00+00:00",   // opaque; null = never saved
  "enabled": true,
  "entitled": true,
  "ingest_address": "AIAGENT+a1b2c3d4@carmensoftware.com",   // null until a tag is issued
  "tax_ids": ["0105536000127"],
  "rules": [ { "bank_code": "KTC", "bank_sender_email": "no-reply@ktc.co.th",
               "filename_patterns": ["MDR", "Commission"], "has_password": true, "is_active": true,
               "doc_type": "fee_invoice", "merchant_id": null },
             // KBANK names its files by doc_type: E-TAX_INVOICE_CARD_* off, SUM_<merchant_id> on
             { "bank_code": "KBANK", "bank_sender_email": null, "filename_patterns": [],
               "has_password": false, "is_active": true,
               "doc_type": "ar_reconcile", "merchant_id": "451005282039001" } ],
  "gmail_confirmed_at": null,
  "gmail_confirm": null,
  "status": {
    "documents_total": 128,
    "last_received_at": "2026-07-30T09:12:00Z",
    "ready": true,
    "blockers": []   // possible values: not_configured, no_tax_id, no_rule, disabled, not_entitled
  }
}
```

`status.ready` is `false` if any blocker is present. `not_configured` only appears when no
row exists yet for the BU at all.

## `POST /email-ingest/run`

```http
POST /api/v1/carmen/email-ingest/run?limit=20
Authorization: Bearer <INTERNAL_JOB_TOKEN>
```

Runs one poll synchronously and returns the summary. See
[02-architecture.md, Diagram 5](02-architecture.md#diagram-5--one-poll). `limit` bounds
messages fetched this poll (1–100; default is `IMAP_BATCH_SIZE`). When `IMAP_HOST` is empty, it returns
`{"status": "disabled", "reason": "IMAP not configured"}` without
touching a mailbox.

```jsonc
{ "messages": 4, "posted": 2, "pending_review": 1, "failed": 1, "skipped": 1, "unrouted": 0 }
```

`pending_review` counts documents parked for a human this poll. On a BU with `auto_post`
off (the default), `posted` stays `0` and `pending_review` is the number that moves. With it on, both
move. `auto_post` posts only what `_review_flags()` had nothing to say about, so a flagged
document lands in `pending_review`, not in `posted`.

## `POST /email-ingest/health`

Re-proves every `enabled=true` BU's stored Carmen credential with the same
`GET /department` call that `verify_token()` uses at write time. Carmen tokens don't expire, so
this call is the only substitute for expiry. Without it, the first symptom of a revoked credential
is a real document failing to post. On failure it clears `carmen_token_verified_at` and keeps
the token, because a transient Carmen outage looks identical to a revocation.

```jsonc
{ "checked": 12, "ok": 11, "failed": 1 }
```

## `POST /documents/{id}/approve`

```jsonc
// request — what was on the reviewer's screen, not a request to rebuild it
{
  "extracted": { "doc_no": "INV-001", "doc_date": "15/01/2026", "details": [ /* … */ ] },
  "rows": [ /* the JV rows the screen displayed */ ],
  "post_input_tax": true
}
// response
{ "jv_no": "JV-9001", "tax_note": null }
```

The client sends `rows`, and the server does not rebuild them. The screen derives them against the live
accounting config, so rebuilding would risk posting something other than what the person
approved. The call is synchronous on purpose. Carmen rejects JVs for reasons only a human can fix, and
telling the reviewer ten minutes later in a notification wastes the fact that they are sitting
right there.

| Status | When | What the row does |
|---|---|---|
| `200` | Posted | `posted`, `review_payload` cleared, `jv_no` stamped |
| `200` + `tax_note` | JV posted, input-tax record did not | Still `posted` — the VAT is a separate errand, not a failure. The card is stamped owed, so the row offers to file it late or mark it keyed (decision #48); same for `post_input_tax: false` |
| `400` | Carmen declined (`Code != 0`) — closed period, unknown dept | **Stays `pending_review`.** The message is Carmen's own; it is fixable on the screen |
| `409` | Someone else in the BU approved or rejected it first | Gone from the queue |
| `503` | Carmen unreachable | Stays `pending_review`. *Check whether the JV posted before approving again* |

Both `/email-ingest/*` routes share `require_maintenance_auth`
(`backend/app/routers/admin/deps.py`). They accept an admin JWT **or** `INTERNAL_JOB_TOKEN` via
constant-time compare, the same auth that every other pg_net cron callback in this codebase uses.
