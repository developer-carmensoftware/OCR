# Decision Log

ADR-style record of what was decided, why, what it cost, and — where relevant — what was
tried first and reverted. Sourced from migration headers, service docstrings, and the
changelog (2026-07-31 through 2026-08-11). Read this before proposing a design that looks
obviously better than the current one; several of the current choices are the *second*
attempt, and the first attempt's failure mode is recorded here so it doesn't get repeated.

## 1. Inbound transport is IMAP polling

**Decided:** 2026-07-31. **Not:** a webhook, not the Gmail API.

A shared mailbox is free storage that fits the project's no-file-storage rule (nothing is
ever written to disk — the mailbox holds the message, not us), needs no DNS change per
customer, and needs no OAuth consent flow per customer's mail provider. Revisit trigger:
Google Workspace's forwarding volume ceiling, if it's ever hit.

## 2. A poll loop behind an endpoint, not a worker process

pg_cron already calls FastAPI endpoints with the internal job token for every other
scheduled job in this codebase (`backend/app/routers/admin/maintenance.py` and friends).
One mailbox does not need a message broker or a long-running worker; `run_ingest()` is a
plain async function a cron-triggered HTTP call invokes.

## 3. One shared mailbox, one `+tag` subaddress per BU

Not one mailbox per tenant. A single mailbox is one thing to provision, monitor and secure;
Gmail/most providers support unlimited `+tag` subaddresses on one account for free, so this
costs nothing extra per BU while still giving each BU an address of its own.

## 4. Routing on the tag — reverted to tax-ID-only — reverted back

The single most expensive mistake in this feature's history, worth reading in full because
the reasoning that caused it looked sound at the time.

**v1 (2026-08-03):** route on the `+tag`.

**Reverted 2026-08-05** (`20260805000000_email_drop_ingest_tag.sql`): the premise was that
a `+tag` "only ever worked for auto-forwarded mail, because a manual forward comes from an
employee's own client, which rewrites the recipient." Routing moved to the tax ID printed
on the document instead — already required, already unique per BU.

**What that cost:** the tax ID is only readable by running the vision LLM. Every attachment
reaching a deliberately-public mailbox address was now extracted *before* anyone was known
to own it — unbounded spend with no attribution, and no `llm_usage_logs` row could even be
written for any of it (`llm_usage_logs.tenant_id` is `NOT NULL`, so a tenant-less call
couldn't be logged at all). One OCR-derived signal became the *only* thing standing between
a document and a company's general ledger.

**Restored 2026-08-06** (`20260806000000_email_ingest_tag.sql`), because the premise was
simply wrong: on a manual forward, the employee *types* the destination address — whichever
one Carmen's screen told them to send to. The recipient is rewritten, yes, but rewritten to
the tagged address, not stripped of it. The tag survives a manual forward exactly as it
survives an auto-forward; the entire cost was one longer address to copy. Tax ID was kept,
demoted to an independent second-factor check rather than the routing key — see #6.

## 5. Ingest tag: random 8-hex, never derived, never reissued

Not derived from `bu_code`, for three separate reasons that each independently rule it out:

- **Not unique.** Tenant identity is `(host, bu_code)`; two different customers each having
  a BU called `hq` is ordinary, and a unique index on a derived tag would reject the second
  customer outright.
- **Guessable is a bypass.** With the bare untagged address refused, the tag *is* the
  authorization to attribute mail to a BU. `hq` / `bkk01` / `head-office` is a short
  dictionary; 8 random hex characters is not.
- **Derived values drift.** `tenants` is upserted on `(host, bu)` at login, so a BU renamed
  on Carmen's side would silently change a derived address while the customer's mailbox
  rule still pointed at the old one.

Never reissued for the same reason across a different axis: the customer's own mail-forward
rule points at the tag, so a new one would make their documents vanish with no error
anywhere — including across disable → re-enable and a lapsed-then-renewed package.

## 6. Two signals, and disagreement parks the document rather than picking a winner

The envelope tag routes (who the mail is *addressed to*); the printed tax ID verifies (who
the *document* says it belongs to). They exist to be able to disagree — money in the wrong
company's ledger is the one failure unattended posting can't recover from, and no
envelope-level check alone can catch "an employee forwarded the wrong message to the right
tag." Positive evidence only: a document with **no** recognized tax ID still posts, since
some fee invoices never print the buyer's TIN and refusing those would break legitimate
documents to catch nothing.

## 7. Auth is the customer's own Carmen token — no API key

Replaced an earlier scoped-API-key design (changelog, 2026-08-04). Every customer runs
their own Carmen installation, so an API key model means one key per installation, handed
over out of band, stored in a secret manager, redone for every new customer — unbounded
manual work, forever. Reusing the token the logged-in user's own Carmen session already
holds means the 101st customer needs no action from anyone on either side. It also
eliminates a class of bug: `uri`/`bu` in the payload stop being a claim that needs checking
and become the thing the token is *proven against* — see
[02-architecture.md — Diagram 3](02-architecture.md#diagram-3--settings-api-auth-proof-not-assertion).

## 8. `host` → `uri`

**Breaking change, 2026-08-10.** The Settings API used to take a bare `host`; it now takes
the full origin `uri`, the same value Carmen already sends to `/auth/exchange`, and derives
the hostname from it. One spelling for Carmen to pass around instead of two.

## 9. Posting credential is per-BU, no expiry, verified at write and re-verified daily

A logged-in user's Carmen session token lives about 30 minutes; automatic posting happens
on a schedule with nobody logged in, so a session token can't be used. Carmen mints a
service token per BU instead, scoped to the BU rather than to a person (so it doesn't die
when an employee leaves, and doesn't put their name on documents they never saw), subject
to Carmen's own permission model. Since it has no expiry, this project supplies the
liveness check Carmen doesn't: verify before storing, daily health sweep after
(`POST /email-ingest/health`), clear (never delete) `verified_at` on failure so a transient
Carmen outage isn't mistaken for a permanent revocation.

## 10. Claim before charge

The atomic insert into `email_documents` on the `(tenant_id, message_id, attachment)`
unique index is the dedupe, checked before anything is opened or extracted. It replaced an
earlier pre-extraction full-table `_already_seen` scan that existed only because, under the
tax-ID-routing design (#4), the tenant wasn't known yet and the unique index couldn't be
used. Once the tag makes the tenant known up front, the index-backed claim became possible
and the scan was removed.

## 11. Missing GL mappings are AI-filled and persisted, not parked

A BU that never opened the GL-mapping page in the OCR wizard would otherwise have every
single document park at `mapping_incomplete` — silence, for a feature explicitly sold as
automatic. Instead, the same suggester the wizard itself uses is called against that BU's
own Carmen account and department master (respecting Carmen's `DefaultAccount`
restrictions), the result is used to post, and it's written back to the BU's stored
mapping. Only the *first* document of a given payment type is ever a guess; every
subsequent one is deterministic. `mapping_incomplete` still exists as the fallback for when
the suggester produces nothing usable or Carmen's master is unreachable — not as a door
that stays shut until the customer configures something by hand.

## 12. The input-tax record can never fail the JV

Two Carmen documents are posted per statement: the GL JV, then a separate input-tax
(ACTX) record. Deliberately posted in that order and deliberately unable to fail the first:
the JV is already in Carmen's books with no rollback available once posted, so a failed
input-tax post is recorded as a note on an otherwise `posted` row for a human to add by
hand — never turned into an exception that would mark a document Carmen has already
accepted as `failed`.

## 13. No retry of a failed document

*(`ponytail` note, `email_ingest_service.py:35`.)* Single pass; the ledger records the
reason and `attempts`. A retry sweep is deferred until real failure volume in production
demonstrates it's worth building, rather than speculatively adding queueing/backoff logic
for a failure rate nobody has measured yet.

## 14. Attachments within a poll are processed serially

*(`ponytail` note, `email_ingest_service.py:38`.)* One mailbox, no queue broker (#2) — a
full batch costs roughly `batch_size × (one vision call + two Carmen posts)`, which is what
sets the ≥10-minute poll-interval floor (see
[05-operations.md — Scheduling](05-operations.md#scheduling)). Documented as the first
thing to parallelize if daily-commission-bank volumes make the backlog visible in
`job_runs`.

## 15. Gmail's confirmation handshake is completed by following the link ourselves

The destination mailbox for Gmail's forwarding confirmation is the shared ingest mailbox,
which no customer can open — without automating this, the last step of an otherwise
self-service setup needed a support call. The original design assumed Google would print a
confirmation *code* to paste back into the customer's own Gmail screen; measured against
four real confirmation mails on 2026-08-07 (Thai personal Gmail, English Workspace), Google
prints no code anywhere, only a link. The `gmail_confirm_code` field and its extraction
logic are kept as a fallback in case Google reinstates it, but expect it `null` forever;
`auto_confirm_forwarding()` following the link is the mechanism that actually works,
verified end to end the same day against a forward that had never been confirmed.

## 16. `owner_emails` defaults to empty — accept any sender

A second, deliberately weaker admission layer over the envelope tag (headers a sender
*composes* rather than ones a mail server stamps, so anyone who already knows the tag can
also forge these). Left empty by default: a gate nobody explicitly asked for that silently
refuses real documents is a worse failure mode than no gate at all — "start broad, narrow
later," the same posture `filename_patterns` and `bank_sender_email` both take.

## 17. The charge follows the vision call, not the outcome (2026-08-24)

Until this date, six post-charge exits refunded the credit: `duplicate_document`,
`tax_id_mismatch`, `mapping_incomplete`, `unreadable_document` (no postable amounts), and
the two `carmen_rejected` cases for a missing credential or unknown host. Only a Carmen
decline or a transport failure kept the charge.

That split was hard to state in one sentence, and it disagreed with the wizard on the same
event. `finalize_extraction` sets an `is_duplicate` flag rather than raising, so the Credit
Card wizard has **always** charged for a duplicate — the identical document cost 1 credit
through one path and 0 through the other, which is not a distinction either pipeline could
justify to a customer.

The rule now: **once `finalize_extraction` returns, the document is charged.** The vision
call has been made and billed to us, and the customer has received the work. A duplicate, a
foreign tax ID, an unmappable account and a Carmen refusal are decisions taken *about a
document we successfully read* — not failures to read it.

Mechanically this became one **refund boundary** in `_run_document()`: the `try` wrapping
`create_task` + `extract_stateless` + `finalize_extraction`, now the only place in the
pipeline that calls `refund_document()`. `create_task` moved inside it (it had been outside,
relying on the outer handler). `_Skip` lost its `refund` parameter entirely — every raise
site was either pre-charge or post-extraction, so the flag had no live value left. Both
outer handlers stopped refunding; leaving it in the generic `except Exception` as well would
have handed back two credits for one document, since the boundary re-raises into it.

**The trade-off, accepted knowingly:** a BU that configures both auto-forward *and* manual
forward now pays twice for each report, where the second copy used to be refunded. §0.1 of
`../CARMEN_INTEGRATION.md` promises both arrival modes work, and they still do — but the
guidance is now to pick one. A redelivered copy of the *same* message stays free: the ledger
key `(tenant, message_id, attachment)` catches it before any charge. Only a genuinely
different email carrying the same document costs twice, which in practice means the
double-forward setup and little else.

## 18. An upstream 401 is not a rejection (2026-08-28)

Three documents of one BU were filed `carmen_rejected — "Carmen rejected the JV"`. Carmen
had not rejected anything: it answered **HTTP 401**, because that BU's stored posting token
had died between two polls (it posted JV 1011 at 09:21 UTC and was refused at 09:35).
Establishing that took a manual join of `email_documents` against `outbound_call_logs`,
which is the only place the status code survived.

The cause was one line in `carmen_service.post_gljv`: it returned `resp.json()` without ever
reading `resp.status_code`, so a 401's framework body (`{"Message": "Authorization has been
denied…"}`) arrived as an ordinary result carrying no `Code`, and the caller fell through to
its generic "rejected" text. `post_input_tax` had been fixed for exactly this in July; its
four siblings had not. `_json_or_raise` is now that rule, shared by every write call, and
`_fail` puts the status into the message so a reader sees `HTTP 401: …` rather than an
opaque body.

Three consequences worth stating, because each is a decision rather than a mechanical fix:

- **`carmen_unauthorized` is its own `reason_code`.** A dead credential and a bad JV are
  fixed by different people on different screens, and a dead credential fails *every*
  document of that BU until someone acts — a distinction the ledger has to be able to show.
  The two pre-post guards (no stored token, no known host) moved into the same bucket.
- **The first 401 clears `carmen_token_verified_at`** (`es.mark_token_unverified`), the same
  "unproven" signal `sweep_token_health` writes, so the settings screen stops claiming a
  credential verified days ago. `email-token-health` is also scheduled now
  (`20260828000000_email_token_health_cron.sql`) — it existed all along and had no caller,
  which is why burnt credits were the first report.
- **The charge still stands.** Extraction happened, so decision #17 applies unchanged: the
  document is charged whatever the posting layer says afterwards. Flagging the credential
  shortens the window; it does not stop a BU spending on mail that arrives before someone
  re-pastes the token. Halting a BU's run after an auth failure is a real improvement and a
  separate decision.

The wizard carried the same defect in a different shape: `routers/carmen.py` stamped
`submitted_at` whenever Carmen answered `Code >= 0`, so a *rejected* JV was recorded as
submitted and the retry was answered "already submitted to Carmen" — the duplicate guard
reporting a failure it had caused itself, over Carmen's actual complaint. It now stamps only
on `Code == 0`, Carmen's documented success contract.

Left alone deliberately: `hooks/ap-invoice/useAPSubmission.ts` treats only `Code < 0` as a
failure, where the credit-card wizard and the input-tax step both use `Code !== 0`. Unifying
that is a behaviour change on a working posting path and needs Carmen's contract for
`/invoice` confirmed first.

## 19. A human approves before anything posts (2026-08-28)

**Reverses the central choice of v2, and partially reinstates v1's.** Ingest posted straight
to Carmen with nobody in between. That is the right shape for a pipeline a BU already
trusts, and the wrong one for a BU switching it on for the first time — the first thing the
automation does on day one is write to their real ledger, and the only way to find out it
misread a figure is to find the JV afterwards.

A document now stops at `pending_review` between the gate ladder and `post_gljv`, and a
human approves it at `#/CreditCardOCR`. The switch back is per BU: `auto_post`, default
`false`, flipped once the queue has been getting it right. (It was first a gear on the queue;
since 2026-09-08 it is a field of the BU's settings, on `#/CreditCardOCR/email-settings` since #34.)

What this is **not** is a return to v1. The differences are the whole reason it could be
built in a week rather than being cherry-picked:

- **No new admin UI, no `email_flow_*` tables.** Four columns on `email_documents`, one on
  `email_ingest_settings`.
- **Review is the Credit Card module's landing page**, not a screen of its own. The wizard
  moved to `#/CreditCardOCR/manual`; the queue took `#/CreditCardOCR`, which is what
  Carmen's SSO deep-link opens.
- **The reviewer edits in the wizard's own components** — `HeaderCard`, `DetailTable`,
  `AccountingReview` — so there is one implementation of the arithmetic, not two.
- **The cost model does not move.** #17 is unchanged: the charge follows the vision call, so
  a parked document is already charged and rejecting it refunds nothing. Backpressure, not
  refunds, is what protects a BU that stops reading its queue — past 50 pending, mail is
  handed back unread and costs nothing.

The one thing v1 got right that this keeps: nothing reaches the customer's ledger that a
person has not looked at, until that person says otherwise.
## 21. A rule says which files are documents; the document says which bank (2026-09-03)

Reported as "several banks configured, everything comes out as KBANK". The rule's
`bank_code` was the verdict: it picked the extraction layout *and* was stored without ever
being checked against the page.

That gives a filename substring authority over the printed issuer. `filename_patterns` is a
case-insensitive `%pattern%` test and `.pdf` is a documented escape hatch, so **one** broad
rule is the sole match for every file the other rules' narrower patterns miss — and labels
all of them itself. Worse, it chose the prompt: a GHL invoice read with the KBANK layout
mismaps its columns and is instructed to answer `bank_name: "ธนาคารกสิกรไทย"`, which then
confirms the wrong bank to every later reader, the browser included.

**Inverted.** Extraction on the email path always uses the combined auto-detect prompt; the
document's own answer decides; the rule's bank survives only as the fallback for an issuer
nothing can read, and as the standing guess on rows that fail before extraction. Where the
two disagree, the reviewer is told which rule over-reached — that warning is the only place
a mis-scoped pattern is visible before it has posted a JV against the wrong vendor.

Two smaller things fell out of the same look:

- **The combined prompt identified the bank and never said so.** Every prompt now returns
  `bank_code`, and `detect_bank_code` takes it as tier 0. The reader looking at the page
  beats keyword-matching the two or three header fields it chose to fill in.
- **The `raw_text` detection tier could never fire** — no prompt has ever asked for
  `raw_text`. Two earlier diagnoses blamed it anyway. Deleted rather than fixed.

**What this does not change:** the per-BU uniqueness of `bank_code` across rules (still one
place to edit a bank's patterns and password), and the gate itself — an attachment matching
no rule is still `no_rule_match`, still free. A rule is a filter, not an identification.

**Prior verdicts this corrects.** 2026-08-28 and 2026-08-31 both closed this class as
customer configuration. Both were factually right and both left the same defect standing:
the configuration could not be got wrong safely.

## 22. A document we charged for stays reviewable (2026-09-03)

**Decision.** A refusal that happens *after* a successful extraction parks at
`pending_review` with its reason recorded, instead of finishing as `failed`. The reviewer
opens it, edits every field, and posts — or rejects it. Six causes move:
`tax_id_mismatch`, `duplicate_document`, `mapping_incomplete`, `carmen_unauthorized`,
`carmen_rejected`, and a document with no postable amount.

**Why.** #17 settled that the charge follows the vision call, not the outcome. The queue did
not honour the other half of that bargain: `_finish()` nulls `review_payload` on every
terminal transition, so the customer paid for a reading and then had it thrown away. The
only recovery was to re-scan the same file by hand and pay for it a second time. The refund
boundary's own comment had already named these as *"decisions taken about a document we
successfully read, not failures to read it"* — this is that sentence applied to the ledger.

Not a new principle: §10 #30 of `07-human-in-the-loop.md` did it for `mapping_incomplete`
alone on 2026-08-31, with the reason that generalises — *"it was terminal because nothing
could fix it in place; now something can."*

**What stays terminal, and why each.**

- The generic `except`. It can fire *after* `post_gljv` returned zero, because
  `_mark_submitted` and `_post_input_tax` both run past that point — offering Approve on a
  JV already in Carmen's books invites a double post.
- The refund boundary. The money went back, so there is no reading to keep. `extracted` is
  dropped there before the re-raise, making that true by construction rather than by
  tracing which handler the exception reaches.
- A second copy of something already in the queue (`_already_pending`). Its twin is there,
  editable and postable; parking this one recreates the two-identical-rows problem raising
  it prevented. The only `_Skip` carrying `reviewable=False`.

**The one risk taken.** A Carmen *transport* failure parks too, and `_mark_submitted` never
ran — so `has_submitted_doc` cannot catch a JV that landed as the socket died, and a
reviewer who approves without checking Carmen can post it twice. This is the risk the
approve path has taken since it shipped (its 503 says *"check whether the JV posted before
approving this document again"*); the difference is that there a human had just pressed the
button, and here a robot failed at 3am. The mitigation is that the same sentence now travels
on the row, which is where that reviewer will read it.

**What it costs.** `auto_post = true` stops meaning "post or destroy" — a BU with review
switched off can now accumulate a queue, and parked failures count toward
`REVIEW_BACKLOG_CAP`. A dead credential therefore fills the queue and stops ingestion. That
is the cap working: those 50 documents all become postable the moment the token is replaced,
so clearing them produces 50 JVs rather than being cleanup.

**Not a retry.** #13 stands: single pass, no sweep. Nothing is retried automatically. What
changed is that most of what was being filed as a failure was never one — it was a question,
and now a person can answer it.

## 23. Posted and Not posted mean charged; All is the log (2026-09-03)

**Decision.** The two chips that report outcomes now hold only documents this BU was charged
for. An attachment that never cost a credit — `status = 'skipped'`, which is every exit
upstream of `consume_document()` — is in neither, and is found under `All`, which is a chip
again. `Review` is unchanged and outranks the split: a cause somebody can still clear from
settings stays there whether or not it cost anything.

**Why.** #17 settled that the charge follows the vision call; #22 made the queue honour that
by keeping a charged document reviewable. This is the same rule facing the reader. `unposted`
was the `else_` arm of `_chip_expr`, so it collected everything that was neither posted nor
owed — on the dev database that is 61 rows of 154 where the customer's own filename rules
refused a signature logo. Reporting those as *"documents that did not post"* makes the phrase
mean nothing, and it is the same fault #25 found in the Actions column: a *billing* split
being read as a statement about the document.

**The mechanism is free.** `status` is already the charge marker — `_park_or_finish` writes
`status = "skipped" if charged is None else "failed"` — so the split is one more `CASE` arm,
no join and no new column. It gets exactly one row wrong: a crash inside the refund boundary
returns the credit and still finishes `failed`, so it shows under Not posted. Left there —
an infra failure deserves a reader's eye wherever it lands. `OCRTask.charged_docs` via
`task_id` is the per-row truth if it ever matters.

**Why `All` had to come back.** §12 #41 removed it because the three status chips held every
row between them, so there was nothing to escape from. Narrowing two of those three makes
that false — without the chip, the rows answering *"did my statement even arrive?"* would be
reachable from nowhere. It carries no count (a lifetime total cannot go down — #45) and no
dot (every row under it is already counted under a status chip, and `mark_chip_seen` stores
no mark for it, so the dot could never be put out).

**What it does not change.** `counts["all"]` is the same number. A stuck `received` row stays
under Not posted, deliberately: its charge is unknown, it did not post, and it is the one row
that says the pipeline stopped mid-document — #38's dot needs a chip to sit on. Dismiss is
unchanged as a gesture; where the row lands is now the charge, which in practice means it
leaves the status chips altogether and keeps its story under `All`.

Full reasoning and the alternatives in [`07-human-in-the-loop.md §14`](07-human-in-the-loop.md).

## 24. Auto-post posts what is ready to post (2026-09-04)

**Decision.** `auto_post` stops meaning *"post everything that passed the gate ladder"* and
starts meaning *"post the documents there was nothing to say about"*. The gate is
`_review_flags()` — the queue's own reason column — and an empty list is the whole test. A
reading with warnings, lines that do not reconcile, a GL rule the AI invented on the way
past, or a statement whose number could not be read all park for a human under **either**
setting.

The flag set gains one member, `doc_no_missing`, and the reason ladder the phrase to go
with it.

**Why.** The flags were computed, stored, and then only looked at if review happened to be
on. So the switch was an all-or-nothing bet: a BU either approved every document or accepted
that an uncertain reading would post to their ledger with the same silence as a clean one.
This is the gap noted on 2026-08-18 (*"warnings ถูกเมินตอน auto-post"*) and parked; #22
closed the other half of it by keeping a charged reading reviewable, and this closes the
half where the reading was never questioned at all.

**One predicate, deliberately.** The gate is the same function that paints the row's Message
column, whose empty case already read **"Ready to post"**. Two definitions of "worth a
human's eye" — one for the reader, one for the pipeline — is exactly the drift that would
let a document post behind the back of the person who would have been shown a reason for it.

**Why `doc_no_missing` is a flag and not a `_Skip`.** Both duplicate guards key on the
document number: `has_submitted_doc` and `_already_pending` answer `False` when there is
none. An unnumbered statement forwarded twice would post twice into real books with nothing
able to catch it — but a reviewer can perfectly well post one on purpose, so it blocks the
machine and not the human. That is what a flag is.

**Two gates stop being conditional.** `REVIEW_BACKLOG_CAP` and `_already_pending` both read
`not auto_post`, written when a BU with review off could not park anything. #51 ended that
and this makes parking routine there, so both were now holes on the main path: an auto-post
BU had no backpressure at all (a dead credential would charge for every document while its
queue filled), and a re-sent statement would park a second identical row.

**What it costs.** A BU running auto-post will see documents in its queue that used to post
silently — which is the point, and is also the only support conversation this creates: *"it
used to post everything"*. `mapping_incomplete` disappears as a `reason_code` on new rows;
a GL gap is now the `mapping_missing` flag, one path for both modes rather than two that can
drift on what the row says. The `mapping_incomplete` fix-link stays in `reviewReasons.ts`
for the rows that already carry it.

**What it does not change.** The refund rule (#17), what parks after a charge (#22), the
chips (#23), the backlog cap's value, approve, reject, and the switch itself — `auto_post`
is still per BU and still defaults `false`. (It was written by its own endpoint then; since
2026-09-08 only by `PUT /api/v1/carmen/settings`.)

Full reasoning in [`07-human-in-the-loop.md §15`](07-human-in-the-loop.md).

## 25. An AI-suggested GL rule becomes the BU's rule when a human approves it (2026-09-04)

**Decision.** Ingest stops writing what the suggester produced. It keeps the pairs on the
ledger row — `review_payload.suggested`, `{key: {dept, acc}}` — the review screen seeds its
pickers from them, and the `patchAccountingConfig` call that screen already makes before
posting is what saves them. `fill_missing_mappings` is no longer called from
`email_ingest_service`.

**Why.** The guess became the BU's own rule the instant it was made, so the *second*
document carrying that payment type found the rule already there: `unmapped_payment_types`
returned nothing, `mapping_guessed` was false, `_review_flags` was empty, and with
`auto_post` on it posted unattended on a mapping no human had read. KTC and SiamPay did
exactly that on 2026-09-04 — parked in run 1, posted as JV 1023 and 1026 in run 2 from the
identical documents. It contradicted the rule written in `unmapped_payment_types`' own
docstring (*"an LLM-guessed mapping must never post by itself"*, CARMEN_INTEGRATION §4):
the flag was riding on the document, and the *documents* are what differ.

**The claim it makes true.** "Reviewed once per payment type" — not once per whichever
document happened to arrive first. A person confirming is now the only thing that turns a
suggestion into a rule, and after they do, every later document of that type is clean and
auto-posts.

**What it costs.** One suggestion call per document that arrives before the reviewer gets
there, instead of one per payment type. That is a text-model call weighed against posting to
someone's books on a rule nobody read; `REVIEW_BACKLOG_CAP` still ends the queue.

**No second writer.** The alternative was a `mappings` field on `ApproveIn` and a
`fill_missing_mappings` call after `post_gljv` — correct on ordering (a rule confirmed by a
JV that actually went through) but a second writer of the same table on the same click, and
the two would drift on the additive-vs-overwrite question that already separates
`fill_missing_mappings` from `patch_config`. The screen was already writing these rules; it
now writes one more.

**What it does not change.** The suggester itself, when it runs, `mapping_guessed`,
`mapping_missing`, or the auto-post gate (#24). A clean document still never calls the
suggester and still posts by itself.

## 26. A 401 reading the GL master is a dead credential, not a missing mapping (2026-09-04)

**Decision.** `_suggest_missing_mappings` re-raises `CarmenAPIError` on 401/403 instead of
returning `{}`. Every other status stays swallowed.

**Why.** carmencloud's stored posting token was expired — `GET /accountCode` answered 401 —
and the catch turned that into an empty suggestion. Every key came back unmapped, the
document parked as `mapping_missing`, and the single symptom was one row telling the reader
to go and fix a mapping. `mark_token_unverified` never ran, so the bell said nothing and
`#/admin/email` showed a healthy credential.

Nothing new handles it: the `except CarmenAPIError` in `_run_document` already flags the
token and parks with `carmen_unauthorized` (#18), and would have caught the same 401 one
Carmen call later at post time. The re-raise just stops the earlier call from hiding it.

**Why not all statuses.** A 503 says nothing about the credential. Unverifying a token
because Carmen was down for a minute makes a BU re-paste a token that was fine.

## 27. A cause is a row of its own, and the noise is not a row at all (2026-09-04)

**Decision.** `review` narrows back to `pending_review` alone. The two reason codes that
fire per *attachment* on legitimate mail — `no_rule_match` and `unreadable_document` — leave
the status chips entirely and stay in `today` and `all`. Every other pre-charge refusal is an
**ordinary row under `Not posted`**: one per attachment, its own filename, its reason, and
`Open settings`, which is exactly what the same row already looks like under `All`. `review` narrows back to `pending_review` alone. `no_rule_match` and
`unreadable_document` — the two that fire per attachment on legitimate mail — leave the
status chips entirely and remain in `today` and `all`.

**Why.** #23 and its predecessors kept moving this pile between chips, sorting on who can
act and then on who paid. Neither axis separates the two things in it: *a setting that
stopped eleven attachments* and *a document that needs a decision*. So wherever they landed
they landed on the work chip — on the dev BU, 46 `no_rule_match` rows in front of the nine
statements waiting behind them.

**The fix turned out to be subtraction.** Two rounds went into folding the refusals into one
row per cause — first behind a disclosure, then with the filenames printed on the row — and
both came out again (*"ไม่อยากให้เป็น list ที่ซ่อนอยู่ใน dropdown"*, then *"เอาให้เหมือน skipped
ของ tab all ไปเลย"*). Correct both times: once the noise arm removes 97 of a BU's 140 rows,
what is left is a handful the table already knows how to draw, and a second row shape earns
nothing. The volume was the whole problem.

**The noise is a third thing.** 97 of one dev BU's 140 rows are `no_rule_match` +
`unreadable_document`: the signature logo, the summary PDF inside every bank zip. They grow
with *successful* traffic, which is exactly why `NOTIFIABLE_SKIPS` has always refused to
ring for them — *"a bell that cries every morning is a bell nobody reads on the morning it
matters."* The queue now says what the bell says. They are not hidden: `today` and `all`
still list them in place, and that is load-bearing, because a BU whose filename pattern is
too narrow finds its dropped statements there.

**The mechanism.** `_chip_expr()` swaps §14's charge arm for one keyed on the reason, gated
on `status = 'skipped'` — the same code on a `failed` row is a crash inside the refund
boundary, which is what the dot exists for. Everything the noise arm does not claim falls to
`unposted` and is listed there, so `total` covers it and the Pager stays honest. No
migration, no new column, one bucket fewer than the release began with.

**What it costs.** #23's release note said Posted and Not posted count only what you were
charged for, and Not posted now also carries the refusals. That sentence was solving the
*volume* — 61 logos reported as failures — and suppressing `no_rule_match` solves it at the
source; what is left under Not posted did not post, and the BU wants it. Dismissal is gone
entirely (#54's ✕, §16's dialog, and the per-cause endpoint built in this release): it
existed to stop `review` filling with rows it could never clear, and `review` no longer holds
them. `dismissed_at` stays for `_attention`, which is what keeps the migration's back-dated
pile quiet.

Full reasoning, and the seven decisions behind it:
[`07-human-in-the-loop.md` §18](07-human-in-the-loop.md).

## 20. Superseded designs, and where they live

- **`feat/email-flow`** — the v1 design: a human-approval review step before posting, its
  own admin UI, `email_flow_*` migrations. Deliberately never merged; kept only as
  historical reference for UX and endpoint shape. **Not cherry-pickable** — v2 removed the
  approval step and moved settings ownership to Carmen's own screen (moved back into this
  app by #34, on v2's API rather than v1's tables), and is a different
  architecture end to end, not a superset of v1. #18 above brings the *idea* back on v2's
  architecture; it does not bring back this branch's code, and that distinction is why it
  cost days instead of weeks.
- **`poc/email-commission-automation`** — the original proof-of-concept the whole feature
  grew from.

Neither branch has a remote; both exist locally only, for reference.

## 28. The KBANK settlement report posts one JV, not two (2026-09-18)

**Decided:** 2026-09-18, superseding FRD §6.1 as originally written (v1.1). See the v1.2
amendment for the customer-facing wording.

**Decision.** A KBANK settlement report (`KB1P554V2_SUM_<merchant id>_<date>.pdf`) now posts
a single, self-sufficient JV: `Cr.` one line per card scheme (the report's per-payment-type
rows), `Dr.` commission / input tax / bank account, read from the report's own
`TOTAL BY MERCHANT ID` row against the BU's *existing* credit-card GL mapping. The BU's
KBANK filename rule should point at this file instead of the fee invoice
(`E-TAX_INVOICE_CARD_*`); a guard also skips a fee-invoice attachment whose bank has this
mode enabled, so a rule left in place does not book the commission twice. No control
account, no second document, no PDF password.

**Why.** FRD v1.1 read the settlement report as a *reclassification* — `Dr.` a lump control
account, `Cr.` per scheme — meant to be cleared by a second JV built from the encrypted
`E-TAX_INVOICE_CARD_*` (`Cr.` that same control account, `Dr.` bank/commission/input tax).
That shape assumed the settlement report could not carry commission, VAT or net figures of
its own. Reading the report's actual text layer (PyMuPDF, no vision call needed — it is a
machine-generated PDF, not a scan) showed the assumption was wrong: the report's own anchor
row prints `COMM AMT`, `VAT AMT` and `NET AMT` in full, and three checks already run against
it in `credit_card_service._normalize_ar_settlement` — Σ per-row THB AMT against the printed
total, THB AMT against COMM+VAT+NET on that row, and the filename's merchant id against the
page's. The e-tax invoice added nothing the settlement report did not already have, at the
cost of a second credit, a second review, and a PDF password the BU had to configure and
store.

**What it costs.** Before: 2 credits and up to 2 reviews per settlement day (settlement
report + fee invoice), a control account that only reconciled to zero once both documents
posted, and `ar_reconcile_settings.debit_dept_code`/`debit_account_code` as the JV's only
debit-side configuration. After: 1 credit, up to 1 review, no control account, and the debit
side reads the BU's fee-invoice mapping (`bu_accounting_mapping_entries`, keys `commission`/
`tax`/`net`) instead of a mapping of this feature's own. `debit_dept_code`/
`debit_account_code` are left in the schema, unread, so the two-JV shape could return
without a migration if a customer needs it split back apart. `ar_reconcile_jv.is_balanced`
stops being a tautology once the debit side no longer derives from the credit rows it is
compared against — it is a real check now, wired into `_review_flags` (`unbalanced`) and
into `approve_document`'s own gate, where it replaces the old blank-control-account check
(`control_leg_missing`, deleted).

**Second factor, same redesign, separate tickets.** The settlement report's own page prints
no tax ID, so `foreign_tax_id` had nothing to check for this document type. The bank's own
`TAX_SUMMARY_BY_TAX_ID_CSV_*` sidecar (bundled in the same zip, never charged or ledgered
itself) supplies it by merchant ID; a report with no matching CSV row parks with
`tin_unverified` rather than auto-posting. Tracked separately
(`.scratch/kbank-settlement-jv/issues/01`, `04`) since it does not depend on this one.

**Known risk, deliberately not fixed here (2026-09-18).** Bank identity on this path is
never read from the document — it comes entirely from which filename rule matched
(`email_ingest_service.py` explicitly skips `_resolve_bank` for `DocType.AR_RECONCILE`).
The rule a BU sets today matches the substring `KB1P554V2`, which is printed on the report
as `REPORT NO. KB1P554V2` — **a report/program *version* number, not a permanent bank
identifier.** If KBank ships a new settlement-report generator (`KB1P554V3` or later), that
pattern stops matching, the attachment falls through as `no_rule_match` — which is
deliberately in the noise bucket (`NOTIFIABLE_SKIPS`) so it rings no alert — and, because
this design has no second document to fall back on, **zero JVs post for that BU rather than
a degraded one.** v1.1's two-document shape degraded gracefully here: the fee invoice's own
rule (a different, more stable naming convention tied to the tax-invoice numbering rather
than a report version) would keep posting the commission JV even if the settlement report's
pattern broke. v1.2 does not have that fallback — this is a real cost of the collapse to one
document, not a hypothetical.

It compounds with ticket 02's guard (`covered_by_settlement_jv`): that guard reads a static
"AR reconciliation enabled" flag, not "was a settlement report actually seen today" — so if
`KB1P554V2` breaks while AR mode stays enabled, a fee invoice kept as manual backup would
also be silently skipped, for the same non-alerting reason. Ticket 02 should account for
this before it ships.

Mitigation floated but deliberately deferred: broadening the rule to a version-agnostic
substring (`_SUM_`, present in `KB1P554V2_SUM_<merchant id>_<date>.pdf` regardless of the
report-number prefix) rather than the exact version string. **Not merchant-ID-scoped** —
embedding the merchant ID (`_SUM_451005282039001_`) was also considered, but a BU with more
than one property under one tenant would need one rule per merchant ID, trading one
single-point-of-failure for one-per-property; a new property added without its own rule
would fail the same silent way. `_SUM_` alone stays bank-and-property-generic. Either way
the failure mode of a too-loose pattern is safe (a misrouted file fails extraction/warnings
and parks for review, per the existing validation), so broadening costs nothing but has not
been done — recorded here so it is a deliberate choice, not an oversight, until a ticket
picks it up.

## 29. `cc_ar_reconcile` collapses into the credit-card flow (2026-09-22)

**Decided:** 2026-09-22, following #28. See `CONTEXT.md` for the vocabulary this produced
(**Settlement report**, **Fee invoice**, **Credit breakdown**) and the v1.2 amendment for
the FRD-facing note.

**Decision.** The second module, second mapping table and second settings screen that a
settlement report used to need are gone. `cc_jv.build_jv_rows` gained two optional
arguments (`total_row`, `grouping`) whose defaults reproduce the fee-invoice builder
byte-for-byte; `ar_reconcile_jv.py` is deleted and its helpers (`group_key`, `is_balanced`,
`render_jv_description`) moved into `cc_jv`. `ar_reconcile_mappings` folds into
`bu_accounting_mapping_entries` via a new nullable `source` column
(`settlement_detail` / `settlement_summary` / `NULL` = usable on either layout); a new
nullable `banks.settlement_grouping` replaces the hardcoded `SUPPORTED_BANKS` /
`RECONCILABLE_BANKS` lists — a bank has a settlement layout iff that column is set.
`assert_module_enabled` now gates a settlement report on `credit_card_ocr`, the same gate
every other document in this flow uses; `modules.is_active = false` for `cc_ar_reconcile`,
whose id survives only as `ocr_tasks.module_id` and `log_llm_usage(module_id=...)` for cost
continuity. `ar_reconcile_settings` survives unmodified as the per-(tenant, bank) posting
profile — Detail/Summary is now a setting the credit-card mapping page shows for a
settlement-capable bank, not a reason to leave that page. `pages/ARReconcileSettings.tsx`
and `components/ar-reconcile/ARMappingTable.tsx` are deleted; `#/CreditCardOCR/ar-settings`
redirects to `#/CreditCardOCR/mapping?bank=...`. One save now issues
`PUT /config/accounting` then `PUT /ar-reconcile/settings`, reporting a partial failure
without rolling back the first call.

**Why.** #28 made a settlement JV's debit side identical to a fee invoice's — both read the
BU's commission/tax/net mapping, from the same table, keyed the same way. That left the two
builders differing in exactly two things: where the debit figures are read from (a
document-layout fact — a settlement report prints one anchor row, a fee invoice does not)
and how the credit side groups (a user option — Detail vs Summary). Neither is a reason for
a second module. The premise that had been true through v1.1 — a settlement report needs a
second JV to clear against the fee invoice's — stopped being true the day #28 shipped;
`cc_ar_reconcile` as a module, `ar_reconcile_mappings` as a table, and
`ARReconcileSettings.tsx` as a screen were left standing on a premise that no longer held,
each one now a second place to look for what the credit-card flow already answered. Folding
them back is explicitly *not* the "add a module" framing the pre-#28 design used — it
removes a module and gives a BU an option (a settlement-capable bank shows a Detail/Summary
toggle) instead.

**What it costs.** Before: a settlement report needed its own module row
(`tenant_modules`), its own mapping table keyed by `(config_id, payment_type)` with no
`source` column, and its own settings screen a BU had to discover independently of the
credit-card mapping page it otherwise never visited. After: one module gate, one mapping
table (`source` disambiguates a Detail-only, Summary-only, or either-layout code), one
settings page. `ar_reconcile_mappings` is not dropped — renamed to
`ar_reconcile_mappings_archived` — because the backfill is `ON CONFLICT DO NOTHING`
against `(config_id, field_type)` and a payment-type code mapped under both post types
before this migration can conflict; the archive is the conflict report future hand-resolution
reads against, not a rollback path. `ARSettingsIn`/`ARSettingsOut` and
`ar_reconcile_service`/`ar_reconcile.py`'s identifiers keep the old `ar_reconcile` name
deliberately — renaming call sites across a money path for a naming preference was judged
not worth the diff risk; `CONTEXT.md` governs what a human calls this out loud, not what the
code calls it. `/ar-reconcile/preview` stops calling `get_accounting_config` — the frontend
already holds the complete live mapping state (`ARPreviewIn.mappings: dict[str,
FieldMapping]`) needed to render a preview, so the endpoint no longer re-reads the DB it
would otherwise read a second time in the same save flow. Proof of no regression:
`tests/unit/test_cc_jv.py`'s original fee-invoice tests and
`frontend/src/lib/ccJv.contract.test.ts` pass unchanged against
`contracts/cc-jv.contract.json` — the fee-invoice path's behavior did not move, only its
neighbor's did.

**Not touched.** Decision #28's known risk (`KB1P554V2` as a report-version substring
standing in for a bank identifier) is unchanged by this collapse — still open, still
deliberate, tracked where #28 left it.

**Ticket 02 resolution (2026-09-18).** Built the freshness-check option rather than the
static-flag-plus-alert one: `_settlement_recently_posted()` requires proof — an
`email_documents` row for this bank, `status == "posted"`, whose task's `module_id` is
`cc_ar_reconcile`, updated within the last 3 days (`_SETTLEMENT_FRESHNESS`) — before the
fee-invoice guard fires. No proof, no skip: the fee invoice falls through to its ordinary
path and posts on its own, which is the old two-JV behaviour, not silence. This sidesteps
building a new alerting surface (no admin-dashboard chip, no notification type) for a risk
that a self-correcting check removes outright — if `KB1P554V2` ever breaks, the fee invoice
resumes carrying the commission by itself within `_SETTLEMENT_FRESHNESS`'s window rather
than needing anyone to notice an alert first.

## 30. One JV-description mechanism, not two (2026-09-22)

**Decided:** 2026-09-22, reopening decision #7 from #29's own list ("Two JV-description
mechanisms stay — out of scope") on purpose, the same day, after the merged mapping
page made the redundancy visible: `TopLevelConfigSection`'s per-bank `Description`
field (fee invoice) and the Settlement card's `JV description template` field
(settlement) are both "the JV's wording," one plain, one templated.

**Decision.** `bu_accounting_configs.bank_descriptions[bank_code]` — the field the
fee-invoice path always read — becomes the single source for both. `cc_jv.py` gained
`render_description()` (a saved value containing `{Settlement_Date}` /
`{Tax_Invoice_No}` / `{Bank_Name}` is treated as a full template via the pre-existing
`render_jv_description()`; one without a tag keeps the fee-invoice path's original
`base - doc_date` concatenation verbatim) and `resolve_jv_description()` (the same
decision starting from a config object via `description_for()`). `build_gljv_payload`'s
description fallback and `ar_reconcile_service.jv_for_document`'s settlement-JV
description both now call these instead of each maintaining its own copy of "compute
the wording" — `email_ingest_service._ar_description()`, which used to be that copy for
the auto-post path, is deleted outright. `ar_reconcile_settings.jv_description_template`
stops being read or written anywhere; the column stays in the schema, unused, same
precedent as `debit_dept_code`/`debit_account_code` from decision #28.
`ARSettingsIn`/`Out` drop the field entirely, matching how `mappings` was already
dropped from that schema in #29. The frontend gained the same split: `ccJv.ts`'s
browser twin (`buildGljvPayload`, the wizard's own JV builder) gets tag rendering for
the first time — it never needed it before, since the wizard has no settlement document
type (decision #4) — and `TopLevelConfigSection`'s Description field grows the
tag-insert buttons and a live preview line, but only for a bank with a settlement layout
(`hasSettlementLayout`); every other bank's box is unchanged.

**Why.** Once the merged mapping page (#29) put both fields on screen at once for a
settlement-capable bank, "two boxes, one concept" was no longer a design that needed
explaining — it was the exact redundancy the earlier collapse work had just spent a
session removing everywhere else. The two mechanisms differed only in whether the saved
string had template tags in it, which is a property of the *value*, not a reason for a
second *field*.

**What it costs.** `build_gljv_payload` (email ingest) and `buildGljvPayload` (the
wizard) both run for every tenant's JVs, fee invoice or settlement — a careless merge
would have silently changed wording on documents already posting correctly. The
backward-compatibility rule is the whole answer to that: a saved description with no
tag in it is byte-identical in behaviour to before this decision, for every BU that
never touches `{Settlement_Date}`/`{Tax_Invoice_No}`/`{Bank_Name}`. Migration
`20260922010000_fold_jv_description.sql` backfills a bank's customized settlement
template into `bank_descriptions[bank_code]` only where that slot was empty (same
non-clobbering shape #29's own migration used); a bank with both already set and
disagreeing is left for a human, per `db/queries.sql` item 27's conflict report — empty
against dev at the time this shipped, since KBANK is still the only live settlement
bank and neither of its two dev tenants had a customized settlement template that
disagreed with their own fee-invoice wording.

## 31. The rule is the settlement switch; Carmen sets it (2026-09-29)

> *Where it is set moved by #34:* the rule is still the one switch, but its screen is now our
> `#/CreditCardOCR/email-settings`, not Carmen's.

**Decided:** 2026-09-29. Until today, a bank's settlement report reconciled only if **two**
switches in two places were both on: its email rule said `doc_type: ar_reconcile` (Carmen's
settings screen, or our `#/CreditCardOCR/email-settings`), and `ar_reconcile_settings.enabled` was on (our
Mapping page's Settlement card).

**Decision.** One switch, on the rule, written only through `PUT /api/v1/carmen/settings`:

- An **active** rule with `doc_type: ar_reconcile` *is* "reconcile this bank". Rules are
  already one per bank (`save_settings` refuses a duplicate), so the rule is the per-bank
  record there was always going to be.
- Validation moves to where the switch is set: `ar_reconcile` needs a `bank_code` whose bank
  has `settlement_grouping`; an unknown `doc_type` is refused.
- The Mapping page's Settlement card loses its toggle and says, read-only, when the bank is
  not switched on. `ar_reconcile_settings.enabled` stays in the schema, unread and unwritten
  (same precedent as `jv_description_template` in #30).
- **Detail/Summary stays ours** — the same card, the same `PUT /api/v1/ar-reconcile/settings`,
  now carrying only `post_type`. It was briefly moved onto the rule too, then put back the
  same day: it is an accounting choice, and it belongs beside the GL accounts each grouping
  needs, which are on that page. Carmen never sends or sees it.

**Why.** Same lesson as `auto_post` on 2026-09-08: two writers for one fact means one of them
silently undoes the other, and a rule tagged for a bank that was "switched off" elsewhere was
a state nobody could see from either screen. The toggle only existed because the rule lived
in Carmen and the toggle in our app; the rule already said everything the toggle did.

**What it costs.**

- The "tagged but switched off" skip (`ar_reconcile_disabled` for that reason) is gone;
  turning reconciliation off is deactivating the rule, which is `no_rule_match` — also free,
  also before the charge. `ar_reconcile_disabled` survives only for a settlement rule stored
  with no bank.
- **The fee-invoice double-book guard (`covered_by_settlement_jv`, #28) is deleted**, with
  `ledger._settlement_recently_posted`. It caught a KBANK fee invoice matched by a KBANK
  fee-invoice rule while KBANK reconciled. With one rule per bank, "KBANK reconciles" now
  *is* that rule being `ar_reconcile`, so the state cannot exist. Not covered, before or
  after: a KBANK fee invoice caught by the "Other" rule (`bank_code: null`), whose bank is
  only known after extraction. The primary fix stays what #28 said it was — the BU's
  filename patterns not matching the fee-invoice file.

**No data migration.** The only writes to `ar_reconcile_settings` came from an unpushed
branch, and its `post_type` column keeps meaning what it meant.

## 32. A description posts as saved — no automatic date (2026-09-30)

**Decided:** 2026-09-30, reversing the backward-compat half of #30. `render_description()`
used to append ` - doc_date` to any saved description with no template tag. That was the
fee-invoice path's original behaviour, and #30 kept it so no BU's wording would change. It
was also a rule no screen showed: the date moved around depending on whether a tag was
present, and the Mapping page could only say so after the fact.

**Decision.** The saved Description is the whole sentence. Its `{Settlement_Date}` /
`{Tax_Invoice_No}` / `{Bank_Name}` tags are filled and nothing is added.

- One function per side: `render_description()` in `credit_card/jv.py` and its twin
  `renderDescription()` in `ccJv.ts`, pinned by `contracts/cc-jv.contract.json`.
- The JV (wizard and email), the settlement JV, the input-tax record (`InvhDesc`, wizard and
  email) and every preview of them go through these. The two input-tax builders used to
  append the date themselves and post any tag raw.
- The Mapping page's tag chips are offered for every bank, not only settlement-capable
  ones, because a tag is now the only way a date reaches the description. The date chip
  reads "Document date", since on a fee invoice it is not a settlement date. The stored
  token stays `{Settlement_Date}`.
- Tokens never appear in a text box: the Mapping page and the review queue edit the free
  text, and the fields ride after it (`splitDescription`/`joinDescription` in `ccJv.ts`).
  A typed token broke with one backspace and posted verbatim.

**No data migration, on purpose (the user's call).** Every description saved before this
date posts without the date from the next document on, until its BU inserts the tag.

## 33. A Description belongs to a bank — the BU-wide fallback is retired (2026-09-30)

**Decided:** 2026-09-30, the same day as #32, reversing the fallback half of #30.
`bu_accounting_configs.description` was what every bank without its own
`bank_descriptions` entry posted under (`description_for`, `descriptionForBank`). It was
**read everywhere and editable nowhere**:

- the Mapping page wrote it only while no bank was selected, which never happens once a BU
  has saved one;
- the review queue's `patch_config` wrote it only for a document with no bank;
- the Mapping save sent it back unchanged every time.

So a stray value sat behind every unconfigured bank, and no screen could change it. On dev
`carmen`, "TEST ACC" was shown as *Empty — KTC documents use "TEST ACC"* on every bank but
KBANK.

**Decision.** A bank's Description is `bank_descriptions[bank_code]`, or nothing.

- `description_for` returns `None` for a bank without one. Its twin `descriptionForBank`
  loses the parameter.
- `AccountingConfigRequest`/`Response` drop `description`. Pydantic ignores it when a stale
  tab still sends it.
- `save_accounting_config` stops writing the column. `patch_config` drops a description when
  no bank is named.
- The Mapping page's field is disabled until a bank is selected. An empty bank reads
  "Empty — {bank} documents post no description".
- The review queue shows no BU-wide placeholder.

**Migrated (the user's call, unlike #32).** `20260930000000_description_per_bank_only.sql`
copies the old value into each bank the BU uses (its GL mapping entries' banks, plus the
config's own `bank_code`), only where that bank's entry is empty. It never overwrites and is
idempotent. `queries.sql` item 29 is the dry run.

- The column stays in the schema, unread and unwritten: the precedent of #30 and #31.
- A bank the BU starts using after this date begins with no description.
- Push the migration after this branch merges ([[supabase_push_branch_migration]]). It is
  safe to push before the code deploys, because the old code's fallback and the copies say
  the same thing.

## 34. The settings screen moves into the OCR app (2026-10-01)

**Decided:** 2026-10-01. This reverses the ownership half of the v2 restart (#20: "moved
settings ownership to Carmen's own screen") and the link direction of
[`07-human-in-the-loop.md` #101](07-human-in-the-loop.md). Carmen's settings form was still a
draft. Our `#/CreditCardOCR/email-settings` already covered every field, including `auto_post` and
`doc_type`, which Carmen had not shipped (its checklist items 8 and 9). Every contract change
so far had been a hand-over to another team plus a wait, and meanwhile a BU stayed in review
mode.

**Decision.** `#/CreditCardOCR/email-settings` is the customer's settings screen.

- **Carmen builds a menu item, not a form.** It mints the BU's posting token if
  `GET /settings/token` says none is live, then opens our page through the same SSO link
  as the queue (`CARMEN_INTEGRATION.md §2.8`). Agreeing that with Carmen is still open. Our
  side does not wait for it.
- **Who may open it is Carmen's call, made once.** Carmen decides who sees its menu item. We
  keep no roles and ask Carmen no permission question. A per-BU permission endpoint was
  drafted the same morning and dropped (the user's call) as exactly the duplicated work this
  move exists to remove. The trust model is unchanged: any token the host's Carmen accepts
  may edit (§2.1, QA S-07). A user who reaches the app through the queue link can still open
  the page, the same reach that approving a JV already gives them.
- **Every fix button opens it, in this tab.** `sender_not_allowed`, `wrong_pdf_password`,
  `ingest_paused`, `tax_id_mismatch`, *Reconnect* (`carmen_unauthorized`) and the AR dialog's
  "no settlement rule" door all go to `#/CreditCardOCR/email-settings`. That leaves no link to Carmen's
  `/setting`, so `fixLinkProps` (which picked the tab) and `carmenSettingsUrl` are deleted.
  *Reconnect* lands on the Posting credential card, which shows the token's status. So we no
  longer need Carmen to name a reconnect route.
- **No other entry point.** No Home tile and no queue-header link. Carmen's menu is the
  front door (the user's call).
- **It lives under the module it configures**, beside `/mapping` and `/review`, because
  every rule on it is a bank rule that feeds the Credit Card queue (the user's call, the same
  day). It was first built at `#/email-settings`. That path now redirects with its query, so a
  menu link built against it still signs in.
- **The page is customer-facing now.** It gets a *Back to queue* link that asks before
  dropping unsaved edits. The posting-token card shows status, and keeps paste/delete folded
  under *Set a token manually* (support's fallback until Carmen mints on open), with Delete
  confirmed first. "Owner emails" is renamed "Your email addresses" to match the queue's
  phrase for `sender_not_allowed`. It stays English-only.
- **Nothing on the API moves.** `PUT /api/v1/carmen/settings` stays the one writer of every
  field. `auto_post` and `doc_type` still merge on omit, which costs nothing with one client
  and still protects against an old build or a script.

**Why.** One screen means no hand-overs: a new field is ours to build and ship. The feature's
whole working surface sits in one app: the queue, the GL mapping, Detail/Summary, and now the
settings. The links finally follow the writer, which is what #101 was about in the first
place.

**What it costs.**

- Until Carmen ships its menu item, a BU reaches the page only through a fix button or a URL
  that support sends. That is accepted: no in-app entry, by decision.
- A fix pressed inside the review dialog leaves the dialog in the same tab, as *Fix mapping*
  always did.
- The browser's Back button is not guarded against an unsaved form (`ponytail:` comment in
  `EmailSettings.tsx`).

**No data migration, no API change.**

## 35. The posting token rides the menu link (2026-10-01)

**Decided:** 2026-10-01, the same day as #34, at the user's call. It replaces #34's "mints
the BU's posting token if `GET /settings/token` says none is live, then opens our page".

**Decision.** Carmen's menu mints a fresh BU posting token on **every** open and passes it
in the settings link as `posting_token`, beside the user's `token`. Carmen calls none of our
endpoints. Our page stores it through `PUT /settings/token` before it reads anything.

- **Nothing piles up.** Carmen confirmed that minting replaces the BU's previous token, which
  stops working. So minting on every open is a rotation, not a growing set of live
  credentials that never expire.
- **Two tokens, kept apart.** `token` is the person at the screen: SSO, and the auth for
  every settings call. `posting_token` is the BU's, and it is only stored. `useCarmenSSO`
  stashes it in sessionStorage (`CARMEN_POSTING_TOKEN_KEY`, cleared with the session) and does
  not send it. A brand-new BU has no tenant row until `/exchange` has run, and a shared hook
  has no business importing a feature's API. `useEmailSettings.reload()` sends it first.
- **Storing it must not fail quietly.** The open that delivered the token also killed the one
  we hold, so a failed store means nothing posts. The page then says so in the top banner and
  on the credential card ("New token from Carmen not stored"), and keeps the token so
  *Reload* retries. A token pasted by hand clears it, so a later Reload cannot write the
  stale one back.
- **A refused old token no longer marks the new one dead.** `mark_token_unverified` now takes
  the token Carmen refused and clears `verified_at` only when its fingerprint matches what is
  stored. Rotation on every open made the race routine: a post that set out before the open
  is refused after the new token has landed.

**Why a credential in a URL is acceptable.** It sits after `#`, so no server sees it,
neither ours nor Carmen's, and it is never in a `Referer`. The SSO hook strips the query
from the address bar on arrival, and Sentry's redaction now covers `posting_token=`. What is
left is the local browser history, and a token there dies the next time anyone opens the
menu.

**What it costs.** If the person who opened the menu closes the tab before the page has
stored the token (about a second), posting stops until the next open. The other way round,
with Carmen `PUT`ting it before opening the link, had no browser in the middle, but took two
API calls on Carmen's side. The user chose the link.

**Revocation: the token outlives the OFF switch, accepted** (the user's call, the same day).
#34 left Carmen one question: the OFF switch moved to our screen, so who revokes the BU token
when a customer switches the feature off? The answer is nobody, on purpose. Nothing uses the
token while the BU is off, because the ingest loop skips it. It is stored encrypted and never
returned, and the next menu open replaces it anyway. Deleting our copy on OFF was the other way
we could do it on our own, but it strands a customer who switches back on in the same visit:
they would have to reopen from Carmen's menu. Carmen's checklist loses item C. Nothing is
waiting on Carmen except the menu item.

## 36. A settlement report is reviewed in the fee invoice's JV table (2026-10-05)

The review modal showed a settlement report in its own read-only pane (`ARReviewPane`) since
2026-09-16, because the feature then had its own settings screen and mapping table. #29 folded
both into the credit-card mapping, so a settlement key is the same kind of rule as a fee
invoice's payment type. The modal now uses `JvEditor` for both document types: header,
Dept/Account pickers, comments, amounts and the input-tax panel.

- **The browser builds the settlement JV.** `buildJvRows` gained the settlement branch of
  `build_jv_rows` (grouping by Credit breakdown, debit legs from the total row). Two settlement
  cases in `contracts/cc-jv.contract.json` pin the two builders together, as they already were
  for the fee invoice.
- **Approve still rebuilds, and now refuses a JV that differs from the screen.** The server
  builds from the `extracted` it is sent (edited lines and total row) and the config the review
  screen saves just before. It then compares that with the rows the screen sent:
  - same legs, accounts and figures → it posts, with each leg's comment from the screen;
  - anything else → it refuses ("changed since the review screen built it"). That only happens
    when something moved under the reviewer, such as a colleague's mapping save or a Credit
    breakdown switched in another browser. The screen re-reads both when the mapping page saves
    in this browser.
- **Edits land where the server reads them.** A credit leg's figure goes into its line(s). A
  debit leg's goes into the total row, which is also what the input-tax record files from.
- **The input-tax record is the reviewer's choice now**, as on a fee invoice. Until now a
  settlement report always filed it (#28), because no panel offered the choice.
- **Still not guessed.** JvEditor's AI fill is off for a settlement report. Ingest suggests
  nothing for one (`_run_document`), and extending guess-then-approve to it remains its own
  decision.

Dropped with the pane: the disclosure of which printed labels a Summary leg folded, and the rows
for lines printed at zero.

## 37. KBANK's rule is a reconciliation toggle, and its files are its own (2026-10-05)

#31 made the rule's `doc_type` the settlement switch, but the BU still typed the filename
patterns that decided which KBANK file was read (`KB1P554V2` for one tenant, `KB1P554V2_SUM`
for another). The settings dialog offered the document type as a `<select>` on every bank's
rule, though only KBANK has a settlement layout.

**Decision.** On the KBANK rule, `doc_type` names the files and patterns are not used:

| Toggle "Detailed Credit Card AR Reconciliation" | Reads | Tax summary CSV in the same zip |
|---|---|---|
| off (`fee_invoice`) | `E-TAX_INVOICE_CARD_*` | when present: its TIN into `foreign_tax_id`, fee and VAT cross-checked; absent is fine |
| on (`ar_reconcile`) | `SUM_<merchant_id>` only | as before; absent → `tin_unverified` |

- **One merchant per bank,** a new rule field `merchant_id`. It is required when the toggle is
  on and stored as digits. A rule saved before it existed reads any settlement report until it
  is saved again.
- **KBANK's two files are the KBANK rule's alone** (`imap.match_rules`). While a KBANK rule
  exists, on or off, no other rule may claim either file. This closes the gap #31 named: an
  "Other" `.pdf` rule could read the commission tax invoice beside a settlement report that
  already books the commission and its VAT. A settlement report is never read as a fee
  invoice, with or without a rule.
- **The dialog shows the toggle on the KBANK rule only,** with a Merchant ID field when it is
  on. The patterns field is hidden there, and a "Reads …" line says which file is read.

**Why in code, not in data.** These two files are fixed by KBANK, not chosen by the BU. A typed
pattern was one more way to read the wrong one: the version prefix (`KB1P554V2`) can change,
and a broad pattern catches both files.

**What it costs.** A KBANK file renamed before forwarding is no longer read by the KBANK rule.
Neither is any third KBANK document a BU might once have matched by pattern.

## 38. One token: the link's `token` is the posting credential (2026-10-06)

**Decided:** with Carmen, 2026-10-06. It amends #35's "two tokens, kept apart".

**Decision.** Carmen's menu sends one `token` in the settings link and nothing else. On a link
that opens `email-settings`, `useCarmenSSO` stashes that `token` as the posting credential and
`useEmailSettings.reload()` `PUT`s it before reading anything, as #35 did for `posting_token`.
An explicit `posting_token` still wins, so Carmen can add one later without a release here.

- **Found by a real open.** With #35 alone, Carmen's link carried no `posting_token`, so no
  `PUT` happened and the card stayed on the old, rejected credential (DevTools: GETs only).
- **Settings link only.** The queue's link carries the same `token`, but must not replace a
  working credential with a user token that may be about to expire.
- **No manual entry.** The *Set a token manually* paste/Delete section is gone; a customer
  has no token to paste, and the only source is the link.
- **What it costs.** The credential is now a person's token, so JVs post as the last person to
  open the menu and stop when Carmen expires or replaces that token (a new login may). The
  card then reads *No longer accepted*, a post fails `carmen_unauthorized`, and *Reconnect*
  opens Carmen's `/setting` (#278). Verified end to end 2026-10-06: Connected, then a JV posted.

## 39. Carmen calls into us for PMS data, with a key we issue (2026-10-07)

**Decided:** 2026-10-07 (CA-93). Scope: the PMS interface only. Email automation still calls
none of our endpoints (#35).

**Decision.** Carmen POSTs PMS data to `/api/v1/pms/events` and authenticates with a per-BU
key we issue from `#/admin/api-keys`. The key identifies the BU, so one URL serves every BU
and the body never names one. Contract: [`docs/PMS_INTEGRATION.md`](../PMS_INTEGRATION.md).

- **Push, with the data in the body.** We never call back to Carmen for PMS data, so no Carmen
  credential per BU is needed (the email posting token, #38, is a person's and expires).
- **Bearer key, hashed.** sha256 only; plaintext shown once. Not HMAC: TLS already protects
  the body, and a signature would force us to store the secret decryptably.
- **Reuses `api_keys`**, a baseline table that nothing had used until now, with scope
  `pms:events`. Many live keys per BU and no expiry, so rotation needs no downtime. A key
  that expires on its own is a webhook that goes silent with nobody watching.
- **The key is the switch.** No `modules` row until processing exists; revoking the key
  turns a BU off.
- **Envelope `{event_id, type, data}`.** `unique (tenant_id, event_id)` makes a retry a
  no-op answered `200 duplicate`. `data` is opaque until processing defines it.
- **Aggregates only.** The contract excludes guest PII; processing nulls the payload once done.
- **What it costs.** Phase 1 stores and does nothing else, so events pile up in
  `pms_events` until the processing ticket. That is fine at about one per BU per day.

## 40. A BU creates its own PMS key from Carmen's menu (2026-10-07)

**Decided:** 2026-10-07 (CA-117). It amends #39's "keys are issued from `#/admin/api-keys`".

**Decision.** Carmen's menu opens `#/pms` through the same SSO link as email-settings. The
user sees their BU's keys and can create and revoke them, then pastes the key into Carmen's
PMS settings.

- **Why.** An admin could only issue a key for a tenant that already existed. Tenants are
  created at SSO login, so a BU that had never opened the AI app couldn't get a key, and
  picking a tenant by hand could pick the wrong one. Through SSO, `/auth/exchange` creates or
  finds exactly that (host, BU) and Carmen proves who it is.
- **Carmen gates, we don't** (as #34). We keep no roles. Any token Carmen accepts may create
  and revoke for its BU. The page is reachable only from Carmen's menu: no Home tile, no
  in-app link.
- **The first visit is a normal first login:** the consent popup and the 30 signup credits,
  with no special-casing.
- **At most 2 active keys per BU,** enforced in `api_keys.issue()` for both paths.
- **The reveal is compact** (key + endpoint): the user pastes the key themselves. The admin
  page keeps the full Send-to-Carmen block for support.
- **English only,** like email-settings. `FixedLanguage` pins the page whatever the toggle says.
- **No entitlement gate yet.** Billing belongs to processing (CA-119).
- **Carmen calls none of our APIs** for this either: it builds a menu link and a field.

## 41. Carmen's hook names a Data Bank day; we read the data back (2026-10-08)

**Decided:** 2026-10-08 (CA-93). It amends #39's "push, with the data in the body" and its
`{event_id, type, data}` envelope.

**Decision.** Carmen's real hook is four fields: `{InterfaceType, InterfaceName, DocType,
DocDate}`. Those fields name a row in Carmen's Data Bank, the store the PMS writes into
through `POST`/`PATCH /api/interface/PMS/{name}/{docType}`. `/api/v1/pms/events` accepts
exactly that body (`InterfaceType` must be `PMS`) and records one row per BU and day. Reading
the day back (`GET /api/interface/PMS/{name}/{docType}/Date/{docDate}`) belongs to
processing (CA-119).

- **Why.** This is the shape Carmen built. We take it as-is, so Carmen has nothing to adapt
  before testing.
- **Same table, no migration.** `pms_events.event_id` holds the day's key,
  `PMS/Comanche/Daily/2026-10-07`, and `unique (tenant_id, event_id)` still keeps one row per
  day. `type` holds `InterfaceType`, and `payload` holds the hook as sent.
- **A repeat is recorded, not dropped.** The same day again answers `200 duplicate` and moves
  `updated_at`. Whether a repeat means a retry or a day Carmen changed with AddOrUpdate is
  open (CA-116); `updated_at` is what processing will compare with the Data Bank's
  `LastModified`.
- **Lenient where a sender's defaults differ; strict where a guess could record the wrong day.**
  Amended the same day, after a test round, to cut down the back-and-forth with Carmen.
  - **Lenient:**
    - field names in any case (.NET's `PostAsJsonAsync` writes camelCase);
    - `pms`;
    - a UTF-8 BOM;
    - any Content-Type;
    - `bearer`.
  - **Strict:**
    - `DocDate` must be an ISO date string; Pydantic would read `20261007` or `"1791331200"` as unix seconds and invent a day;
    - the body must be valid JSON (the first sample had a trailing comma);
    - no `/` in the name or doc type, because it separates the key's parts.
  - The body cap drops from 1 MB to 16 KB.
- **Cost of the change.** The data now stays in Carmen. That removes the PII question from the
  hook, but processing now needs a Carmen credential per BU to read the Data Bank, which #39
  had avoided. Which one is open (CA-116).

## 42. A PMS day is a JV in the same review queue (2026-10-09)

**Decided:** 2026-10-09 (CA-119), with the user, on the approved mock-up (CA-119 comment
11864). It builds on #41: the hook names a Data Bank day, and this is what happens to it.

**Decision.** Storing a day starts its processing:
1. read the day back from the Data Bank;
2. map each PMS code to the BU's GL;
3. check that it balances;
4. park it at `pending_review`, or post it.

A parked day is one row in the AI JV Automation queue (`#/CreditCardOCR`), beside the email
documents and the manual scans, and opens its own review modal in the email review's shell.

- **One row per BU × day.** Each property sends once a day, so one hook is one row and one JV.
  The webhook's day key is already that unit.
- **Same rules as email.**
  - **The AI picks, a person approves.** A code the BU has never approved gets an AI pick,
    tagged AI in the review. Pressing Approve is what saves it as the BU's rule
    (`pms_code_mappings`, keyed on the code, never its description).
  - **A guessed or unbalanced day always waits.** It keeps the day in Review even with
    auto-post on (#24).
  - **Auto-post is per BU, off by default.** It lives on `#/pms` (`pms_settings`), with the JV
    prefix. No prefix means nothing posts.
- **One Carmen credential per BU.** The `#/pms` SSO link's token is stored as the BU's
  credential, the same `email_ingest_settings.carmen_token_enc` email automation posts with
  (#35). `PUT /api/v1/pms/credential` proves it against Carmen first, and wakes the days that
  were waiting for one.
- **Posting is provisional.** `services/pms/posting.post_day` uses our `/gljv`. Carmen has not
  said whether PMS JVs belong there or on `interfacePostGL` (CA-116). That function is the
  only thing that changes when it does.
- **A repeat hook reads an unposted day again.** Carmen re-sends a day when the night audit
  was re-run (AddOrUpdate). A posted day is never re-posted. Neither is one a reviewer holds
  the claim on.
- **No charge.** The BU pays for the PMS interface separately. The `pms_interface` module row
  exists because `llm_usage_logs.module_id` is a foreign key.
- **Durable without a worker.** The webhook starts processing at once (`process.kick`). A
  pg_cron sweep every ten minutes (`/api/v1/pms/process/run`) picks up what a restart or a
  Carmen outage left. A failing read is tried three times before the day shows as failed.

## 43. Carmen's engine posts a PMS day, by Carmen's own config (2026-10-14)

**Decided:** 2026-10-14 (CA-119, path B), with the user. It replaces the posting half of #42.
Carmen told us each PMS interface's post API handles its own +/−. The user's rule: **no
rules of our own**. Everything follows Carmen's PMS config, so a future change in Carmen
cannot drift from a copy of ours.

**Evidence** (dev, 2026-10-14):
- **The sides live in Carmen's per-PMS config.** It is an INI file, base64 in the BU's GL
  interface setting (`interfacePost/Setting/GL` → `Configuration.Revenue.ConfigBase64`).
  - Comanche reads the sign of `Amount` (`-` = Dr, `+` = Cr).
  - Custom and Hotelogix read it the other way round.
  - GuestLine carries a D/C column (CSV, satang); HotelTime has an `AccountNature` field;
    Opera is fixed-width.
- **The side cannot come from the account.** Accounts have a `Nature`, but taking the side
  from it balances 0/74 days. Our sign rule balanced 73/74, but only because it is
  Comanche's.
- **Carmen's engine makes the same JV in net.** JV 36 (2024-09-01, made by Carmen's engine)
  equals our rule line for line. A fresh post (JV 1141, the sandbox) adds a gross 2×Guest
  Ledger Summary line to the counter account, so the gross differs but the nets per account
  are still equal.

**Decision.**
- **Carmen posts:** `POST /api/interface/interfacePostGL/REVENUE`
  `{Code: <setting>, DateFrom, DateTo, DeptCode/AccCode: the section's counter, id: [Data Bank Id]}`.
  - Success is 200 `Result:true` (`Code 1`), **with no JV number** (CA-116).
  - `Code -500 "Mapping is incomplete."` (303): nothing posts.
  - `Code -200 "Already Posted."` (303): the day is done.
- **We map, in Carmen's table.** Carmen's `interfacePost/mapping/{setting}/REVENUE/GL` is the
  BU's mapping, keyed as the config's `Mapping_MapCode` says (`[Code][Description]` for
  Comanche, so a tax row is its own key). Carmen's own screen edits it.
  - Processing finds the day's rows the table cannot place.
  - The AI suggests accounts for them, shown the BU's own rows as examples.
  - Approve writes the table back **whole**: Carmen's PUT replaces it, so it is never written
    without a fresh read.
- **REVENUE only.** One day is one JV. Statistic and MarketSegment wait until a BU uses them.
- **Only a JSON-object layout is read** (Comanche, HotelTime). Any other PMS file fails as
  `unsupported_pms_format`, never guessed.
- **Gone:**
  - our sign rule and balance check (`day.py`), so the review shows no balance;
  - our JV builder and `/gljv` post (`posting.py`);
  - `pms_code_mappings`;
  - `pms_settings.jv_prefix` (the prefix is the config's `JvType`).
  - Migration `20261015000000` drops them and sends every unposted day back to be read again.

**Open with Carmen (CA-116).**
1. **The setting and the mapping have no GET on `/api/interface`.** The menu token
   (`<hash>|<uuid>`) opens nothing else, and the web JWT opens only the other routes, so today
   an unattended day parks as `carmen_config_unreadable`. The reads sit behind
   `carmen._PMS_CONFIG_PATH`, which is a one-line change once Carmen adds them. The PR stays
   open until then.
2. The JV number in the post's answer.
3. The token's lifetime, and `Inf.PMS.DataBank` View for menu users.
4. Whether the gross Summary line is intended.

## 44. Carmen's PMS setting screen owns the PMS settings, per BU and PMS (2026-10-16)

**Decided:** 2026-10-16, with the user. It replaces #40 (the BU's own `#/pms` page) and amends
#39 (a key is now per BU **and** PMS).

**Decision.** Carmen's PMS setting screen, one per BU and PMS, sets the two PMS settings by
calling `/api/v1/carmen/pms` (`routers/pms_carmen.py`). `pms` is the hook's `InterfaceName`,
compared without case and stored lower-case.
- `GET/PUT /settings {uri, bu, pms, auto_post}`: auto-post for that PMS. Default off; a day with
  anything to check still waits (#24).
- `POST /keys {uri, bu, pms}`: a new hook key, returned once as `api_key`. The previous key
  for that BU and PMS is revoked in the same transaction: Carmen stores what we return itself,
  so there is no copy-paste window that needed two live keys. `DELETE /keys` is the off switch.
- **Auth is the email Settings API's** (`_caller`/`_resolve`): the user's Carmen token, proven
  against the Carmen the payload names, or an operator's admin JWT with `configs:write`.
  Carmen decides who sees the screen; we check nothing twice (as #34).
- **Every Carmen write stores the proven token as the BU's credential** (#42: one per BU,
  shared with email) and wakes the days waiting for one. That is how a BU gets its credential
  now that `#/pms` is gone. Carmen sends the non-expiring token, the same kind as the menu link's.
- **A BU that never opened the app is created by its first write** (`PUT /settings` or
  `POST /keys`), after the token is proven, with the 30 signup credits a first login would
  have given (`auth.ensure_tenant`). **A read never creates one:** `GET /settings` of such a
  BU proves the token and answers the defaults (`_resolve_for_read`, 2026-10-19). PMS itself
  charges nothing; the credits are the OCR trial, and `/exchange` grants only to the request
  that inserts the tenant row, so withholding them here would lose them for good. An operator
  call never creates a BU.
- **A hook naming another PMS than its key's is a 403**, and nothing is stored.
- **No consent popup for a PMS-only BU** (accepted 2026-10-19). `#/pms` was where its user
  met the AI consent popup; nothing replaces it. What reaches the LLM is the day's rows by
  code and amount (no guest data), every call sends `data_collection: deny`, and the backend
  never gated on `consent_logs` anyway. Carmen is asked to say on its PMS setting screen that
  the AI suggests accounts from the day's figures.
- **`InterfaceName` casing still splits a day** (pre-existing, accepted 2026-10-19). Keys and
  auto-post compare it without case, but `event_id` keeps the name as sent, so `Comanche` and
  `COMANCHE` are two rows for one day. Carmen sends one casing; lower-casing `event_id` would
  split every day already stored.

**Gone.** `#/pms` and its session routes (`/api/v1/pms/keys`, `/settings`, `/credential`); the
2-active-key cap (`uq_api_keys_live_interface` allows one per BU and PMS); key issuing on
`#/admin/api-keys` (support lists and revokes); `FixedLanguage`; the queue's "Open PMS settings"
button. Migration `20261016000000` revokes every BU-wide key and drops the BU-wide auto-post
rows, so each PMS starts at "wait for a person".

**Not in this decision.** PMSs that Carmen's own post API fetches (no Data Bank, no hook): Carmen
will list the PMS kinds, which are the same for every BU, and that flow gets its own decision.
Blocker A (the setting GET) is unchanged.

## 45. A Carmen PMS write keeps a working credential (2026-10-20)

**Decided:** 2026-10-20, with the user. It amends #44's "every Carmen write stores the proven
token as the BU's credential". #35 is unchanged.

**What happened.** At 15:19 on 2026-10-20 a caller hit `PUT /api/v1/carmen/pms/settings` and
`POST /api/v1/carmen/pms/keys` on QA for carmencloud, most likely Carmen building its PMS setting
screen. Under #44 that write stored the caller's token as carmencloud's one credential.
- It replaced `bd8d7b99`, which still worked, with a token that was dead about 30 minutes later.
- From then on, every email post and approve was refused with 401 "SecurityToken has Expired".
  The demo re-run caught it at E1.
- Carmen's menu link pointed at our backend host, so the fresh token a menu open mints (#35)
  never reached the settings page to put things right.
- #44 assumed "Carmen sends the non-expiring token". That day it did not.

**Decision.** A Carmen write on `/api/v1/carmen/pms` *offers* its token (`credential.adopt_token`):
- if the BU holds no credential, or holds this same token, it is stored as before (`set_token`);
- if the held token still answers Carmen, it is **kept**, with `verified_at` refreshed, and the
  offered token is dropped;
- if the held token is refused, the offered token replaces it. If minting a new token kills
  the old one (#35), the probe sees that and the new one goes in, exactly as before.

The days waiting for a credential are woken either way, since `verified_at` moved.

**Unchanged.** `PUT /api/v1/carmen/settings/token` (a person pasting a token) and the settings
page storing the menu link's token still replace the credential outright: those are deliberate
token saves (#35, #38).

**Costs one Carmen GET per write**, the same `verify_token` probe the daily health check runs.
Writes come from a setting screen, so that is a handful a day.

**Refined after the post-merge review (2026-10-20):**
- **Only a refusal counts as dead.** The probe (`_probe_held`) replaces the held token only on
  401/403. A timeout, a 5xx or a 429 says nothing about the token, so it is kept, without
  refreshing `verified_at`. Otherwise a Carmen blip during a save would repeat the incident
  above.
- **A day stuck at `carmen_forbidden` lets the new token in.** The held token has then proven
  short of a Carmen permission, however live it is, and the runbook's fix is a save by a user
  who has it (`process.stopped_by_permission`, then `set_token`).
- **The probe goes to the origin the caller just validated**, never the one stored with the
  row.
- **Accepted trade-off:** the choice is "still works now", not "will last". A short-lived
  held token beats a durable offered one until it dies, and the next write then replaces it.
  Picking by lifetime needs Carmen to tell us how long its tokens live.

**Extended 2026-10-21 to the settings page's link token (amends #35).** After #302 shipped, at
09:34 UTC on 2026-10-20 Carmen user `admin` opened email settings through SSO. The page stored the
token its link carried over carmencloud's working `bd8d7b99`. An hour later a post got 401
"SecurityToken has Expired" and posting stopped again, through the path #45 had left alone.
- `PUT /settings/token` takes `from_link`. The settings page sends it for the link's token,
  which then goes through `adopt_token`. A token pasted on purpose, or Carmen calling the
  endpoint itself, still replaces outright.
- `verified_at = NULL` now means "Carmen refused it" and nothing else. The daily check uses
  `_probe_held` and leaves the column alone when Carmen does not answer. `adopt_token` treats a
  NULL as refused and lets the offered token in without probing, which catches a token that
  still reads `/department` but is refused posts.

## 46. The confirmation window opens on a person's save, not on any write (2026-10-21)

**Decided:** 2026-10-21, with the user, after a dev health check. It amends #15's sweep gate.

**What happened.** The per-minute `email-confirm` sweep opens the mailbox only for a BU
`tags_awaiting_confirmation` calls mid-setup: no Gmail confirmation yet, and settings touched in
the last 24 hours. "Touched" was `updated_at`, which every write of the row moves.
- The daily credential check (`sweep_token_health`, 09:15) stamps `carmen_token_verified_at` on
  every enabled BU, so a BU that never forwards from Gmail never left the window.
- `adopt_token`'s re-proof (#45) moved it on every Carmen settings write too.
- On dev, 2026-10-21: `/confirmations` ran 1,436 times a day at p50 2.4 s, max 85 s. Fifty calls
  took more than pg_net's 5 s timeout. The design said steady state is no connection at all.

**Decision.** The gate reads `settings_saved_at`. Its only writer is `save_settings`, so a
credential write cannot reopen the window. The migration backfilled it from `updated_at`, so a
BU genuinely mid-setup keeps its window and the stale ones drain within a day.
`07-human-in-the-loop.md` had already called `updated_at` "booby trapped" and said nothing
enforced dodging it. This closes that trap by moving the gate off `updated_at`, rather than
asking every future writer to stay clear of it.

**Unchanged.** The 24-hour window, the fallback (a confirmation outside it is picked up by the
10-minute document poll), and `email-confirm`'s 5 s pg_net timeout. With the gate fixed, the
sweep is one SELECT again, which is what that timeout assumed.

## 47. The PMS review is Carmen's mapping table, and Approve is the yes (2026-10-28)

**Decided:** 2026-10-28, with the user, in a grilling session. It replaces FR-10's tick
("every AI pick needs a person before Approve: a tick on *Checked*, or a different account").
#43 is unchanged.

**What the review was.** Two tables: the new rows (Amount, department and account pickers, an
AI tag, the AI's reason, an amber *Unsure* tag, a *Checked* tick, Undo), and the rows Carmen
already maps, folded underneath, one per PMS row with its Amount. Approve waited for a tick on
every AI account.

**Decision.**
- **One table, laid out as Carmen's own mapping screen:** Code, Description, DeptCode,
  AccCode, AccDesc. The new rows come first, with pickers, so a long day never buries them;
  Carmen's rows follow as text. Carmen's screen edits those, not this one (#43).
- **One row per key.** With no amount on screen, a key the PMS wrote twice read the same twice.
- **No amounts.** The reviewer decides accounts. Amounts, sides and totals are Carmen's
  engine's, and nothing here could change them.
- **No tick.** Approve opens once every new row has a department and an account. Pressing it
  over rows tagged *AI* is the person's yes. The tick asked for the same yes twice.
- **Kept:** the AI tag (until a person picks another account) and Undo. **Dropped:** the AI's
  reason and *Unsure*.
- **No note naming Carmen's setting** ("Carmen posts this day with its … setting: it decides
  debit and credit, and posts the remainder to …"). It was there so nobody looked for a
  balance; with no amounts there is none to look for, and nothing in it is changed here.
- **The footer warns only when there are new rows:** "Adds the new rows (n) to Carmen's …
  mapping, which every later day uses. Then Carmen posts …". With no tick, it and the AI tag
  are the warning that an Approve outlives the day. A day with nothing new shows no note (its
  "Carmen posts {date} with its … setting" said nothing the button does not).

**Accepted risk.** A low-confidence AI account can now go into Carmen's table with one press,
for every later day. The tag is the only warning left. A wrong mapping is fixed on Carmen's
own mapping screen, as any other mapping is.

**Unchanged.** The API still sends each row's `amount` and the AI's `confidence` and `why`
(the screen reads none of them), and `approve()` still checks every pick against Carmen's
chart before it writes.

## 48. A posted JV's input tax can be filed late, from email as from a manual scan (2026-10-29)

**Decided:** 2026-10-29, with the user, in a grilling session for CA-111 ("JV post without input
tax handling"). It amends #22's "charged means reviewable" for the second document only: the JV
stays done, and the VAT record it left owing becomes something the queue can still settle.

**What was there.** A manual scan whose step 4 died or was skipped could be filed later from the
queue (`file_input_tax_for_card`, built from `commis_amt`/`tax_amt` stamped with the JV). An email
document could not: `_mark_submitted` stamped only `submitted_at`, `_finish` clears
`review_payload`, the row carried no card id, and a reviewer who unticked "post input tax" left
no trace at all. The one way back was keying it in Carmen. The manual button was confirm-only, so
its two commonest refusals (no registered tax ID for the bank, no profile at the rate) were dead
ends, and it always filed into the document's month.

**Decision.**
- **Owed is one rule for both sources:** JV posted, VAT > 0, input tax not resolved
  (`owes_input_tax`). Wizard Skip, an unticked approve box, and a refused or failed filing all
  count. An unticked box now means "not now", not "keyed by hand".
- **Email stamps what late filing needs**, in `_stamp_input_tax`, **after `_finish`**: the two sums
  from the same lines the filing summed (`[total_row]` for the settlement report), the document
  number, date and branch as posted, and `input_tax_at` only when the record was actually filed.
  After `_finish`, so the card owes nothing until the row's note is written and a late filing
  cannot clear a note `_finish` then writes back.
- **The row's button opens the approve screen's input-tax panel** (`InputTaxPanel standalone`):
  vendor, tax ID, profile and branch editable, amounts locked to the stamped sums. Filed with the
  clicking user's session token, as the manual button already was.
- **The tax period is chosen only when filing late**, from the document's month to six after it,
  capped at the current Thai month (Revenue Code s.82/3). The server offers the months
  (`claim_periods`) and refuses any other. Past the window Record is unavailable. Approve and
  step 4 stay on the document's month.
- **"Keyed in Carmen already"** in the same dialog settles it without a Carmen call, which has no
  search on its register: `input_tax_keyed = true`, `input_tax_by` = who said so. Irreversible,
  open to anyone who can use the queue (decision #35's rule: Carmen decides who sees the menu).
- **Resolving clears the posted email row's `error_message`**: on a posted row it only ever holds
  the input-tax note. Once resolved the row is a plain posted row; the audit is the card's.

**Not done.** No backfill: an email document posted before this, or a manual scan before
2026-09-29, has no sums stamped, owes nothing we can name, and keeps its text note. No chip, count
or bell for owed rows (the note and the button on the row are the surfacing). No retry. The
approve panel's corrections are not kept; the late dialog asks again.

**Accepted risk.** "Keyed in Carmen" is a person's word, unchecked. A wrong press leaves a VAT
claim unfiled with nothing in this app still asking for it; `input_tax_keyed` and `input_tax_by`
are what tell it apart from a record this app filed.

## 49. Review payloads are encrypted at rest, and the old rows on request (2026-10-29)

**Decided:** 2026-10-29, with the user, after asking where the data behind an email post and its
input tax lives. It narrows #22 ("charged means reviewable") without changing it: a parked
document keeps its whole extraction, but the table no longer holds it readable.

**What was there.** `email_documents.review_payload` holds a pending document's whole extraction,
line items included, and `pms_events.review_payload` a pending PMS day's revenue rows. Both
were plain JSONB. Only secrets were app-encrypted: the session tokens, the BU posting credential
and the PDF passwords. Supabase encrypts its disks, but anyone who can query the database read
the documents.

**Decision.**
- **One column type, `EncryptedJSON`** (`models/encrypted_json.py`), on both columns. It stores
  `{"enc": <Fernet token>}` in the same JSONB column, encrypted with `SESSION_ENCRYPTION_KEY`,
  the key that already covers the other secrets. No new environment variable.
- **`doc_type` stays readable** on the email column, because `ar_reconcile.latest_real_sample`
  filters on it in SQL. It names which of two layouts a document is; nothing printed on the
  document is readable. The PMS column keeps nothing readable.
- **No migration.** A value with no `enc` key is read as it stands, so the rows already waiting,
  and a rolling deploy, keep working. A token another key wrote reads as `None`, and is logged.
- **A cleared payload is SQL NULL.** The type is `none_as_null`. The plain JSON type had stored
  `None` as the JSON value `null`, which `IS NOT NULL` still matches; dev has 77 such rows,
  left as they are because they hold nothing. The type also never calls two `None`s equal, so
  clearing a row whose token reads as `None` (another key) still writes NULL; until that
  change, `_finish` left that ciphertext behind. Both were found by the tests:
  [`qa/2026-10-29-review-payload-encryption-test-report.md`](qa/2026-10-29-review-payload-encryption-test-report.md).
- **The old rows are encrypted on request, after the deploy**:
  `POST /api/v1/admin/encryption/backfill` (admin `configs:write`, or the internal job token;
  `/review-payloads/encrypt` until the extension below), with `?dry_run=true` first. It is a call rather than a startup task or a script, for two
  reasons found while building it:
  - The rows must be encrypted with the **deployed** server's key. Backends run from a laptop or
    a test worktree against the same dev database sometimes hold another one: dev sessions from
    2026-10-28 were written under the CI dummy key.
  - It must run **after** the deploy, because the old code cannot read `{"enc"}`. (It degrades to
    zeros on the queue rather than a 500.)
- Scripts that read the column with raw SQL decode with `read_stored()`. The three QA scripts that
  read `review_payload` were changed.

**Accepted.**
- Key rotation would turn every waiting payload, session and credential unreadable together. That
  is no worse than today for the secrets, and it is still one key to guard.
- A payload decrypted for the review screen is plain in memory and in the API response, as it
  always was.

**Extended the same day** (branch `feat/encrypt-corrections`), after an audit of every text and
JSON column for what a document leaves behind:
- **Encrypted too:** `correction_feedback.original_value` / `corrected_value` (what a user
  corrected on a scan: merchant IDs, amounts, names) and `bug_reports.screenshot_b64` (a
  screenshot of the app can show a whole document). `EncryptedText` stores a bare Fernet token;
  a value that does not start like one (`gAAAAA`) is a row from before. Nothing reads either in
  SQL: the hints count corrections per `field_name`, and no screen sends or reads a bug report.
- **The backfill covers every encrypted column** (`payload_encryption.COLUMNS`), and its route
  was renamed to say so.
- **Left plain, on purpose:**
  - **Card and invoice headers** (`doc_no`, company names, amounts): the duplicate guard and the
    queue use them in SQL, and they are what Carmen already holds.
  - **IP addresses in `audit_logs` / `consent_logs`:** they are legal evidence that has to read,
    and they already have their own retention.
  - **Company details** (`buyer_name`, `buyer_tax_id`, `buyer_address`, `buyer_branch`,
    `ar_customer_profiles`): not personal data, and the AR-profile search runs `ilike` on them.
- **A contact person's details, encrypted too** (the user's call, the same day):
  - `billing_documents.buyer_contact_name` / `buyer_tel` / `buyer_email` and
    `tenants.contact_email` (`EncryptedText`);
  - `email_ingest_settings.owner_emails` (`EncryptedJSON`, a list).

  Every reader goes through the ORM: the proforma, the AR remark sent to Carmen, the checkout
  prefill, the sender check and the admin pages.
- **That one needed a migration** (`20261029010000`, varchar → text). A token is at least 100
  characters and does not fit `buyer_tel varchar(50)`.
  - **Order:** the migration is pushed **before** the code that writes tokens serves.
  - **Roll forward, not back:** code from before this reads a token as the value, so a
    rollback after the backfill would print tokens on proformas and send them in the AR remark.
    Review payloads, by contrast, degrade to zeros on old code.
- **Deferred:** a retention window and an admin viewer for bug-report screenshots. Nothing
  produces one yet; both come with the screen that does.

## 50. Security hardening, round 2 — headers, API map, RLS, retention, key rotation (2026-10-30)

**Decided:** 2026-10-30, with the user, after the audit of 2026-10-29. **Admin MFA is deferred**
(it adds a stack); everything else ships in three PRs, each with its own section here.

**PR 1 — web and database surface.**
- **Frontend headers from `frontend/vercel.json`.** Framing is refused outright
  (`X-Frame-Options: DENY`, `frame-ancestors 'none'`): Carmen opens us by link, never embeds us.
  `nosniff`, `Referrer-Policy`, `Permissions-Policy` and HSTS are enforced at once.
- **The CSP starts as `Report-Only`.** The admin slip viewer frames a FileService presigned URL
  whose host could not be confirmed on dev. A QA round with no reports comes first, then the
  enforcing switch. The one inline script (theme before first paint) is allowed by its sha256,
  and `securityHeaders.test.ts` keeps the two in step.
- **`/docs`, `/redoc`, `/openapi.json` follow `EXPOSE_API_DOCS`**, not `app_debug`: `app_debug`
  is False on dev as well, and dev's deploy check reads `/openapi.json`. Default off, so prod
  publishes no map of the API.
- **Two layers against the Data API, both explicit.** RLS is enabled and forced on every public
  table, and `anon`/`authenticated` hold no privileges. A fresh database had been handing them
  1078 table privileges by default. Partitions rely on their parent's RLS plus the revoke:
  pg_partman makes one a month and would not carry the setting.
- **A pgTAP test in CI** keeps both layers in place, so the next new table cannot quietly lack
  RLS again (14 had, by 2026-10-30).

**PR 2 — retention.**
- **The ingest mailbox keeps 14 days** (the user chose the hold window itself, over 30 or 90).
  Every message that arrived `BEFORE since_arg()` is moved to the Trash daily, processed or
  not. That date is the exact complement of the poll's `SINCE`, so a message a poll could
  still pick up is never touched, and dedupe is unaffected. It goes to the Trash and not
  `\Deleted` + EXPUNGE, because on Gmail that in a label only archives. Gmail empties the
  Trash after 30 days, which is the recovery window.
- **Filenames and error text are kept 12 months; the rows are kept for good.**
  `fn_scrub_old_filenames()` blanks `ocr_tasks.original_filename`/`error_message`,
  `ap_invoices.original_filename` and the filename `credit_ledger.ref` of charge rows. Usage
  counts, ledger amounts and every admin number are unchanged, and soft-delete-everywhere
  stands. A scrubbed ledger row is no longer found by the Credits page's search on its
  filename. Accepted.
- **`correction_feedback` keeps everything** (user's call): its values are encrypted, and
  the table is small.

**PR 3 — keys.**
- **One `MultiFernet` behind everything encrypted at rest** (`app/utils/crypto.py`).
  `SESSION_ENCRYPTION_KEY` encrypts; `SESSION_ENCRYPTION_KEYS_OLD` only decrypts. Before this,
  the key could not change at all: swapping it blanks every encrypted value and 500s every
  signed-in session. That was measured on the local stack, and it is why the runbook keeps both
  keys through the re-encryption.
- **Rotation is a runbook plus a tool** (`docs/KEY_ROTATION.md`, `POST
  /api/v1/admin/encryption/rotate`):
  1. deploy new + old;
  2. re-encrypt until 0 stale;
  3. drop the old.

  The tool covers the encrypted columns, the session and BU credentials, and PDF passwords.
  `secure_configs` is left out: nothing reads it.
- **`email_documents.error_message` is encrypted, not masked** (the user's call). It names the
  addresses a refused mail carried, which is how a reviewer spots a typo in a registered one
  (the 2026-08-28 incident). Masking would lose that.

**Verification addendum (2026-10-30, after the merge).** A full retest
([report](qa/2026-10-30-security-hardening-round2-test-report.md)) settled two more rules.
- **Maintenance jobs need a global admin** (the user's call). `require_maintenance_auth` used to
  accept any admin with `configs:write`. Every route behind it acts on every BU at once, so an
  admin scoped to one BU now gets 403. The job token is unchanged.
- **Re-encrypting is not an edit: the backfill and the rotation keep `updated_at`.**
  `fn_purge_email_documents` runs its 90-day scrub and 2-year delete on `updated_at`. Through the
  ORM's `onupdate`, every run had been restarting that clock for every row it touched. The dev
  backfill had already moved 364 rows to 2026-10-30 when this was found, and they were left that
  way: the old values could only be guessed.
- **The CSP holds when enforced** on every screen tested, PDF previews included. Only the admin
  slip viewer is left to check before the switch.

**The CSP is enforced (2026-10-30, same day).** The slip viewer check on QA found that slips
load from MinIO (`api-minio.carmenteam.com`, the presigned URL FileService returns), not the
FileService host the policy allowed. All 11 slips would have been blocked. `img-src`/`frame-src`
now name MinIO, and the header is `Content-Security-Policy`. Prod uses the same FileService, and
its frontend calls `carmen-ocr-backend.onrender.com`, already in `connect-src` (the user's call;
both confirmed before the switch). Before merging, the exact policy was served enforced on QA
through a Playwright route: slips, the admin pages and the proforma loaded with 0 violations.
Rolling back is renaming the header to `Content-Security-Policy-Report-Only`.

## 51. PMS processing reads Carmen's interface list, and derives the rest (2026-11-03)

**Decided:** 2026-11-03, with the user, in a grilling session (CA-119, CA-116 ask A). It
replaces how #43 *reads* Carmen's config; what #43 decided (Carmen's engine posts, by
Carmen's own config, and the mapping lives in Carmen's table) is unchanged.

**What changed at Carmen.** Ask A was a menu-token twin of `interfacePost/Setting/GL`, the
setting whose INI says where a day's rows are and what keys the mapping. It never came:
`/api/interface/interfacePost/Setting/*` still answers 404, so every day parked at
`carmen_config_unreadable`. Carmen added `GET /api/interface/interfaceThirdParties` instead:
the BU's interfaces and their sections, one row each,
`{InterfaceType, InterfaceName, PostToModule, DocType, PostType, From}` (dev, 2026-11-03:
Comanche → GL → REVENUE and STATISTIC, both `Json`, `From: CarmenApi`; CarmenAI → AR). It
carries no setting code, no INI and no counter account.

**Decision: derive what the list lacks, don't wait for more.**

| Need | From |
|---|---|
| The PMS has an active REVENUE → GL section | a list row matching the hook's `InterfaceType` and `InterfaceName` (case-insensitive), `PostToModule` GL, `DocType` REVENUE. The list is **not** the BU's settings (an active `test.PMS` is absent, an inactive `CarmenAI.PMS` present) nor its licence (`test` is licensed): it is Carmen's register of third-party integrations, with the active sections. Which BU uses which PMS is our key, from Get token (#44) |
| The setting's code | `{InterfaceName}.{InterfaceType}`, Carmen's own rule (Noon, 2026-10-15) |
| The file format | `PostType`; anything but `Json` fails `unsupported_pms_format` |
| What keys the mapping | the mapping table's own `Columns`, less `DeptCode`/`AccCode`/`AccDesc` (Comanche: Code, Description). A table with none, or Carmen's 303 for a setting it lacks, parks `carmen_config_unreadable` |
| Where the day's rows are | the **one** `FileData` list whose entries all carry every key column (Comanche: `Transaction`; `Statistic` has no `Code`). None or several fails `unreadable_day` |
| The amount (shown to the AI only) | `Amount`, Comanche's field name |
| The counter account | not sent. Carmen's engine takes it from its own setting — **proven** 2026-11-03: a post with no counter on `test.PMS` made JV 1594, carrying GEN/1021001 lines we never sent |

- **REVENUE only**, as decided on 2026-10-14. STATISTIC is listed but not posted.
- **`From` is not read yet.** `From` says how the third party's data reaches Carmen (the user, 2026-11-03): `CarmenApi` = the third party sends it into Carmen (the Data Bank, then our hook); `PartnerApi` = Carmen fetches it from the third party itself; `null` = a user imports the file. A hook means the day is in the Data Bank, whichever way it got there, so processing does not filter on it; a `PartnerApi` PMS sends no hook and needs its own flow (not built).
- **The Settings API does not check `pms` against the list.** A name Carmen does not list
  shows as `pms_setting_missing` on the day, which is where it is fixed.
- **Days already stuck at `carmen_config_unreadable` are left alone.** The daily token check
  re-proves the credential, which wakes them (#42's sweep), and they park for review.

**Ceiling.** A PMS whose Data Bank fields are not named like its mapping columns matches no
list: its days fail `unreadable_day`, and are never keyed by a guess, because Approve writes
the table back whole. Such a PMS needs the INI after all, which means asking Carmen to put
`JsonKeys` and `Mapping_MapCode` on the list's row.

## 52. Carmen's post checks the mapping, for every PMS (built, 2026-11-06)

**Status: built** (PR #346, merged 2026-11-06). It replaces this entry's first draft
(2026-11-05: a dry-run of `interfacePostGL` for PartnerApi PMSs).

**Proven end to end (2026-11-06, `pms_post_checks_ui.mjs` group CB):** Cloudbeds, a PMS
whose day has no preview, went from the hook to a real JV.
- The steps: hook, no preview, Approve. Carmen answered `-500` and wrote the day's 78 missing
  keys into its own table, with no accounts. The keys were mapped (as in Carmen's screen), then
  Approve again: JV 1608, 86 lines, balanced, which was voided at once.
- A second day, unattended, brought back only its 28 new keys.
- So a `-500` leaves the missing keys readable from Carmen's table, and ask L is optional.
- Details are in [`07-status.md`](../pms-interface/07-status.md#cloudbeds-the-third-pms-2026-11-06).

**What we learned (2026-11-06).**
- **Each PMS has its own layout.** HotelTime (dev Data Bank Ids 171–176) keeps its rows in
  `Revenue`, not `Transaction`. Its mapping table's key columns are `HT_Code`,
  `HT_Description` and `Department`.
  - #51's reader cannot key it (`unreadable_day`).
  - An experiment on dev found the key: `Code`, `Description` and a blank `Department`. Key
    variants were PUT, then the day was posted; the table was restored and no JV was made.
  - #51's derivation works only where the day's field names equal the table's columns, as
    Comanche's do. Carmen cannot be asked to make dozens of PMSs alike.
- **A PartnerApi PMS has no Data Bank day at all.**
- **Carmen's post checks the mapping itself and posts nothing unless every key is mapped.** It
  answers `-500 "Mapping is incomplete."`, naming no key. For other faults it answers an
  `ErrorList` (HotelTime: "Invalid account codes 1115001"). Neither makes a JV.

**Decision: Carmen's post is the completeness check.** Our only job is the mapping, and only
Carmen's engine knows a day's keys for every PMS.
- **Preview where we can.** #51's reader stays as a preview. When it keys the day (Comanche),
  the new rows go to the AI and the queue as today.
- **Otherwise a different path, not a failure.** When the reader cannot key the day (another
  layout, a non-JSON file, a PartnerApi day), processing does not fail:
  - with auto-post on, it posts and Carmen checks;
  - with auto-post off, it parks "Ready to post" with no rows shown. Approve sends the day to
    Carmen, which checks.
- **Carmen's answer decides.**

  | Answer | Result |
  |---|---|
  | `Result:true` | posted; `Id[0]` becomes `jv_no` |
  | `-200` | `already_posted` |
  | `-500` | parks `mapping_incomplete`. It is fixed in Carmen's mapping screen, then Approve. Once Carmen sends the missing keys, the AI suggests them in the modal |
  | no data for the date | `day_not_ready`, retried hourly for 24 hours |
  | any other refusal | `carmen_rejected`, with Carmen's words |
- **We open PartnerApi days ourselves.** No hook comes, so after 08:00 ICT the `pms-process`
  sweep opens yesterday's day for each BU × PMS that has a live key and whose
  `interfaceThirdParties` row says `From: PartnerApi`. That list is read once a day per BU.
  - A day that already has a row (a hook came) is skipped.
  - If the list cannot be read, nothing opens; the next sweep tries again.
  - Opening is an INSERT, and the sweep works through the days one at a time.
- **`interfaceThirdParties` stays required.** It proves the PMS has a GL × REVENUE setting, and
  it says which PMSs are PartnerApi.

**Asks (07-status L and M).**
- **M:** `interfaceThirdParties` has answered 500 on dev since 2026-11-05. It is a bug, and it
  blocks every day.
- **L:** list the missing keys in the `-500` answer, in the mapping table's own column names.
- **L, questions:** what does a post answer for a date with no data, and does a PartnerApi post
  take a date range with no `id`?
- No dry-run and no new route.

**Unchanged.**
- Auto-post still means "post with nobody pressing". With it off we never post, not even to
  check.
- #24 holds: an AI pick reaches Carmen's table only through a person's Approve.
- A refused post writes nothing, so trying cannot make a wrong JV.

**Coverage.** Every PMS posts. The AI helps where the preview reads the day (Comanche), and
everywhere once Carmen lists the missing keys.

**Ceilings.**
- **Throughput:** one day at a time is about 50 per 10 minutes. Past a few hundred BUs it needs
  a small fixed concurrency, within the 10-connection pool. The hook path's `kick` has no cap
  and needs the same.
- **No missing keys:** without them, a `-500` on a PMS the preview cannot read gets no AI help,
  and the reviewer maps in Carmen. The fallback is a per-PMS field map for the preview
  (HotelTime: `HT_Code←Code`, `HT_Description←Description`, `Department←""`). It is built only
  if Carmen never lists the keys and a customer needs it.

## 53. Every PMS is reviewable (2026-11-06)

**Status: built** (branch `feat/pms-every-pms-reviewable`). Amends #52's reader and its "map it
in Carmen".

**Why.** The user decided every PMS must be reviewable. Under #52 only Comanche showed its rows.
HotelTime and Cloudbeds showed "rows can't be shown here", and a `-500` sent the reviewer to
Carmen's own screen.

**Decision.**
- **One generic reader** (`carmen_config`), not a per-PMS map.
  - A key column reads the field of its own name (any case), else that name without a `PREFIX_`
    (HotelTime's `HT_Code ← Code`). With neither, it is blank, which is what Carmen's engine
    writes (HotelTime's `Department`, Cloudbeds' `Channel`).
  - The day's rows are the list answering the most key columns. A list named after another of
    the PMS's sections in `interfaceThirdParties` (`Statistic`) is skipped. A tie goes to the
    list carrying `Amount`, and a tie even then has no preview.
  - Checked against the keys Carmen's engine itself wrote on a `-500`: HotelTime 46 of 46,
    Cloudbeds 78 of 78 (its `Transaction`), and Comanche unchanged.
- **Carmen names what it lacks.** When a post answers `-500` (auto-post or Approve), the mapping
  table is read again (`process.with_carmen_keys`).
  - Every row with no account is a key Carmen's engine wrote, for this day or an earlier one.
    These rows join the day's, with the AI's suggestions, and the day parks to be mapped in our
    review.
  - The review reloads after a refusal, so they show at once. A day nothing can key (a CSV
    file, a PartnerApi day with no Data Bank row) is reviewable after Carmen's first answer.
- **Auto-post posts what is ready** (#24), whatever the PMS: a day with new rows waits for a
  person, and a fully mapped day still posts unattended.

**Accepted (user, 2026-11-06).**
- The first Approve of a day nothing can key posts with no rows on screen, because Carmen has
  no dry-run. If its mapping is complete, that Approve makes the JV.
- Every Carmen row with no account is shown, not only this day's: mapping them all is harmless,
  and later days need them.
- The E2E writes accounts into Carmen dev's tables and restores them.

**Consequences.**
- Ask L (Carmen listing the missing keys in the `-500`) is not needed.
- #52's fallback idea, a per-PMS field map, is dropped.
- The AI is now asked for HotelTime's and Cloudbeds' new rows too.
- `pms.rcMappingIncomplete` now says to map the codes in the review.

## 54. Carmen's preview keys the day; our reader is gone (2026-11-10)

**Status: built** (branch `feat/pms-preview-reader`). Replaces #53's reader. #53's `-500`
fallback stays as a fallback.

**Why.**
- The user asked that a PMS new to us show its rows on day one, with no code of ours per PMS.
  #53's reader guesses a PMS's layout from the mapping table's column names. A PMS that names
  its fields unlike the columns would have shown no rows until a blind first Approve.
- Carmen built a preview of a post: `POST /api/interface/interfacePreviewPostGL/{postType}`
  (ask P), which takes the same body as the post. It answered 500 on 2026-11-09 and has worked
  since 2026-11-10.

**What the preview is** (dev, 2026-11-10).
- **Shape.** Not the `ViewPostResult` Swagger names, but a .NET DataTable named `Mapping`:
  - the mapping table's columns;
  - one row per line of the day, keyed as Carmen's engine reads it by the BU's INI;
  - each row with the account the table gives that key (`AccCode` null = unmapped).
- **Equal to our reader.** On five days across all three PMSs on dev, its keys equal #53's
  reader's in value and order, and its unmapped rows equal our new keys (Comanche 21,
  HotelTime 42, Cloudbeds 78).
- **No side effects.** It makes no JV and writes nothing into the mapping table.
- **Other behaviour:**
  - `id` is optional: it reads the day by date.
  - It takes about 0.6 s.
  - A date with no data answers 303 `-400 "No Data Found"`, as the post does.
  - A closed period answers HTTP 500 with Carmen's words.
- **Not covered:**
  - amounts, Dr/Cr and the balance line;
  - an already-posted day (it still answers rows);
  - the post's own refusals: ask K (DrCr) and ask N (balance account).

**Decision.**
- **The day's rows come from the preview** (`carmen.preview_pms_gl`, `cfg.preview_rows`).
  - The preview is given the Data Bank row a post would read: the newest `Id`, or the date
    alone when there is none. So the review shows what Approve will post.
  - `rows_key`, `field_for`, `rows_of`, `newest_day` and `other_doc_types` are deleted, and the
    app no longer reads a day's `FileData` at all.
- **The preview's own outcomes:**
  - `-400 No Data` waits hourly (`day_not_ready`), as the post's does.
  - 401 or 403 is the credential's reason.
  - Any other failure parks the day with no rows (`preview: false`), and the `-500` fallback
    brings in the keys Carmen lacks. The preview is not what posts, so it cannot fail a day.
- **The AI sees no amounts** (user decision 2026-11-10). The preview carries none.
  - Each key is shown under the BU's own column names (`HT_Code: 1115001 · HT_Description:
    100 - ABF Revenue`), with the BU's mapped rows as examples.
  - The prompt no longer assumes Comanche's `code · description` or its ` - VAT`/` - SERVICE`
    rows.
- **`amount` leaves the review API** (`PmsRow`, `PmsNewCode`). The screen never showed it
  (#47), and nothing fills it any more.
- **`scripts/qa/pms_probe.py`** checks a PMS for a BU before it goes live, posting nothing.
  - With the menu token: the interface row, the mapping table's key, the Data Bank day, and
    the preview's rows and new keys.
  - With a web JWT as well: Revenue's PostType and balance account, failing when a Summary
    balance account is not in the chart (ask N).

**Consequences.**
- A PMS keys correctly on its first day if Carmen's engine can read it, whatever its layout.
  A CSV day is read too, if Carmen reads it.
- A PMS no longer needs `Amount` to be told from its `Statistic` list. The preview reads only
  what the INI's `JsonKeys` names.
- The reviewer still learns of asks K and N only from the post. Carmen adding Amount, Dr/Cr
  and those errors to the preview would bring them before Approve.

## 55. The sweep opens every PMS's day from 06:00; the hook only brings it sooner (2026-11-12)

**Status: built** (branch `feat/pms-sweep-opens-every-pms`). Widens #52's opening of PartnerApi
days to every PMS, and moves it from 08:00 to 06:00 ICT.

**Why.**
- A `CarmenApi` PMS (Comanche, HotelTime, Cloudbeds) reached us only through Carmen's hook. On
  2026-11-12 the hook still sends Carmen's own token, not the PMS's key, so it gets 401:
  - auto-post and the review queue did not work for any of them;
  - a lost hook would lose its day without anyone noticing.
- The user asked for the queue to be filled before people start work, so 06:00 rather than 08:00.

**Decision** (the user, 2026-11-12).
- **The sweep opens yesterday's day for every PMS a BU has a live key for**, when Carmen's
  `interfaceThirdParties` names it as posting REVENUE to GL, **whatever its `From`**:
  - `CarmenApi`: the hook only brings the day sooner;
  - `PartnerApi`: no hook ever comes (#52);
  - empty, where a user imports a file: the same, until Carmen says whether an import fires
    the hook.
- **From 06:00 ICT** (`OPEN_AFTER_HOUR = 6`), for every BU and every kind.
- `cfg.partner_interfaces` → `cfg.revenue_interfaces` (no `From` filter);
  `_open_partner_days` → `_open_days`; `_partner_names`/`_partner_cache` →
  `_listed_pms`/`_listed_cache`.

**What did not need changing.**
- **A day the sweep opened may have no Data Bank row yet.** `process._process` already let
  such a day through to Carmen's preview, whose `-400 No Data` waits hourly as `day_not_ready`
  without spending tries, and gives up after 24 hours as `day_not_found`. A hooked `CarmenApi`
  day opened before the hotel's night audit reaches Carmen takes that same path.
- **A day is one row.** A hook that comes after the sweep is a repeat (200, `duplicate`), and
  re-reads the day if it is not posted, a failed one included. A day the hook stored first is
  not opened again (the lower-cased `event_id` check of #52).
- **The cron schedule** (`pms-process`, every 10 minutes) and its migration.

**Consequences.**
- The loop no longer waits on Carmen's hook: a key from Carmen's PMS setting screen (ask H)
  is enough. The 1.0.0 gate's step 2 now reads "hook or sweep" (`docs/VERSIONING.md`).
- **A day Carmen never gets fails after 24 hours** and shows under Not posted ("Carmen's Data
  Bank does not have this day").
  - For a live BU that is a real signal: the hotel's day is missing.
  - On QA's test BUs, whose dev Data Bank holds no recent days, it is a failed row per PMS
    per day. Revoke the test keys not in use.
- **Known limits.**
  - Only yesterday is opened. A day the sweep missed entirely (the server down all day)
    waits for its hook.
  - A `PartnerApi` PMS is read live from the third party. At 06:00 it could give a hotel's day
    before the night audit closed. None posts REVENUE yet; look again when one does.
  - Each BU × PMS with new rows asks the AI once a morning.

## 56. Revoking a PMS's key switches it off: its open days close, its auto-post goes off (2026-11-12)

**Status: built** (branch `feat/pms-switch-off`).

**Why.**
- Revoking a key is the only off switch for a BU × PMS (#44), from Carmen's PMS setting
  (`DELETE /api/v1/carmen/pms/keys`) or `#/admin/api-keys`.
- **Before this, it stopped only new days:** the hook got 401, and the 06:00 sweep (#55) opens
  only for a live key. Days already with us kept running:
  - `_due` took a `received` day whatever its key;
  - `_requeue_ready_days` looked only at `auto_post`;
  - `auto_post` stayed on.
- **So a BU that tried the system, switched it off and posted by hand could see a day it had
  posted itself posted again by us.** A day waiting for its data (`day_not_ready`) would get it,
  find nothing to map, and auto-post would send it.
  - If the BU posted through Carmen's PMS interface, our post gets "already posted".
  - If it keyed a JV by hand, there are **two JVs**.
- The user asked for all three of: no live key, no automatic post; close the open days on
  revoke; turn auto-post off on revoke.

**Decision** (the user, 2026-11-12).
- **`pms_review.switch_off(db, tenant_id, interface, actor)`**, called in the revoke's own
  transaction by both revoke paths, **but not by `api_keys.issue`**: replacing a key keeps the
  PMS on.
  - **Its open days close.** Every `received` or `pending_review` day of this BU × PMS becomes
    `rejected` with `pms_switched_off` and "Switched off in Carmen's PMS setting.", and its
    `review_payload` is cleared, as every closed day's is.
    - The PMS is matched on the event id's PMS part (`lower(split_part(event_id, '/', 2))`).
      That covers a hook's casing and Carmen's list's alike (`HotelTime` / `Hoteltime`), and
      unlike `LIKE` it cannot read a `_` in a name as a wildcard.
    - **A day a reviewer is approving right now** (an active claim, `REVIEW_CLAIM_TTL`) is left
      to finish, the same rule a repeat hook follows.
  - **Its auto-post goes off.** Switching back on (a new key) starts with every day waiting for
    a person.
- **The closed days show under Not posted.** They are `rejected`, and `reviewReasons`
  `pms_switched_off` reads "Switched off in Carmen's PMS setting", so the BU sees which days to
  post by hand. There is no fix button: switching back on is done in Carmen.
- **No live key, no automatic post.** `_process` checks for this BU × PMS's live key first,
  before any Carmen call or AI. A day without one closes the same way (`rejected`,
  `pms_switched_off`). `_requeue_ready_days` only re-sends days of a PMS that has auto-post on
  **and** a live key.
- **The admin revoke** answers `closed_days` and records it in the audit's `after_value`, and its
  dialog says a PMS key's revoke switches the PMS off. Carmen's `DELETE /keys` still answers
  `204`, and the count goes to the log.

**What did not change.**
- No migration: `status` and `reason_code` are free text.
- Mappings already approved stay in Carmen's table. They are Carmen's, and the BU can post by
  hand through Carmen's engine with them.
- The BU's stored Carmen credential stays: email automation may share it.

**Consequences.**
- **Switching back on** (Generate key) starts with auto-post off. The sweep opens yesterday's day
  again, and the days closed by the switch-off stay closed unless Carmen sends a hook for one
  (a repeat hook re-reads any day not posted).
- **Accepted:** a worker that passed the live-key check an instant before the revoke can still
  post that one day. The window is seconds wide, and a second post through Carmen's engine
  answers "already posted".
- **Carmen's PMS setting screen** needs a "stop using" action that calls `DELETE /keys`. Turning
  auto-post off is not that: the PMS keeps running and every day waits for a person.
  `PMS_INTEGRATION.md` §2 says so.
- **Amended 2026-11-17:** that action is `AiPost` Manual, and its Save calls `DELETE /keys` every
  time. So `DELETE /keys` answers `204` whenever the PMS is off afterwards: also with no key to
  revoke (never generated, already off) and for a BU we never saw (token proven, nothing
  created). It used to answer `404` and `400` there, which Carmen would have had to read as
  success. Carmen had not built the call yet, so nothing depended on the old codes.

## 57. The AI's pick a department forbids keeps its account; blank rows are asked again (2026-11-13)

**Status: built** (branch `feat/pms-ai-every-row`).

**Why.**
- On QA carmencloud (2026-11-13), three parked days had **31 new rows with no pick**: Cloudbeds
  28 of 78, HotelTime 2 of 35, Comanche 1 of 21.
- **Every one was an answer the AI gave and we threw away.** It paired department 103 with a
  balance-sheet account (A/R City Ledger, Output Tax) that 103's `DefaultAccount` list does not
  allow, and `_validate_codes` dropped the account and kept the department.
- When the AI call failed outright (OpenRouter refusing, out of credit, two unusable answers),
  the day parked with no picks and nothing asked again: the reviewer picked every account by
  hand.

**Decision** (the user, 2026-11-13).
- **A forbidden pair keeps its account and moves department** (`mapping._home_dept`): the
  department this BU's own Carmen table uses most with that account, else GEN if GEN allows it,
  else the account is dropped as before. The same applies when the AI named no department, or
  one not in the list.
- **Rows still blank are asked once more, at once**, alone, told why their answer was refused:
  - "department 103 does not allow account 2150001", followed by what 103 allows;
  - "account … is not in the chart";
  - "no answer".

  One extra call, only when blanks remain. Not after a whole-call failure, which the sweep
  handles.
- **The sweep asks again** (`process._resuggest_blank_days`, before the requeue):
  - every parked day with blank rows, hourly, at most 3 times (`AI_RETRY_EVERY`, `AI_RETRIES`),
    counted in the payload (`ai_retries`, `ai_at`);
  - only the rows without a usable pick (`with_carmen_keys(carmen_blanks=False)`), against
    Carmen's table as it is now;
  - a try counts whatever happens (no credential, Carmen unreadable, LLM down), so a day nothing
    can help is not asked every ten minutes;
  - a day a reviewer is approving (an active claim) is left alone.
- **PMS only.** `_validate_codes` is shared with the Credit Card wizard and does not change.
- **No UI change.**

**What did not change.**
- An AI pick still waits for a person (`mapping_guessed`), so none of this posts anything, and
  auto-post (#24) is unaffected.
- A person's picks are never in the payload (they travel with Approve), so a retry never
  replaces one.

**Consequences.**
- **A day parked before this change has no `ai_retries`:** the first sweep after deploy asks
  again for its blank rows. That includes QA's test days.
- **At most 12 calls for a day nothing can place:** 3 per ask (2 tries + the second ask), and
  3 retries. Each call is the suggestion model, not charged to the BU.
- **Not done: a default (suspense) account.** With OpenRouter down and nothing in the BU's
  table to follow, a row stays blank for the person. An invented account would let Approve post
  a wrong one.
- **Suite 2 counts LLM calls (`llmWant`):** a test day with blank rows now makes a second call.

## 58. A day is one row whatever its PMS name's casing (2026-11-13)

**Status: built** (branch `fix/pms-hook-casing`).

**Why.**
- #44 accepted that `event_id` keeps the hook's casing (`Comanche` / `COMANCHE` would be two
  days), on the ground that Carmen sends one casing.
- **Since #55 two writers spell it:** the 06:00 sweep stores the day as Carmen's
  `interfaceThirdParties` spells the PMS (`Hoteltime`), and a hook as Carmen's hook does (or our
  own test hook: `HotelTime`).
- The sweep already ignored case when it looked for a hooked day. **The hook did not:**
  `store_day`'s insert conflicts only on the exact `event_id`.
- Suite 3 (2026-11-13, F-03/W-03) saw a hook after the sweep store a second day. The queue
  listed 12/11/2026 twice. The engine would answer the second post "already posted", so no
  second JV, but two reviews of one day.

**Decision** (the user, 2026-11-13).
- **`process.store_day` skips the insert when the BU already holds the day in any casing**
  (`INSERT … SELECT … WHERE NOT EXISTS (… lower(event_id) = lower(:event_id))`, plus the old
  conflict guard). It is the one function both the hook and the sweep store through.
- **The hook's repeat path finds that row the same way** (`lower(event_id)`), so a repeat hook
  in another casing is a `200 duplicate` that re-reads the stored day.
- **No migration.** The stored `event_id` keeps the casing it was first written in, and nothing
  renames days already stored.

**Consequences.**
- One BU × PMS × date is one queue row, from either way in.
- Two rows a BU already holds in different casings (from before this) stay two: the hook updates
  both rows' `updated_at` and re-reads the first one it finds. Seen only on test BUs.

## 59. A day closed while it is processed stays closed (2026-11-13)

**Status: built** (branch `fix/pms-closed-while-processing`). Tightens #56.

**Why.**
- #56 accepted that a worker past the live-key check could still act on a day being switched
  off, and called the window "seconds wide".
- With real data a day takes about 20 s (Carmen's preview, then the AI).
- Suite 2 (X-03, 2026-11-13) caught it: `switch_off` closed a day the sweep was reading, and the
  worker's park wrote it back to `pending_review`.
- The cause: `_write` updated by id alone, whatever the day had become meanwhile.

**Decision** (the user, 2026-11-13).
- **A worker's write lands only while the day is still `received`** (`_write`, `open_only`):
  park, retry, wait for data, give up, close as switched off.
  - If `switch_off` (or anything else) closed the day meanwhile, that close stands and the
    worker's result is dropped and logged.
  - The day's outcome reads `closed`.
- **A post Carmen has made is always recorded** (`open_only=False`). The row must say there is a
  JV; "switched off" would invite posting the day again by hand.
- **The key is read again right before `post_day`** (`_switched_off`, the same close as at the
  start). A revoke while the day was read no longer ends in a JV.

**Consequences.**
- What is left of #56's window is Carmen's post call itself, about a second.
- A day closed while it was read shows under Not posted as switched off, and nothing reopens it
  but a hook after the PMS is switched back on (as #56).

## 60. Every post says forceUpdate=true; Carmen's AiPost and AiKey (2026-11-17)

**Status: built** (branch `fix/pms-force-update`).

**Why.** Carmen (2026-11-17) gave each GL interface two settings, stored in its config:
- **`Configuration.AiPost`:** Manual, Review or Auto.
- **`Configuration.AiKey`:** the key our `POST /keys` returned.

`interfacePostGL` gained a `forceUpdate` query flag and an `infData` answer. We probed on Carmen
dev (carmencloud, a web JWT to read the setting and void). Every JV we made was voided at once;
the tables were put back.

| AiPost | Post with no `forceUpdate`, or `false` | Post with `forceUpdate=true` |
|---|---|---|
| **Review** (Comanche, HotelTime) | `Code -1` "Posting to GL '<code>' is in review mode.", `infData` = one row per key (Code, Description, DeptCode, AccCode, AccDesc), **no JV and no engine check**: the day Carmen refuses (ask K, 2024-07-01) came back with `infData` and an empty `ErrorList` | the real engine: posted (JV 1659, then 1660 after a void), refused (K's "no DrCr" `ErrorList`), or `-500` |
| **Auto** (Cloudbeds) | **posted** (JV 1661): `false` does not hold a post here | posted (JV 1662) |
| **Manual** (GuestlinePMS) | not testable yet: no data, and not in `interfaceThirdParties` | — |

Other findings:
- A preview with `forceUpdate=true` posts nothing.
- A day whose JV was voided posts again.
- **Our post said nothing.** So every Approve and auto-post on a Review interface parked
  `carmen_rejected` "is in review mode", and posted nothing.

**Decision** (the user, 2026-11-17).
- **`post_pms_gl` always sends `forceUpdate=true`.** It is safe in every mode, every caller means
  to post, and the review is ours.
- **Not done: a dry-run before Approve with `forceUpdate=false`.** Review mode runs no engine
  check, and on Auto `false` posts.
- **Not done: `infData`.** It is the preview we already read (#54).

**Consequences.**
- **`AiPost` and our `auto_post` (`pms_settings`) overlap and disagree today.** Cloudbeds is Auto
  in Carmen and off with us; Comanche is Review in Carmen and was on with us. Ours still decides
  whether a day posts unattended. The menu token cannot read `AiPost` (ask O), so aligning them
  is a question for Carmen.
- **`AiKey`: since 2026-11-16 Carmen's hook sends that key** (ask H done on Carmen's side). Every
  hook since got 401 `revoked key`, because our own QA scripts regenerated carmencloud's keys on
  2026-11-12. The fix is Carmen pressing Generate key once per PMS, and no script of ours ever
  issuing a key for a BU Carmen has wired.

## 61. A PartnerApi day is never read from the Data Bank (2026-11-17)

**Status: built** (branch `fix/pms-partner-no-databank`).

**Why.** Carmen listed GuestlinePMS (`From: PartnerApi`) on carmencloud and pressed Generate key
(2026-11-17, 13:23 ICT). The sweep opened its 16/11 at 13:30, and the day stopped at once:
`databank_unreachable`, Carmen's own words *"Unexpected character encountered while parsing
value: <"*.
- `GET /api/interface/PMS/GuestlinePMS/Daily/Date/2026-11-16` answered **500**. The same read
  had answered an empty 200 at 13:27, and 14, 15 and 17/11 still do.
- Between the two, our probe had asked Carmen's engine to **preview** 16/11. For a PartnerApi
  PMS the engine fetches the day from the PMS itself (Guestline answers XML, hence the `<`) and
  keeps what it fetched where its own Data Bank read cannot parse it.
- A preview by date alone, with no Data Bank id, still answered the day's 32 rows.

So a PartnerApi day failed on its Data Bank read at every attempt after its first preview, and
became `failed` after three. #53 had already said such a PMS posts by date alone; the code still
read the Data Bank first, which was harmless until Carmen began leaving that row.

**Decision.**
- **`Section.partner`** (from `From`, in `find_section`). **`_process` skips the Data Bank read
  for it:** no `databank_unreachable`, no `day_not_found`, `databank_id` stays null, and the
  preview and the post send the date alone (`_engine_body`).
- `pms_probe.py` does the same, and says so with a PASS line.
- CarmenApi PMSs are unchanged: their Data Bank row is what the hook announced.

**Consequences.**
- A broken Data Bank row of Carmen's (ask T) no longer reaches us. Carmen's GET still answers
  500 for such a day, which is Carmen's to fix.
- **Parked (the user, 2026-11-18):** asks T and Q are a risk on Carmen's side with no effect on
  our processing, which reads neither the Data Bank of a PartnerApi day nor any `FileData`. Not
  pursued for now. What remains: Carmen's Data Bank screen of a GuestlinePMS day breaks after
  our preview (in production too), and Comanche/Cloudbeds rows cannot be searched or deleted.
- Approve already posts with the stored `databank_id`, which is null for these days.

## 62. A post says forceUpdate=false first; true only after Carmen's review-mode answer (2026-11-17)

**Status: built** (branch `test/pms-full-verify`). Amends #60.

**Why.** Suite 1 on main approved the second tenant's Comanche 2024-09-01, a day Carmen had
posted itself (JV 36). It expected Carmen's `-200 Already Posted`; Carmen posted it again as
JV 1683 and **voided JV 36**. Probed on test.PMS 2025-10-21 (every JV voided after):

| Call | Carmen's answer |
|---|---|
| `forceUpdate=true` | posted, JV 1684 |
| `true` again | posted, JV 1685; **JV 1684 voided** |
| `false`, or no flag | `303 Code -200 "Already Posted."` |

So `true` is Carmen's "post it again", not only "confirm the review". #60 sent it on every
post, which lost Carmen's duplicate guard: Approve (or auto-post) of a day someone had already
posted in Carmen voided their JV and posted ours.

**Decision** (the user, 2026-11-17).
- **`post_pms_gl` sends `false` first.** An already-posted day answers `-200`, which `post_day`
  already reads as `already_posted`.
- **Only Carmen's review-mode answer** (`Code -1` whose message says "review mode": nothing
  posted, nothing checked) is sent again with `true`. Another `-1` is not forced.
- **Accepted for now:** on an interface Carmen holds in review mode, a day Carmen already posted
  is posted again, since review mode runs no check and `true` re-posts. Carmen to separate the
  two meanings (ask U).
- **Parked (the user, 2026-11-18):** ask U is not taken to Carmen for now. The risk stays
  accepted and is written where it bites: `post_pms_gl`'s docstring and FRD-11 §11.1.

**Consequences.**
- One extra call per post on a review-mode interface.
- **JV 36 on carmencloud dev stays void.** Reported to Carmen; Carmen decides (the user).
- TC-PMS-35 (FRD-11 §13.4): an already-posted day on a non-review interface answers
  `already_posted`, and Carmen's JV stays.

## 63. pms_events: reviewer and error text scrubbed at 90 days, rows kept (2026-11-18)

**Status: built** (branch `fix/pms-retention-token-health`).

**Why.** `pms_events` had no retention. A day kept who reviewed it (`reviewed_by`,
`reviewed_by_name`) and its `error_message` for ever, and on a rejected day that is the reason
the reviewer typed. It was an open item of CA-119 since the first cut ("the period is
undecided").

**Decision** (2026-11-18, the user approved the plan).
- `fn_scrub_old_pms_events()`, run daily by `pms-events-scrub` at 03:55 UTC, blanks those three
  columns 90 days after the row last changed (`coalesce(updated_at, created_at)`).
- 90 days is the email ledger's window (`20260923000000_email_documents_retention.sql`): the two
  sit side by side in one queue.
- A `pending_review` day is never touched.
- **No row is deleted**, unlike the email ledger. One row per BU × PMS × day is small; it is the
  record that the day posted (`status`, `jv_no` and `reason_code` stay); and its `event_id` keeps
  a late repeat hook a duplicate.
- `review_payload` needs nothing: every terminal transition clears it already. The hook payload
  names no person.

**Consequences.**
- A posted or rejected day older than 90 days shows no reviewer, as an email row already does.
  The queue said "Posted automatically" for such a row, email or PMS, which was false: it now
  reads `reviewed_at` (kept, and written only by a person) and says "Reviewed and posted".
- Same branch: the daily token check (`email-token-health`) also re-proves the credential of
  every BU with a live PMS key, email on or not. A PMS-only BU's days stopped by a passing
  refusal now wake without a settings save (`_wake_for_new_credential`).

## 64. A settings save is judged against what is stored (2026-12-29)

**Status: built** (branch `fix/email-settings-audit`).

**Why.** `PUT /api/v1/carmen/settings` replaces everything, and checked only the payload. An
audit of the settings page found two faults with that one cause:

- **A stale copy won.** Two people, or one person with two tabs, open the page. The second
  save carries the rule list as it was when that tab opened, so it erased the first one's rule
  and its PDF password, with no message.
- **What was already stored was refused.** A BU whose package lapsed could not change
  anything, not even switch a rule off. A KBANK settlement rule saved before `merchant_id`
  existed (2026-10-05) blocked every edit to every other rule.

**Decision.**
- **`version` on the read, optional on the write.** It is `settings_saved_at`, which has one
  writer (#46), so there is no migration. A mismatch is `409 settings_changed` and nothing is
  written. The row is read `FOR UPDATE`, so two saves with the same version cannot both pass.
  Leaving it out means no check, so Carmen changes nothing.
- **Only a change is validated.** A rule sent back as it is stored skips its checks. Switching
  it off is always allowed. Switching it on is a change and must pass.
- **The package gates off→on only.** The poll checks it again for every message (FR-10), so a
  lapsed BU still reads nothing.

**Not done: merging the two edits.** A merge needs a rule for each way two edits can clash, for
a screen a BU opens a few times a year. Reload and redo is enough.

**Consequences.**
- Two people adding the first settings of a new BU at the same moment have no row to lock. The
  `tenant_id` primary key lets one in and the other gets an error, as before.
- The check digit, the bank's own tax ID, the address format and the duplicate-bank rule still
  apply to every save.
