# Carmen ↔ OCR — Email Automation Integration Contract

> **Status: Part A (§1–§2) is settled, built and live-tested. Part B (§3, webhooks) is
> still a proposal and nothing in it has been built.**
> Everything in Part A will not change without notice here. §5 is the short list of what we
> still need from Carmen. None of it blocks the settings API, which works today.
>
> **2026-08-10: one breaking change to Part A, and this is the notice.** Requests name the
> BU with `uri` (the full origin you already send to `/auth/exchange`) instead of `host`.
> Nothing else moved; see §1.
>
> **2026-10-01: PROPOSED, awaiting the Carmen team's agreement: the settings screen moves
> into the OCR app.** Carmen stops building a settings form. Its menu instead mints a fresh
> posting credential on every open and passes it in the SSO link it already uses for the
> queue, pointed at our `#/CreditCardOCR/email-settings` (§2.8). Carmen still decides **who** may open that screen, by
> who it shows the menu item to; nothing else is checked twice. The API in §2 does
> not change; what changes is which client calls it. Every section touched is marked
> *(proposed 2026-10-01)*.
>
> **Our half is built.** `#/CreditCardOCR/email-settings` is the customer's screen, and every settings
> button in the OCR app opens it in the same tab (*Reconnect* included). What waits on the
> Carmen team is the menu item (§2.8, §5 A). Until the
> menu ships, a BU reaches the page through a fix button or a link from support.
>
> Companion documents: [email-automation/](email-automation/README.md) (our own engineering
> docs: architecture, data model, operations, decision log), [Security_Trust_Overview.md](Security_Trust_Overview.md).
> The v1 pilot design (own admin UI, `email_flow_*` tables) is superseded and lives only on
> the unmerged `feat/email-flow` branch. Its *approval step*, however, came back on
> 2026-08-28 in a different form. See §0.2 below and
> `email-automation/06-decision-log.md §18`.

---

## 0. What this is

Banks email commission / fee reports to hotels. Today a user downloads the file and
uploads it into the OCR wizard by hand. In this version the customer sets up **one
auto-forward rule** in their mailbox and everything after that is automatic:

```text
Bank ──mail──> Customer mailbox ──┬── auto-forward rule ──┐
                                  └── forwarded by hand ──┤
                                                          ▼
                                              OCR ingest (AIAGENT+<tag>@…)
                                                          │
                                 the tag names the BU → the bank rule admits the file
                                        → extract → the tax ID confirms the BU
                                        → build the JV → post to Carmen
                                                          │
                                        webhook: Carmen learns the outcome
```

The three things that make this different from the pilot:

1. **Approval is a per-BU switch, not a fixed step.** A BU starts with review on: the
   document is read, mapped and queued in the OCR app, and posts only when someone
   approves it. They turn review off (`auto_post`) once the queue has earned it, and from
   then on a document we read with **nothing to flag** posts automatically. A document we
   read with a warning, a guessed GL mapping, amounts that do not reconcile or no document
   number still waits for a person, under either setting. See §0.2.
2. **Settings live in the OCR app, opened from Carmen** *(proposed 2026-10-01; until then:
   "Settings live in Carmen")*. The customer reaches the settings from Carmen's menu, which
   opens our `#/CreditCardOCR/email-settings` with the same SSO link that opens the queue. That screen is
   the only settings UI for this feature. Carmen keeps two jobs: decide who may open it, and
   mint the posting credential (§2.6, §2.8). The review queue (§0.2), the GL mapping and the
   settings are then all in one app.
3. **Carmen is notified by webhook**, so it can react without polling us.

### 0.2 Where the human sits (2026-08-28, narrowed 2026-09-04)

Between "we read it" and "it posts". Always, when `auto_post` is off, which is the default
and how every BU starts. With it on, for any document the reading had something to say
about. `auto_post` skips the approval of an **ordinary** document, never of a doubtful one.
The test is the queue's own reason column being empty, which it prints as *Ready to post*.

```text
forwarded mail → we read it → GL mapping → [ queued for approval ] → post to Carmen
                                                    ▲
                                     #/CreditCardOCR in the OCR app
```

- The queue is the **Credit Card module's landing page** in the OCR app, so Carmen's
  existing SSO deep-link opens it. The manual scan wizard moved one level down, to
  `#/CreditCardOCR/manual`; nothing about that wizard changed.
- The reviewer can correct the header, the line items, the GL mapping and whether the
  input-tax record is written, then posts with one click. What they see is what posts.
- Rejecting is terminal and does **not** refund the document. The extraction ran, which
  is what was charged for.
- Nothing about the JV payload, the endpoints Carmen calls, or the settings contract
  changes. This is a pause in our pipeline, not a change to yours.
- While review is on, `document.posted` (§3.3) would fire on approval rather than on
  arrival. It is still unbuilt.

### What the customer does (the whole setup)

1. Turn on Email Automation (only available with an active monthly package). Proposed
   2026-10-01: from Carmen's menu, which opens the settings screen in the OCR app.
2. Copy the forwarding address the settings screen shows them, and either set an auto-forward rule in
   their mailbox, or simply forward the bank's mail to that address by hand whenever they
   receive one. Both work, and they can mix the two.

That is the entire customer-facing setup. Everything else (tax ID, GL mapping,
bank rules) comes from data Carmen already holds or the customer has already
configured in the OCR app.

### 0.1 The two arrival modes

Both are supported, but they carry different amounts of information and the system
compensates differently. Carmen does not need to configure anything per mode. This
section exists so the behaviour is not surprising.

| | Auto-forward | Manual forward |
|---|---|---|
| Sender of the mail we receive | the bank | the employee who forwarded it |
| Which BU it belongs to | **the `+tag` in the address it was sent to** | **the same `+tag`** |
| Where we read that tag | the `Delivered-To` header | the same header |
| Which bank issued it | matched from the sender address | **detected from the document itself** |
| Tax ID on the document | checked against the BU's register | checked the same way |

Four consequences worth stating plainly:

- **The address is what identifies the BU, and it works for both modes.** On an
  auto-forward the tag survives in the delivery headers; on a manual forward the employee
  *types* the destination, so it is whatever the settings screen told them to send to. Each BU
  gets its own address (see §2.5).
- **The tax ID is the second check, not the routing key.** The address says who owns the
  mail; the tax ID printed on the document says who owns the document. If they disagree,
  the document is parked rather than posted (§2.4). It costs an LLM call to read, which is
  why it cannot be the thing that identifies the owner in the first place.
- **A document forwarded twice is not *posted* twice.** If the same report arrives both
  automatically and by hand, the second one is recognised by document number and rejected
  as a duplicate, but it **is** charged, because recognising it required reading it. The
  duplicate can only be spotted after the document number has been extracted, so the LLM
  call has already happened and been billed to us. Tell customers to pick one arrival mode:
  auto-forward *or* manual forward, not both. A redelivered copy of the *same* message is
  still free. That one is caught by message ID, before anything is charged.
- **Mail to an address we cannot resolve is dropped before it costs anything**: no LLM
  call, no ledger row, no credit, no JV. There is nobody to report it to either, which is
  the accepted trade (§2.5).

> **DKIM is not checked.** An earlier version of this document said the bank's DKIM
> signature "survives, and we check it" on auto-forwarded mail. It never did, and this
> corrects the record. The signature is broken by a manual forward in any case, so it
> could only ever have covered one of the two modes; the per-BU address now does the work
> it was being credited with. If we implement it later it will be a read of the
> `Authentication-Results` header the receiving mail server stamps, and this section will
> say so.

---

## 1. Identity

A **tenant** in the OCR system is the pair `(host, bu)`:

| Field | Meaning | Example |
|---|---|---|
| `host` | hostname of the customer's Carmen instance | `hotelgroup.carmenwork.com` |
| `bu` | business-unit code, lowercased | `hq`, `bkk01` |

This is the same pair `POST /api/v1/auth/exchange` already resolves today, so a BU that
has ever logged into the OCR app already exists on our side. There is no separate tenant
id for Carmen to store (we return ours for logging convenience, but Carmen never needs to
send it back).

**Name it with `uri` + `bu`, the way you already do at login.** Every request in §2 carries
`uri`, the full origin (`https://hotelgroup.carmenwork.com`) and the same value Carmen sends
to `/auth/exchange`. We take `urlparse(uri).hostname` from it. That is the identical
derivation `/auth/exchange` ran when it created the tenant row, so the two always agree, and
Carmen has one value to pass around instead of two spellings of it. Scheme, port, path and
casing are ignored. Responses still report the stored `host` + `bu` pair, so one tenant has
one identity no matter how a request spelled it.

> **Changed 2026-08-10 (breaking).** §2 used to take a bare `host`. It now takes `uri` and
> `host` is no longer read. Sending only `host` is a `422` (`uri` missing).

**Naming convention:** our JSON is `snake_case`. Carmen's existing API is `PascalCase`.
We follow each side's own convention rather than mixing.

---

## 2. Part A — Settings API (Carmen → OCR)

> Every route below is live and has been exercised end to end against a Carmen dev
> instance, including each error case quoted here.
>
> **This section is the reasoning. For the reference a developer codes against, hand them
> [CARMEN_API_SPEC.md](CARMEN_API_SPEC.md)**. It lists every endpoint with its fields, response and
> error table, in Thai. The machine-readable version is the OpenAPI document the service
> publishes at **`/docs`** (`/openapi.json`).

### 2.1 Authentication — **settled: the user's own Carmen token. No key.**

Whoever calls already holds the logged-in user's Carmen token: your menu when it mints the
posting credential (§2.8), and our settings screen, which receives it in the SSO link. Send it:

```http
PUT /api/v1/carmen/settings
Authorization: <the user's Carmen token>
Content-Type: application/json
```

**There is nothing to issue, deliver, store or rotate**, for any number of installations.
That is the point. Every customer runs their own Carmen, so an API key would have meant one
key per installation, handed over out-of-band, kept in a secret manager, and re-done for
every new customer: unbounded manual work on both sides, forever. The 101st customer now
needs no action from anyone.

**How we know the token is genuine:** we call
`GET {host}/Carmen.API/api/interface/department` with it before doing anything. Your Carmen
answers `200` or `401`; that is the whole check. This is not a new mechanism. It is exactly
what `/auth/exchange` has done for every OCR wizard user since day one.

**What that buys beyond convenience.** `uri`/`bu` in the payload stop being a claim we have
to check and become the thing the token is *verified against*: acting on a host means holding
a credential that host's own Carmen accepts. Since one host is always one corporate group, a
valid token for host X may manage any BU under X. That is the ownership boundary, and the
same thing a host-scoped key would have granted.

Sending the origin as `uri` does not weaken that. It is parsed into a hostname and used only
to find the tenant row; the origin the token is then verified against is read back off that
row, so `tenant.host == hostname(uri)` holds by construction, and where it cannot, the
lookup is a `400` before anything is sent anywhere.

| Status | When |
|---|---|
| `401` | header missing or malformed; or Carmen rejected the token → **re-login**, do not retry |
| `502` | we could not reach that Carmen to check → **transient**, retry |
| `429` | more than 20 requests a minute from one IP (each one costs an outbound call to you) |
| `400` | unknown `(host, bu)` — that BU has never signed into the OCR app, or `uri` names a host we have no tenant for |
| `409` | tax ID already registered to another BU (§2.4), with `errors[]` naming the field; or `code: settings_changed`, someone saved after your copy was read (§2.3, only when you send `version`) |
| `422` | per-field validation, see the `errors[]` shape |

**Please treat `401` and `502` differently on screen.** One means the user's session
expired, the other means their own server is unreachable. Blaming the customer's login for
our inability to reach their host is the confusing case worth avoiding.

`Bearer <admin jwt>` is also accepted; that path is ours, for operators fixing a customer's
settings without asking them for a token.

> Nothing needs to be exchanged out-of-band any more. The webhook secret in §3.4 is now the
> only shared secret in this integration.

### 2.2 Read current settings

```http
GET /api/v1/carmen/settings?uri=https%3A%2F%2Fhotelgroup.carmenwork.com&bu=hq
```

```jsonc
{
  "host": "hotelgroup.carmenwork.com",    // the stored pair, always — not the spelling sent
  "bu": "hq",
  "version": "2026-12-29T08:15:00+00:00", // opaque; null = never saved. Optional on a write — §2.3
  "enabled": true,
  "auto_post": false,                     // false = every document waits for a human — §2.7
  "entitled": true,                       // active monthly package — authoritative
  "ingest_address": "AIAGENT+a1b2c3d4@carmensoftware.com",  // per BU, null until enabled — §2.5
  "tax_ids": ["0105536000127"],
  "rules": [
    {
      "id": "b3f1…",
      "bank_code": "KTC",                 // null = "Other" (generic prompt + auto-detect)
      "bank_label": null,                 // display name, used when bank_code is null
      "bank_sender_email": "no-reply@ktc.co.th",
      "filename_patterns": ["MDR", "Commission"],  // required, ≥1 — see §2.3
      "has_password": true,               // never the password itself
      "is_active": true,
      "doc_type": "fee_invoice"           // "fee_invoice" | "ar_reconcile" — §2.9
    }
  ],
  "status": {                             // read-only, for Carmen to display
    "documents_total": 128,
    "last_received_at": "2026-07-30T09:12:00Z",
    "ready": true,                        // false = something below blocks ingestion
    "blockers": []                        // e.g. ["no_tax_id", "not_entitled", "no_rule"]
  }
}
```

### 2.3 Write settings

```http
PUT /api/v1/carmen/settings
```

```jsonc
{
  "uri": "https://hotelgroup.carmenwork.com",   // the origin sent to /auth/exchange — §1
  "bu": "hq",
  "version": "2026-12-29T08:15:00+00:00", // OPTIONAL: the one your GET returned
  "enabled": true,
  "auto_post": true,                      // OMIT = keep what is stored — §2.7
  "tax_ids": ["0105536000127"],           // REQUIRED — see §2.4
  "rules": [
    {
      "bank_code": "KTC",                 // the rule's identity — required
      "bank_sender_email": "no-reply@ktc.co.th",   // optional hint, see below
      "filename_patterns": ["MDR", "Commission"],  // REQUIRED, at least one
      "pdf_password": "1234",             // write-only: omit = keep, "" = clear
      "is_active": true,
      "doc_type": "fee_invoice"           // OMIT = keep — §2.9
    }
  ]
}
```

- The payload **replaces** the BU's rule list (send the full list, not a delta).
- **`auto_post` is the one field that does not.** Omit it and the stored value is kept;
  send `true`/`false` and it is written. Everything else here is replace-on-write, so a
  client that does not know the field would otherwise switch review back on for a customer
  who had deliberately turned it off. See §2.7.
- **`version` is optional and guards against a stale copy.** Because a write replaces the
  whole list, a screen opened before someone else's save would erase it. Send back the
  `version` your `GET` returned and such a write is a `409` with `code: settings_changed`,
  nothing saved. Leave it out and there is no check, as before (2026-12-29).
- **A write is refused only for what it changes** (2026-12-29). A rule sent back as it is
  stored is not validated again, so a rule from before a check existed does not block an
  edit elsewhere. It can be switched off, but not on again until it is valid.
- **`filename_patterns` is required and decides whether a document is processed at all.**
  Each entry is a case-insensitive **substring** of the filename (`MDR` matches
  `2026-08_MDR_report.pdf`), and **any one entry matching is enough**. An attachment that
  matches no rule of this BU is **never scanned**. It is recorded in the BU's document
  history with `no_rule_match` and costs the customer nothing.

  Please present this to the user as **"start broad, narrow later"**, which is the
  opposite of how an optional filter is normally presented. `.pdf` accepts every PDF from
  that bank and is the intended escape hatch. It is a list because banks alternate names
  between sends (`MDR_…` one month, `Commission_…` the next) and employees rename files
  before forwarding, so one pattern forces a choice that will eventually be wrong.
- A rule is keyed by **`bank_code`**, not by the sender address. Manually forwarded mail
  arrives from an employee, so the issuing bank is detected from the document itself; the
  sender address is only a fast path for automatically forwarded mail. `bank_sender_email`
  may therefore be `null`, and a BU that only ever forwards by hand never has to fill it in.
- **A rule identifies a bank, never a BU.** "`no-reply@ktc.co.th` sends KTC fee invoices" is
  equally true whoever the document belongs to. Ownership is the address's job (§2.5),
  confirmed by the tax ID (§2.4); a rule decides whether the attachment is a document at
  all, and carries that bank's patterns and PDF password.
  Since 2026-09-03 it does **not** pick the extraction prompt or the stored `bank_code`:
  the document names its own issuer and the rule's bank is only the fallback for one that
  cannot be read (decision log #21). A pattern broad enough to catch another bank's files
  is therefore safe. It costs a warning on the review row, not a wrong vendor.
- `pdf_password` is accepted on write, stored encrypted, and **never returned** by any
  endpoint. Reads expose `has_password: true/false` only. Only **this BU's own** passwords
  are ever tried on its files; they are tried in turn because two overlapping rules can
  leave the issuing bank ambiguous.
- A rule matches only when **both** its conditions hold. Mail from KTC's address carrying
  a file that only the BBL rule names is stopped, not scanned as KTC. A sender that matches
  no rule leaves every rule eligible, so manual forwarding (which never carries a bank's
  address) still works.
- **`owner_emails` is an optional second layer, and empty is the default.** Empty accepts
  any sender. Non-empty means a message must carry one of those addresses in `From`, `To`
  or `Cc`, or its attachments are recorded `sender_not_allowed` and never scanned. It is
  **not** the routing key and cannot become one: those three headers are written by
  whoever composed the message, while the `+tag` is written by a mail server (§2.5). What
  it catches is accidents, such as a personal Gmail forwarding a document or someone outside
  the accounting team. It does not catch an attacker who already knows the tag.

  Present it as **"leave empty unless you want it"**, and warn about the one way it bites:
  the two arrival modes put the customer in *different* headers. An auto-forward has the
  mailbox in `To:`; a manual forward has the employee in `From:`. Registering only the
  mailbox refuses every hand-forward, so both belong in the list.
- Supported `bank_code` values: `GET /api/v1/carmen/bank-codes`, the same `banks`
  registry the OCR wizard reads, so a bank added there needs no change here. `null` is
  always valid and means "anything else". A `bank_code` (including `null`) may appear
  in **at most one** rule per BU. A second one is rejected with `422 duplicate_bank`.

Errors are returned as `422` with a per-field list so Carmen can render them inline:

```jsonc
{ "errors": [ { "field": "tax_ids[0]", "code": "invalid_checksum",
                "message": "Tax ID checksum does not match" } ] }
```

### 2.4 Tax IDs — required, and why

**The BU's 13-digit tax ID must be set before Email Automation can be switched on.** It is
the **second** of the two signals that decide where a document is posted: the address it
arrived at says who owns the mail (§2.5), and the tax ID printed on the document says who
owns the document.

Two signals exist so that they can disagree. Money in the wrong company's general ledger
is the one failure unattended posting cannot recover from, and no email-level check can
detect it, because a correctly-addressed mail can still carry the wrong company's invoice, e.g.
when an employee forwards the wrong message. So:

- A document carrying a tax ID **registered to a different BU** is parked, not posted, with
  `reason_code: tax_id_mismatch`. It is charged, because the tax ID is only knowable after the
  document has been read.
- A document carrying **no recognised tax ID** still posts. Some fee invoices never print
  the buyer's TIN, and refusing those would break legitimate documents to catch nothing.
  The address already established the owner.

Rules for the value itself:

- Send **all** tax IDs that legitimately appear on this BU's bank documents (several
  branches or legal entities under one BU is fine, since it is a list).
- Format: 13 digits, no dashes or spaces. We validate the standard check digit and
  reject a malformed value at write time rather than silently at 3am.
- A tax ID may belong to **only one BU across the whole system**. A second BU claiming
  the same number is rejected with `409`. Please surface that error to the user, because it
  usually means a copy-paste mistake.
- **A bank's own tax ID is rejected** with `422 reserved_tax_id`. This is not a hypothetical
  mistake. The user is looking at a bank invoice to find "the tax ID", and the bank's is
  printed on the same page, often one line away. Accepted, it would make every document
  that bank issues look like a conflict.
- **We would like Carmen to fill this automatically from its company master** rather
  than asking the user to type it. It is data Carmen already holds, and a typed number
  is a number that can be typed wrong.

> **Request to the Carmen team:** confirm which field in Carmen's company/BU master
> holds the tax ID (and branch, if separate), so we can agree the mapping.

### 2.5 The forwarding address — **settled: one address per BU**

`GET /settings` returns `ingest_address`. The settings screen **displays that string** and tells
the customer to forward their bank mail to it. That is the entire integration for this
section. Carmen needs to do nothing beyond showing the value.

```text
AIAGENT+a1b2c3d4@carmensoftware.com
        └── issued per BU, once, when the feature is first switched on.
            null until then. Do NOT cache it across BUs.
```

**The BU is identified by the tag in the address the mail was delivered to.** It is read
from the message's delivery headers, which costs nothing, so the owner (and therefore the
document credit, the audit row and the cost record) is known **before** anything is read
by a model.

This reverses an earlier decision, and the reasoning is worth recording because it was
wrong on a point of fact. A previous version of this document dropped the per-BU tag on the
grounds that it "only ever worked for auto-forwarded mail, because a manual forward comes
from an employee's own client, which rewrites the recipient". The recipient is indeed
rewritten, **to whatever the employee typed**, which is the address Carmen showed them.
The tag survives a manual forward exactly as it survives an auto-forward. What the tag
actually costs is one longer string to copy.

Routing on the tax ID instead meant every attachment had to be read by the vision model
before anyone was known to own it. That is the cost the tag removes, and it was the larger
one.

Three consequences, all accepted deliberately:

- **Mail to the bare, untagged address is refused.** Nobody is ever shown that address, because
  `ingest_address` is `null` until a tag exists, so there is no correct way to arrive
  without one. A mail that does is dropped before any cost.
- **A mistyped tag is silent.** It cannot be attributed to a tenant, so there is nobody to
  tell. The address is copied from the settings screen rather than typed, which is the
  mitigation; we watch the volume on our side. If it happens in practice, an auto-reply
  from the ingest mailbox is the obvious next step.
- **A multi-BU group manages one address per BU.** A 20-BU hotel group gets 20 addresses.
  This is inherent to per-BU isolation and is the price of the guarantee in §2.4.

**The tag is a capability. It is not a secret to protect at all costs, and it is not
public either.** Knowing it lets someone send us a file that will be attributed to that BU; it
does not by itself let them post anything, because the document still has to pass the
bank-rule gate (§2.3), the tax-ID check (§2.4) and Carmen's own validation. It is 8 random
hex characters, never derived from the BU code, because a guessable value would be a short
dictionary attack against a customer's ledger.

The value is stable for the life of the BU. **It is never reissued**, not on disable and
re-enable and not after a lapsed package, because the customer's own mailbox rule points at
it, and a new one would make their documents disappear with no error anywhere.

**Gmail's confirmation: nothing for Carmen to display, and nobody to ask.** Setting up an
auto-forward in Gmail is a two-party handshake: Google writes **to the destination** and
the destination has to agree. The destination is our shared mailbox, which no customer can
open, so this was the one step of an otherwise self-service setup that needed a support
call.

**We complete it ourselves.** The confirmation mail arrives at `AIAGENT+<tag>@…` like
everything else, so the envelope already says who is waiting for it; the poll follows the
confirmation link in it, which is exactly what a human click does. Verified end to end on
2026-08-07 against a forward that had never been confirmed. It went live with nobody
touching Gmail. `GET /settings` reports the outcome:

```jsonc
"gmail_confirmed_at": "2026-08-07T09:30:00Z"   // or null — no confirmation completed yet
```

The settings screen needs only to show that the forward is connected. There is no code to
display and no prompt to build.

> **Correction to the previous revision.** It described a `gmail_confirm: {code, at}` field
> that Carmen was to show so the customer could paste the code into Gmail. **There is no
> code.** Measured against four real confirmation mails (Thai personal Gmail and English
> Workspace), Google prints one neither in the subject nor in the body, only the link.
> Real subjects still open with a bare `(` where `#code)` used to be, which is why the
> pattern looked plausible. The field still exists and is still returned, but expect it to
> be `null` forever; it is kept only as a fallback if Google reinstates the code. **Do not
> build a screen around it.**

The link is not a documented Google interface, so if Google changes it this stops working
silently. `gmail_confirmed_at` staying `null` while a customer insists they set the forward
up is the symptom worth reporting to us.

### 2.6 The posting credential

Carmen mints a token per BU and sends it here. Deliberately **its own endpoint, not a
field on `PUT /settings`**. An ordinary settings edit (a new tax ID, a tweaked rule)
should not re-transmit a secret every time.

```http
PUT /api/v1/carmen/settings/token
Authorization: <the user's Carmen token>
```

```jsonc
{
  "uri": "https://hotelgroup.carmenwork.com",    // the origin sent to /auth/exchange — §1
  "bu": "hq",
  "token": "…"                                   // write-only, never returned
}
```

**`uri` names the BU; it does not name the Carmen we talk to.** We take
`urlparse(uri).hostname`, find the tenant by `(host, bu)`, and discard it. The origin we
verify the token against, and later post JVs to, is always `https://<tenants.host>`, the
host that row was created with at login by that same derivation. One value does both jobs,
so they can never disagree: verify against one Carmen, post to another. That is why a
`carmen_uri` payload field existed once and was removed, and why `uri` does not bring it
back. A lookup key that finds no tenant stops the request, and it cannot redirect it. The
response returns the origin we used in `carmen_uri`, so you can always see which one it was.

**We verify the token against Carmen before storing it.** We call
`GET https://<host>/Carmen.API/api/interface/department` with it, an ordinary authenticated
read. A token Carmen will not accept is rejected on the spot and **nothing is written**, so
the customer finds out on the settings screen rather than on a real document at 3am.

Both failures come back as `422` in the same per-field shape as `PUT /settings` (§2.3), so
the settings screen can render them inline without a second code path:

```jsonc
{ "errors": [ { "field": "token", "code": "token_rejected",
                "message": "Carmen rejected this token (HTTP 401)" } ] }

{ "errors": [ { "field": "carmen_uri", "code": "invalid_uri",
                "message": "uri hostname not allowed" } ] }
```

`invalid_uri` is reported against the field `carmen_uri`, never against the `uri` you sent:
it means the origin *we derived from the stored host* failed the check, which is not
something a caller can cause or fix. A `uri` that names no tenant is a `400` instead.
It means `https://<host>` failed the same SSRF check `/auth/exchange` applies:
https only, no loopback or private address (whether written literally or reached through
DNS), and the host allowlist when one is configured. A `host` that logged in normally
cannot fail it; the gate stays because the origin is a URL we make server-side requests to.

Every error body also carries a top-level `detail` string (the first message, for logs and
for clients that do not read `errors`). Render from `errors`; treat `detail` as a fallback.

Success returns the credential's status. That is everything about it that is safe to
show, and never the value:

```jsonc
{
  "configured": true,
  "fingerprint": "9c1f3a2b",              // first 8 hex of sha256 — see below
  "carmen_uri": "https://hotelgroup.carmenwork.com",
  "verified_at": "2026-08-04T03:15:00Z"
}
```

```http
GET    /api/v1/carmen/settings/token?uri=…&bu=…    → the same status block
DELETE /api/v1/carmen/settings/token?uri=…&bu=…    → 204
```

Four things worth stating plainly:

- **`DELETE` removes our copy; it does not revoke anything.** Only Carmen can revoke, and
  must, because a copy we deleted is still a live credential everywhere else. Please wire
  revocation to the customer switching Email Automation **off**, so the setting and the
  credential cannot disagree. *(Proposed 2026-10-01, §2.8: the switch is ours, and a token
  that outlives it is accepted, so this request lapses with the proposal.)*
- **Rotation is off-then-on.** There is no separate rotate endpoint and Carmen needs no
  new concept: invalidate, mint, `PUT` again. `PUT` overwrites whatever is stored.
  *(Proposed 2026-10-01, §2.8: every open of your menu mints a replacement and our page
  `PUT`s it, so rotation happens on every open and nobody has to ask for it.)*
- **`fingerprint`** lets both sides name a credential in a support conversation without
  either of them revealing it. Quote it in tickets.
- **We will re-verify daily.** The token has no expiry, so nothing announces a revocation:
  the first symptom would otherwise be a customer's document failing to post. A job
  re-proves every stored credential against Carmen (the same `GET /department` as above)
  and clears `verified_at` when one stops working. It runs daily at 02:15 UTC
  (`email-token-health`, scheduled since 2026-08-28). If you would rather we did not make that
  daily call, tell us. It is the only substitute we have for an expiry date.

The token is stored encrypted (it has to be replayed to Carmen, so it cannot be hashed
the way our own API key is), is never returned by any endpoint, and never appears in a
log line or an error message.

### 2.7 `auto_post` — the review switch (2026-09-08: one writer; 2026-10-01: one screen, ours)

```jsonc
"auto_post": true    // on PUT /api/v1/carmen/settings. Omit = keep. Default false.
```

**What it buys.** With it off (the default, and where every BU starts), every document we
read waits at `#/CreditCardOCR` for a person to approve before anything reaches Carmen's
books. With it on, a document we read with **nothing to flag** posts on its own.

**What it cannot buy.** It never skips the approval of a *doubtful* document. Five things
still park one for a human under either setting: a warning from the reading, a GL mapping
the AI had to guess, a debit/credit that does not reconcile, a missing document number, and
an unmapped payment type. So the customer is not being asked to accept an uncertain reading
posting silently. That is the bet this switch deliberately does not make (§0.2).

**Please present it as earned, not as a setup step.** A BU switches it on after weeks of
watching the queue get it right; nothing in our app turns it on for them, and nothing should
offer it during onboarding.

**One writer.** Until 2026-09-08 the OCR app also carried this switch on a
route of its own (a gear on the review queue, `PUT /api/v1/email/settings/auto-post`). That
route is **deleted**. It is now a field of the BU's settings and nothing else. That is why
omitting it keeps the stored value rather than resetting it, unlike every other field on that
payload.

> **2026-10-01: the switch's one screen is ours, and item 8 of §5 is withdrawn.** Our
> `#/CreditCardOCR/email-settings` is the switch's only screen (§2.8). The endpoint stays its only writer,
> and omitting the field still keeps the stored value. With one client that costs nothing,
> and it stops an older script from switching review back on. Every settings button in the
> OCR app, *Reconnect* included, now opens that screen in the same tab. None opens
> `<your origin>/#/setting` any more.

### 2.8 Opening the settings screen — *(proposed 2026-10-01)*

> This replaces the previous §2.8, *"Reference screen layout — you do not have to design
> this"* (2026-09-10). That section asked you to rebuild our `#/CreditCardOCR/email-settings` in Carmen. The
> proposal is that you don't build it at all: you open ours. If the proposal is declined, the
> old section comes back unchanged from git history.

**Why.** Our screen already covers every field in §2.3, including the two still missing on
yours (`auto_post` §2.7, `doc_type` §2.9). Each contract change so far has meant a hand-over
and a wait, and a BU stays in review mode until both screens ship. One screen means no
hand-overs, and settings sit next to the queue and the GL mapping, which already live in the
OCR app.

**What Carmen builds: one menu item, no form.** Show it only to users your own permission
model allows to configure Email Automation. When it is clicked:

1. Open, in a new tab, the same SSO link you already use for the queue, with a different
   route (**one token**, agreed 2026-10-06; decision-log #38):

   ```text
   https://<ocr-app>/#/CreditCardOCR/email-settings?token=<user's Carmen token>&bu=<bu>&user=<user>&uri=<your origin>
   ```

   (Earlier drafts minted a separate BU token and sent it as `posting_token`. If you still
   send one we use it in place of `token`; you do not have to.)

That is all. You call none of our endpoints (for email automation; PMS data is the one
exception and has its own contract, [`PMS_INTEGRATION.md`](PMS_INTEGRATION.md)). Our screen stores `token` as the posting
credential through `PUT /settings/token` (§2.6) before it reads anything, so it is checked
against your Carmen on the way in, and then reads and writes §2.2–§2.3 with the same `token`,
exactly as your screen would have. Consequence of one token: JVs post as the last person to
open the menu, and posting works for as long as your side keeps that token valid.

**Why a credential in a link is acceptable here.** Everything after `#` stays in the
browser: it is never sent to our server or yours, and never appears in a `Referer`. Our page
removes the query from the address bar the moment it reads it, and our error reporting
redacts the token. What remains is the browser's own history on that machine, and a token
there stops working the next time anyone opens the menu, because that open mints its
replacement.

**What this asks of our page.** Since every open kills the token we hold, storing the new one
cannot be allowed to fail quietly. If it does (your Carmen refused it, the network dropped),
the page says so at the top, keeps the token, and stores it on *Reload*. Reopening from your
menu mints another and works too.

**Who may open it is decided by your menu, and only there.** Your permission model already
decides who sees the menu item, so we do not ask Carmen again and keep no roles of our own.
The trust model on our side is exactly today's (§2.1): any token your Carmen accepts for the
host may read and write that host's settings.

This covers the menu but not every path into the screen. A user who reaches the OCR app
through the queue link can still type `#/CreditCardOCR/email-settings`. Our queue's repair buttons will
also lead there, so a reviewer can fix a sender rule or a PDF password where they found the
problem. That is the same reach every BU user already has when they approve a document into
your books, and we accept it as such.

**Switching off does not revoke the token, and that is accepted.** The ON/OFF switch
(`enabled`) is on our screen now, so you do not see a customer switch it off, and the BU's
token stays live. Nothing uses it: the ingest loop skips a disabled BU, and the token sits
encrypted on our side, never returned. Any open of your menu replaces it anyway. We decided
this on our side (2026-10-01), so there is nothing to build for it and no answer we need.

**A dead posting credential needs nothing extra.** Our queue's *Reconnect* button
(`carmen_unauthorized`, §3.3) opens our settings screen. Its Posting credential card shows
the token is no longer accepted and tells the user to reopen the page from your menu. Step 1
then mints a fresh one, so no separate reconnect route is needed. (An earlier draft of this
section asked for one.)

**What you no longer build:** the settings form, the save semantics of §2.3, the `auto_post`
switch (§2.7), the `doc_type` control (§2.9), and a bank dropdown fed by `GET /bank-codes`.
The API stays live and unchanged for anything else you want to read from it, for example
`status.ready` for a badge beside your menu item.

**How long the screen stays usable.** It works as long as the token in the link, the same
~30 minutes as the queue. After that it says *"reopen this page from Carmen"*.

### 2.9 Settlement reports — `doc_type` on a rule is the switch (2026-09-29)

KBANK sends two documents for one settlement, in one zip with its tax summary CSV: the
commission tax invoice (`E-TAX_INVOICE_CARD_*`) and the merchant settlement report
(`KB1P554V2_SUM_<merchant>_*`). They share the bank, the date and the tax invoice number, so
nothing on the page tells them apart, so **the rule says which one this BU posts**.

```jsonc
{ "bank_code": "KBANK", "is_active": true,
  "doc_type": "ar_reconcile", "merchant_id": "451005282039001" }
```

- **The KBANK rule names its files by `doc_type`, not by `filename_patterns`** (2026-10-05):
  `fee_invoice` reads `E-TAX_INVOICE_CARD_*`, `ar_reconcile` reads `SUM_<merchant_id>` and
  nothing else. Patterns are optional there and ignored. While a KBANK rule exists, on or
  off, no other rule may read either file, so an "Other" `.pdf` rule cannot book the
  commission a second time beside a settlement report. The tax summary CSV in the same zip is
  checked against whichever file is read, when it is there.
- **`merchant_id`** is required on `ar_reconcile` (`rules[i].merchant_id` = `required` /
  `invalid`, at least 6 digits) and merges on omit.

- **`doc_type: "ar_reconcile"` on an active rule *is* "reconcile this bank".** There is no
  other switch, in our app or elsewhere in this payload. To stop, set `is_active:
  false` (the reports are then `no_rule_match`: recorded, never scanned, never charged) or set
  `doc_type` back to `fee_invoice`.
- **How the JV groups is not yours to send.** Detail (one credit line per printed payment
  type) vs Summary (one per scheme) is an accounting choice that lives beside the GL accounts
  each grouping needs, on our Mapping page. Never chosen = Detail.
- **`doc_type` merges on omit**, like `auto_post` (§2.7): a client that does not send it keeps
  what is stored.
- **Validated on write** (`errors[]`, §2.3): `rules[i].doc_type` = `no_settlement_layout` when
  the rule's bank has no settlement-report layout (today only `KBANK` has one) or the rule has
  no `bank_code`; `invalid` for an unknown value.

---

## 3. Part B — Webhooks (OCR → Carmen)

> **In the meantime, §3.2's badge is available as a poll today:**
> `GET /api/v1/carmen/notifications?uri=&bu=&since=` → `{"has_notification": true}`. Same auth as
> §2. It answers only the question the badge asks, which is all §3.2's payload carries
> anyway, so it is not a replacement for the delivery guarantees below, or for the
> per-document detail in §3.3. **Pass `since`**: without it "new" means unread, and unread
> is only ever cleared by someone opening our own app, which an unattended BU never does.
> See `email-automation/03-api-reference.md`.

### 3.1 Envelope, signing and delivery

Every event is a `POST` with the same envelope:

```jsonc
{
  "id": "evt_01J8…",                       // unique per event — use it to dedupe
  "type": "notification.created",
  "occurred_at": "2026-07-31T03:15:00Z",   // UTC, ISO-8601
  "tenant": { "host": "hotelgroup.carmenwork.com", "bu": "hq" },
  "data": { }                              // per-event, see below
}
```

Headers:

| Header | Meaning |
|---|---|
| `X-OCR-Event-Id` | same value as `id` — dedupe key |
| `X-OCR-Event-Type` | same value as `type` — lets Carmen route before parsing |
| `X-OCR-Timestamp` | unix seconds, included in the signed string |
| `X-OCR-Signature` | `sha256=<hex>` — HMAC-SHA256 of `"{timestamp}.{raw_body}"` using the shared secret |

**Verification on Carmen's side:** recompute the HMAC over the *raw* body bytes (before
JSON parsing) and compare in constant time; reject if `X-OCR-Timestamp` is more than
5 minutes from now.

**Delivery semantics:**

- **At-least-once.** Retries mean Carmen can receive the same event twice, so dedupe on
  `id`, and make handlers idempotent.
- Success = any `2xx`, returned within **10 seconds**. Anything else is a retry.
- Retries use exponential backoff over roughly 24 hours; after that the event is parked
  as undeliverable and raises an alert on our side. We can replay parked events on request.
- Ordering is **not** guaranteed. Use `occurred_at` when order matters (e.g. a
  `document.failed` retry arriving after the `document.posted` for the same document).
- One endpoint URL per Carmen host is enough; tell us if you would rather have one URL
  per event type.

### 3.2 `notification.created`

Fires when a new in-app notification is created for a BU, so Carmen can show the badge
without polling.

```jsonc
{
  "type": "notification.created",
  "data": {
    "notification_id": "a91c…",
    "notification_type": "order_paid",     // see the list below
    "unread_count": 3,
    "created_at": "2026-07-31T03:15:00Z"
  }
}
```

The payload deliberately carries **no message text**, because copy differs per language and
changes often. Carmen should render its own text from `notification_type`, or call our
notifications endpoint to fetch the full list.

Current `notification_type` values: `order_created`, `order_paid`, `order_rejected`,
`order_expired`, `credits_low`, plus the document events introduced by this feature
(§3.3). We will add to this list over time, so **treat an unknown type as "something
happened", not as an error.**

> **There is no `subscription.*` event, deliberately.** Whether a BU may switch Email
> Automation on is `entitled` in `GET /settings` (§2.2), which Carmen already reads every
> time the settings screen opens, and which this document already declares authoritative
> over any webhook. An event that can only ever agree with a field Carmen is about to read
> is a second source of truth to keep in sync for no gain. The write path enforces it
> anyway: switching on without a live package is `422 not_entitled` (a BU already on can
> still edit its settings), and a package that lapses mid-month stops the ingest loop rather than only the switch.

### 3.3 `document.posted` / `document.failed` — **proposed**

Not in the original request. For a BU running with `auto_post` on, these are the only way
Carmen (or the customer) learns what happened to a document that posted without anyone
looking at it. With review on, and for any flagged document either way, the queue itself
is that answer, and the events would fire when the reviewer approves rather than when the
mail lands.

```jsonc
{
  "type": "document.posted",
  "data": {
    "document_id": "d41f…",
    "bank_code": "KTC",
    "doc_no": "INV-2026-0001",
    "doc_date": "2026-07-30",
    "total_amount": "12345.67",
    "jv_reference": "…",                   // shape depends on §4
    "posted_at": "2026-07-31T03:16:00Z"
  }
}
```

```jsonc
{
  "type": "document.failed",
  "data": {
    "document_id": "d41f…",
    "reason_code": "duplicate_document",
    "message": "This document has already been posted.",
    "credit_refunded": false
  }
}
```

`reason_code` values (stable identifiers; the `message` is display text and may change):
`bank_not_identified`, `mapping_incomplete`, `unbalanced_jv`, `duplicate_document`,
`unreadable_document`, `wrong_pdf_password`, `out_of_credits`, `carmen_rejected`,
`carmen_unauthorized`, `tax_id_mismatch`, `no_rule_match`, `sender_not_allowed`.

- **`sender_not_allowed`**: the BU set `owner_emails` (§2.3) and none of them appeared in
  the message's `From`/`To`/`Cc`. Nothing was charged. Expect this when a colleague
  forwards from an address nobody registered.
- **`carmen_unauthorized`**: Carmen answered **401/403** to the posting call *or to the
  account/department master read* that the GL suggester makes first, or the BU has no
  stored token/host at all. Nothing is wrong with the document and re-sending it will not
  help: the BU's posting credential (§2.6) must be set again, after which the document can
  be replayed. Split out of `carmen_rejected` on 2026-08-28, when three documents of one BU
  were reported as rejected JVs by a token that had simply expired; extended to the master
  read on 2026-09-04, when the same expiry surfaced instead as a missing GL mapping and
  sent the reader to the wrong screen.
  `carmen_rejected` now means only what its name says: Carmen read the JV and declined
  it (`Code != 0`), and the `message` carries that `Code` and Carmen's own text.

The other two are worth reading closely, because they are the two ways a document that
*arrived correctly* still does not post:

- **`tax_id_mismatch`**: the document carries a tax ID registered to a different BU (§2.4).
  The address said one owner and the document said another, so it is parked rather than
  posted to either. The credit is **not** refunded, because reading the tax ID is what cost it.
  This is the outcome most worth surfacing to the customer: it usually means someone
  forwarded the wrong message.
- **`no_rule_match`**: the attachment matched none of the BU's `filename_patterns` (§2.3),
  so it was never scanned. Nothing was charged. Expect this for every signature logo in a
  forwarded chain, and also when a customer's patterns are too narrow, which is why the
  guidance in §2.3 is "start broad, narrow later".

Mail sent to an address whose tag we cannot resolve produces no event at all: there is no
BU to report it to and nobody has been charged (§2.5).

> **Question for the Carmen team:** do you want these, and if so should they also raise
> an in-app notification for the customer, or only feed Carmen's own screens?

### 3.4 What we need to start sending

1. **Endpoint URL** per Carmen host (a staging URL first).
2. **A shared secret per endpoint**, exchanged out-of-band. Please do not send it over
   email or chat; we will agree a channel.
3. Confirmation that the receiver responds `2xx` **before** doing its own work
   (accept-then-process), so a slow downstream job does not turn into a retry storm.

---

## 4. Part C — Posting the JV — **settled**

The problem this had to solve: posting a JV to Carmen uses the **logged-in user's Carmen
token**, which lives about 30 minutes. Automatic posting happens on a schedule with nobody
logged in, so a session token cannot be used.

**Decision: Carmen issues a token per BU with no expiry, and we post directly.** It is
minted when the customer switches Email Automation on, delivered through §2.6, and
invalidated when they switch it off. Rotation is the same path: off, then on.

Two properties of that token are what make it acceptable rather than alarming, and both
are decisions Carmen makes at mint time, not features anyone has to build:

- **It is scoped to the BU, not to a person.** It does not carry an employee's identity,
  so it does not die when they leave, and it does not put their name on documents they
  never saw.
- **Carmen's own permission model still applies to it.** It can do what that BU's
  automation needs and no more.

What we do on our side to keep a credential without an expiry date manageable:

| | |
|---|---|
| Stored encrypted, per BU | never returned by any endpoint, never logged |
| Verified before it is stored | a token Carmen rejects never reaches the database (§2.6) |
| Re-verified daily | the only substitute for an expiry — a revocation is otherwise silent |
| Fingerprinted | both sides can name a credential without revealing it |
| Settings calls proven against the caller's own Carmen (§2.1) | a token one host accepts cannot touch another host's credential |

Two things that still need Carmen's side, and are the reason §5 is not empty:

1. **Revocation must actually happen on the OFF switch.** Deleting our copy is not
   revoking; if the OFF switch only updates a flag, the credential outlives the setting.
   *(Under the 2026-10-01 proposal the OFF switch is ours, and a token that outlives it is
   accepted. See §2.8.)*
2. **Mark automated postings in `JvhSource`.** Accounting needs to tell email-sourced
   postings apart from wizard postings when reviewing later. Still true with review on: an
   approved document was checked on a screen, not keyed by hand, and the approver's name is
   recorded on our side rather than in Carmen.
   *(Resolved 2026-10-07, CA-110: every JV this app posts, from the wizard or from email,
   carries an `AICC<bank>` source (`AICCKBANK`, `AICCBBL`, …; SiamPay is `AICCSPAY`), which
   sets it apart from hand-keyed JVs. `UserModified = 'OCR-EMAIL'` then tells email apart
   from the wizard.)*

The JV content itself is unchanged from what the wizard posts today
(`JvhSeq/JvhDate/Prefix/JvhSource/Detail[]`), and the GL accounts come from the mapping
the customer has already configured in the OCR app.

**GL mapping the customer has not set is proposed by AI, and confirmed by a person.** A BU
that never opened the mapping page in the OCR app would otherwise have every document stop
dead, which is silence for a feature sold as automatic. So when a payment type or a fixed field has
no mapping, we ask the same suggester the wizard uses (against that BU's own Carmen account
and department master, with Carmen's `DefaultAccount` restrictions enforced) and put the
answer in front of a reviewer, with the rows the AI chose marked.

**The document waits.** A GL rule invented thirty seconds ago is not something to post
unattended, so it goes to the review queue under either setting of `auto_post`. The
reviewer sees the proposal filled in rather than a blank form, and approving is what saves
it to the BU's config. From then on that payment type is deterministic and posts by itself.
So the review happens **once per payment type**, not once per document.

Two consequences worth stating plainly:

- **A proposal can be wrong**, which is why one is never posted without a person. The
  reviewer corrects it on the same screen, and a correction sticks, because saving never
  overwrites what the customer set themselves.
- **A payment type the suggester cannot map** (no usable answer from the model) reaches the
  reviewer as an empty picker to fill, not as a refusal. The one thing that ends the
  document is a dead posting credential, which is reported as `carmen_unauthorized` and
  names the credential rather than the mapping.

---

## 5. Checklist for the Carmen team

> **Proposed 2026-10-01 (§2.8): what you build becomes a menu item instead of a screen.**
> If the proposal is agreed, this short list replaces items 1, 2, 8 and 9 below:
>
> | # | We need | Blocks |
> |---|---|---|
> | A | A menu item, shown only to users you allow, that runs §2.8: open our `#/CreditCardOCR/email-settings` with the one SSO `token` (decision-log #38) | every customer's way into the settings |
> | B | Item 3 below, unchanged: the JV endpoint accepts the BU token | automated posting |
>
> Items 4–7 below do not change. The settings form, the `auto_post` switch and the
> `doc_type` control are no longer needed from you.

**The live checklist, until the proposal is agreed.** The posting credential is three items,
and all three live inside the ON/OFF switch Carmen is already building:

| # | We need | Blocks |
|---|---|---|
| 1 | **ON** → mint the BU token, `PUT /api/v1/carmen/settings/token` (§2.6) | automated posting |
| 2 | **OFF** → invalidate that token on Carmen's side, then `DELETE` the same route | revocation |
| 3 | The JV endpoint accepts that token | automated posting |

There is no item 4 on the credential. Rotation, liveness checking, fingerprinting and
expiry alarms are all on our side, and **there is no onboarding step at all**: the calls
above authenticate with the token the settings screen already holds (§2.1), so nothing has
to be exchanged between us when a new customer or a new BU appears.

The rest of the integration:

| # | We need | Blocks |
|---|---|---|
| 4 | Webhook endpoint URL + secret exchange channel (§3.4) | every webhook |
| 5 | Which Carmen field holds the BU tax ID (§2.4) | switching the feature on |
| 6 | Yes/no on the proposed `document.*` events (§3.3) | outcome reporting |
| 7 | ~~Confirmation that automated JVs are distinguishable in `JvhSource` (§4)~~ Done 2026-10-07 (CA-110): `AICC<bank>` sources | audit review |
| 8 | **An `auto_post` switch on the settings screen (§2.7)** — send it on `PUT /settings`, omit it everywhere else. *Withdrawn if §2.8 is agreed.* | a customer ever turning review off |
| 9 | **Document type on the rule card (§2.9)** — `doc_type`; echo it back on every save. *Withdrawn if §2.8 is agreed.* | a BU reconciling its KBANK settlement report |

> Item 8 is new on 2026-09-08 and is a **hand-over, not an addition**: the OCR app used to
> carry this switch as well, and two writers for one boolean meant an ordinary settings save
> could turn review back on behind the customer's back. Ours is gone. Until yours ships, a
> BU stays in review mode, which is the safe state, and we can flip it for them on request.
>
> Item 9 is new on 2026-09-29 and is the same kind of hand-over: our Mapping page used to
> carry a "Reconcile this bank" switch as well as the rule's Document type. The switch is
> gone. The rule is the only one. (Detail/Summary stays on our Mapping page.) Until yours
> ships, our `#/CreditCardOCR/email-settings` sets it.
>
> Item 7 of the previous revision, "confirm Email Automation is gated on the monthly
> package", is closed. It is gated, and enforced both at the toggle (`422 not_entitled`)
> and in the ingest loop, so a package lapsing mid-month stops posting rather than only
> blocking the switch.

---

## 6. Out of scope for v1

AP-invoice ingestion by email · per-tenant mailboxes · customer-editable GL mapping from
Carmen's side (it stays in the OCR app) · posting anything other than credit-card
commission / fee documents.
