# Carmen AI — OCR & Import System

Turns a photo or PDF of a credit-card statement or AP invoice into structured data,
routes the extracted GL mapping to Carmen ERP, and bills the tenant per document
processed. This file is the project's own vocabulary. Use the word listed here, not
any synonym under `_Avoid_`, in code, UI copy, and conversation alike.

## Language

**Order**:
A tenant's request to purchase a subscription plan or a top-up credit pack. It is
tracked from creation through admin approval and, as a separate step, admin AR-posting
to Carmen.
_Avoid_: Purchase, transaction

**Paid** _(order status)_:
An admin has approved the order and it is fully fulfilled. A top-up order has already
granted credits, and a subscription order has already activated its allowance.
The customer's order is done at this point.
_Avoid_: Credited. This was the customer-facing wording until 2026-09-15. It is
wrong for subscription orders, which never touch a credit balance (see **Credit**
below).

**Complete** _(order status)_:
An already-**Paid** order that has also been posted to Carmen ERP as an AR
(accounts-receivable) entry. This is an admin-side reconciliation step, and the
customer sees no effect. Customer-facing UI shows the same label as **Paid** on
purpose. Only the admin queue tells them apart.
_Avoid_: Posted. That word belongs to the admin's own queue vocabulary (see
next entry), not the customer-facing status.

**to post / posted**:
The admin's own vocabulary for the **Paid** → **Complete** transition
(`CreditOrdersPage`'s `to_post` / `posted` tabs). Admin-only; never shown to the
customer.

**Plan**:
The customer-facing name for a **Subscription**. Backend code, the DB, and the
`TenantSubscription` model always say "subscription". Customer-facing copy
(`PlanCard`, the checkout flow, `#/pricing`) always says "plan". It is the same
concept with one word per audience, and the split is deliberate. Don't let "subscription"
leak into customer-facing strings, and don't rename the backend to "plan" either.
_Avoid_: nothing to avoid here. This is a settled audience split, not a synonym
clash. (Wart, not yet worth fixing: the DB column is `plan_code` even though every
other subscription identifier says "subscription".)

**Document**:
The unit charged per scan: one file for a credit-card scan, one _page_
for an AP invoice (`billable_pages()`, capped at `MAX_PAGES_PER_CALL`). A single
uploaded AP invoice can therefore cost several documents. This is the canonical
word for "the thing a quantity counts". Prefer it over **Credit** wherever a
quantity is named generically.
_Avoid_: Credit (only correct for a top-up pack's own currency, not as a general
unit word, see below), Scan, Page (implementation detail, not customer-facing)

**Credit**:
Currency of the top-up pool (`tenant_credits.balance`): purchased,
non-expiring, spent one document at a time. Correct _only_ for a top-up pack's
quantity (`PackList`, top-up packs only, by design). Never correct for a
subscription's quantity, because a subscription order never touches
`tenant_credits.balance` (the same fact that made "Credited" wrong on the
order-status badge).
_Avoid_: using this for a subscription's monthly quantity. That is an
**Allowance**, not a credit.

**Allowance**:
The subscription pool's monthly quantity: use-it-or-lose-it, spent one document
at a time, reset on each billing period. Shown as "N documents / month"
(`plan.docsPerMonthSuffix`), never as "N credits".

Resolved 2026-09-15: `pack.creditsUnit` ("credits") rendered unconditionally
in `PackList`, `CheckoutFlow`, `PendingOrderBanner`, `OrderHistory`, and the
purchase tutorial. That was correct for `PackList` (top-up packs only) and wrong everywhere
else once a subscription order reached that code path. The fix branches on
`isSubscriptionCode(code)` (`constants/billing.ts`) to pick `plan.docsPerMonthSuffix`
or `pack.creditsUnit` per pack kind. It is the same bug as the order-status badge,
in the purchase flow's line-item copy instead of a status badge.

**Fee invoice**:
A processor's own invoice for its transaction fees (KTC, GHL, PayPal, SiamPay). It
has one printed line per fee, each with its own pre-VAT amount. It uses the credit-card JV
builder's default branch (`grouping=None` in `credit_card.jv.build_jv_rows`). Each line resolves
to a payment type by fold-tolerant matching against free-text transaction
descriptions. The three fixed debit legs (commission/tax/net) sum the detail rows
themselves, because a fee invoice prints no anchor total.
_Avoid_: nothing to avoid. This was always the wizard's own document kind, not a
renamed concept.

**Settlement report**:
A bank's own report of a batch of card settlements (today: KBANK). It uses a small
vocabulary of payment-type codes curated by the BU, not free text. It prints its own
anchor row (`TOTAL BY MERCHANT ID`) with the commission/tax/net figures that the fee
invoice has to sum by hand. Since 2026-09-18 (decision #28) it is structurally the same
JV as a fee invoice and posts through the same builder (`total_row` + `grouping` set).
It was first ingested as a second module (`cc_ar_reconcile`) because the two JVs
differed before decision #28, and they stopped differing once the debit side collapsed. As of
2026-09-22 (decision #29) it is a document kind the credit-card flow recognizes, not a
module. `email_automation.pipeline` still tags its `ocr_tasks.module_id` as
`cc_ar_reconcile` so cost reports stay continuous, but `assert_module_enabled` gates on
`credit_card_ocr` like everything else. Its posting profile
(`ar_reconcile_settings`) lives beside the credit-card mapping, not behind a separate
settings screen.
_Avoid_: AR reconcile / AR reconciliation. This was the name for the whole
area before 2026-09-22, when it was believed to need its own module, its own mapping table, and a
second offsetting JV to clear against the fee invoice's. None of those premises
survived decision #28 and #29, so the words describing them should go too. Code
identifiers (`services/credit_card/ar_reconcile.py`, `ARSettingsIn`, `/api/v1/ar-reconcile/*`) keep
the old name deliberately (decision #29, #11). This entry governs user-facing copy
and conversation, not identifiers.

**Credit breakdown**:
The only choice a settlement report's posting profile makes: whether the
credit side of its JV prints one line per payment type as read off the report
(`Detail`, e.g. `VS INTER UP PREM`) or one line per card scheme, folding sub-types
together (`Summary`, e.g. `VS`). A fee invoice has no such choice and always posts
one line per printed fee. It appears as the label of `ar.postType` in the merged
mapping page. The identifier and the API field (`ARSettingsIn.post_type`) keep their
old name for the same reason **Settlement report** does.
_Avoid_: Post type / post_type as user-facing copy. It is accurate as a database column
name, but it means nothing to a BU reading the settings page. The choice is not about what
is "posted". It is about how the credit side is broken down.

### Email automation

**Skipped** _(email document status)_:
The document stopped **before** a document was charged, because the BU's own configuration
answered "not this file" (no matching rule, wrong PDF password, sender not registered,
unsupported attachment). Skipped always means free.
_Avoid_: using Skipped for anything that stopped after the charge, however harmless it
looks to the customer. That is **Failed** or **Pending review**.

**Failed** _(email document status)_:
The document was charged and then stopped for good. This includes a second copy of a
document already waiting in the review queue. A charged document that a human can still
act on is **Pending review**, not Failed.

**Owner emails**:
A BU's optional list of its own mailboxes. A message must carry one of them in From, To or
Cc, or its attachments are **Skipped**. It guards against misdirected mail, not against
someone who knows the ingest address, because a forward always carries the BU's mailbox in To.
The secret ingest tag keeps strangers out. Empty accepts every sender.
_Avoid_: sender allow-list, sender verification. Both imply an identity check it does not
perform.
