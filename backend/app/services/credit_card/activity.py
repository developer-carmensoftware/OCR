"""The credit-card activity table's queries and counts — the body behind
`routers/credit_card/activity.py`, whose docstring says what the table is for.

Design: docs/email-automation/07-human-in-the-loop.md (§ numbers below).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, case, false, func, literal, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import ValidationError
from app.models.business import CreditCard, OCRTask
from app.models.email_automation import EmailDocument
from app.models.pms import PmsEvent
from app.models.schemas.email_automation import ActivityPage, ActivityRow
from app.services.credit_card.input_tax import owes_input_tax
from app.services.email_automation.review import to_review_row
from app.services.pms.carmen_config import short_labels
from app.services.shared.tenant_lookup import username_map

# The three status chips, split by the reader's question, not the pipeline's vocabulary:
#
#   review    a document waiting for somebody's decision
#   success   reached Carmen. Manual scans land here too once they have posted.
#   unposted  it did not become a JV — every failure, rejection and clearable refusal,
#             one row per attachment.
#
# Not a map of statuses: `failed` vs `skipped` is whether a credit was charged
# (email_automation/pipeline.py), which a reader cannot guess. Volume is removed at the source
# (`NOISE_REASONS`, §18).
STATUS_CHIPS = ("review", "success", "unposted")

# The one bucket with no chip of its own; what puts a row in it is volume (§18).
#
# `NOISE_REASONS` fires per *attachment* on mail that was legitimately this BU's: the summary
# PDF inside every bank zip, an image that survived the filename rule and turned out not to be
# a document. Nothing on the status filters.
#
# The other pre-charge refusals (wrong PDF password, unregistered sender, unreadable file type)
# are ordinary `unposted` rows, one per attachment (§18 #86).
#
# Noise is quiet, not absent: `today` and `all` still list it, so the page can answer "did my
# statement even arrive" (§14 #65). A row that belongs in no answer is `HIDDEN_REASON`.
NOISE = "noise"

# The one reason code that is in no view at all — not a bucket, a filter.
#
# `no_rule_match` is the customer's own filename rule refusing a file, once per attachment:
# no document, no charge, and the "fix" is a setting they already chose. The rows are still
# written, and `#/admin/email` lists them by reason, which is where support diagnoses a
# pattern (§18, §14 #65).
HIDDEN_REASON = "no_rule_match"

# Every row this endpoint can see is in exactly one of these; `counts["all"]` is their sum, so
# the chipless bucket must be in the dict. `_visible()` removes `HIDDEN_REASON` rows before
# the CASE runs.
LEDGER_BUCKETS = (*STATUS_CHIPS, NOISE)

PENDING = "pending_review"

# The fourth chip is a *window* over the three above: what the robot did since midnight,
# whatever came of it. Deliberately unfiltered by noise (§11 #33): an empty Today is never a
# view a reader is stuck on — `useReviewQueue` falls through it to `review`, then `success`.
TODAY = "today"

# The strip, in the order it draws. `all` (§14) is the module's log: every attachment this BU
# has put in front of the system, including uncharged ones that appear under no other chip.
# It is the API default.
CHIPS = (TODAY, *STATUS_CHIPS, "all")

# The BU's midnight, not UTC's: every tenant keeps Thai books. Same +07 the daily rollups are
# cut on — see backend/db/queries.sql.
ICT = timezone(timedelta(hours=7))

# Which manual scans each chip lists: `True` = posted, `False` = charged but never posted,
# `None` = both. A chip missing from the map lists none (`review` — nothing manual waits on
# anyone).
#
# Unposted scans are listed so the page answers "what did my credits go on": a scan is
# charged the moment the vision call returns, even if abandoned at step 3.
MANUAL_CHIPS: dict[str, bool | None] = {
    "all": None,
    TODAY: None,
    "success": True,
    "unposted": False,
}

# The `skipped` reasons that fire per *attachment* on mail that was legitimately this BU's.
# A statement mail carries a summary PDF beside the statement, so this pile grows with
# successful traffic — which is why the bell refuses to ring for it (`NOTIFIABLE_SKIPS` in
# email_automation/ledger.py).
#
# A file the BU's rule refused was never a document (`HIDDEN_REASON`); one the rule accepted
# and we could not open is a statement we failed to read, and the BU can find it under `all`.
#
# **Read only alongside `status == "skipped"`.** `unreadable_document` is also written on
# charged `failed` rows by the generic handler and inside the refund boundary, and those are a
# crash — a row the BU must be able to find under Not posted, not a quiet one (§13 #57).
NOISE_REASONS = ("unreadable_document",)

# Sorting key for a row whose timestamp is NULL. Aware, because everything it is compared
# against comes back from Postgres aware and Python refuses to order the two together.
_EPOCH = datetime.min.replace(tzinfo=UTC)


# The reader's own narrowing (search / source / bank / date range), orthogonal to the chip.
# Applied to the list **and** the counts by the same predicates (see `_visible()`). A source
# switched off is `false()` in its own queries, so the round trips stay fixed.
SOURCES = ("email", "manual", "pms")
RANGES = {"today": 0, "7d": 6, "30d": 29}  # days back from the BU's midnight
_ESC = "\\"


@dataclass(frozen=True)
class Narrow:
    q: str = ""
    sources: frozenset[str] = frozenset()  # empty = every source
    bank: str = ""
    since: datetime | None = None

    def wants(self, source: str) -> bool:
        return not self.sources or source in self.sources


def _like(q: str) -> str:
    """`%q%` with LIKE's own wildcards escaped, so searching `50%` finds `50%`."""
    esc = q.replace(_ESC, _ESC * 2).replace("%", _ESC + "%").replace("_", _ESC + "_")
    return f"%{esc}%"


def parse_narrow(q: str, source: str, bank: str, range_: str) -> Narrow:
    """The query string's words → a `Narrow`. Unknown sources and ranges are ignored, not
    400s: a stale bookmark should land somewhere useful.

    A bank together with PMS is refused: a PMS day has no bank, so the list could only be
    quietly empty. The screen cannot build it; this is the trust boundary for scripts. A bank
    with no source is fine and leaves PMS out.
    """
    since = None
    if range_ in RANGES:
        since = _day_start() - timedelta(days=RANGES[range_])
    narrow = Narrow(
        q=q.strip()[:100],
        sources=frozenset(
            x for x in (w.strip().lower() for w in source.split(",")) if x in SOURCES
        ),
        bank=bank.strip().upper()[:20],
        since=since,
    )
    if narrow.bank and "pms" in narrow.sources:
        raise ValidationError(
            "bank cannot be combined with source=pms: PMS days carry no bank. "
            "Drop the bank, or drop pms from source."
        )
    return narrow


def _email_narrow(n: Narrow | None) -> list:
    if n is None:
        return []
    if not n.wants("email"):
        return [false()]
    c = []
    if n.since is not None:
        c.append(EmailDocument.created_at >= n.since)
    if n.bank:
        c.append(EmailDocument.bank_code == n.bank)
    if n.q:
        like = _like(n.q)
        c.append(
            or_(
                EmailDocument.attachment.ilike(like, escape=_ESC),
                EmailDocument.doc_no.ilike(like, escape=_ESC),
                EmailDocument.bank_code.ilike(like, escape=_ESC),
            )
        )
    return c


def _manual_narrow(n: Narrow | None) -> list:
    if n is None:
        return []
    if not n.wants("manual"):
        return [false()]
    c = []
    if n.since is not None:
        c.append(_manual_when >= n.since)
    if n.bank:
        c.append(CreditCard.bank_code == n.bank)
    if n.q:
        like = _like(n.q)
        c.append(
            or_(
                OCRTask.original_filename.ilike(like, escape=_ESC),
                CreditCard.doc_no.ilike(like, escape=_ESC),
                CreditCard.bank_code.ilike(like, escape=_ESC),
            )
        )
    return c


def _pms_words():
    """What a reader can see of a PMS day, as one string: `PMS Comanche Daily 2026-11-08 08/11/2026`.

    Values, not the JSON, so the hook's own field names are not searchable. The words are the
    three fields the row prints (the date as sent and as shown, `DD/MM/YYYY`) and the word PMS,
    which the row's bank column says.
    """
    p = PmsEvent.payload
    day = p["DocDate"].as_string()
    dmy = case(
        (
            func.length(day) == 10,
            func.concat(
                func.substr(day, 9, 2), "/", func.substr(day, 6, 2), "/", func.substr(day, 1, 4)
            ),
        ),
        else_="",
    )
    return func.concat_ws(
        " ", literal("PMS"), p["InterfaceName"].as_string(), p["DocType"].as_string(), day, dmy
    )


def _pms_narrow(n: Narrow | None) -> list:
    """A PMS day has no bank, so a bank filter excludes them (`parse_narrow` refuses the two
    together when PMS is asked for by name; this covers a bank with no source at all)."""
    if n is None:
        return []
    if not n.wants("pms") or n.bank:
        return [false()]
    c = []
    if n.since is not None:
        c.append(PmsEvent.created_at >= n.since)
    if n.q:
        c.append(_pms_words().ilike(_like(n.q), escape=_ESC))
    return c


def _visible():
    """Rows this BU's own screen is allowed to see — everything except `HIDDEN_REASON`.

    Applied to the list **and** the counts, so the Pager never prints a number over a pile it
    is not showing.

    `is_distinct_from`, not `!=`: `NOT (status = 'skipped' AND reason_code = 'no_rule_match')`
    is NULL for a `skipped` row with no reason code, and that row would vanish.

    The `status` arm stays although `no_rule_match` is only raised before `consume_document()`
    (email_automation/pipeline.py): were it ever written on a charged row, charged-means-
    reviewable (decision-log #22) says it falls to `unposted` instead of disappearing.
    """
    return or_(
        EmailDocument.status != "skipped",
        EmailDocument.reason_code.is_distinct_from(HIDDEN_REASON),
    )


def _wants_a_human():
    """The `review` chip's predicate: a parked document, and nothing else (§18).

    A clearable cause (one setting, many rows) does not belong on a chip that lists documents
    (one decision each): those rows sit under `unposted` carrying `Open settings`, and are
    found under All → Not posted, or by support on `#/admin/email` (§24). Since #22 every
    charged refusal parks as `pending_review`.
    """
    return EmailDocument.status == PENDING


def _chip_expr():
    """Which ledger bucket a row is in, as SQL — **the only definition there is.**

    Three of the four buckets are chips. `NOISE` cannot be passed as a `filter` and is
    reachable only under `today` and `all`.

    The list filters on it and the counts group by it, so a row cannot be counted under one
    chip and listed under another. Exactly one bucket per row: `counts["all"]` is their sum.

    `status == "skipped"` is the pre-charge marker (`_park_or_finish` writes `"skipped" if
    charged is None else "failed"`; every other writer sits upstream of `consume_document()`).
    The noise split is by `NOISE_REASONS` (§14, §18), not by the charge.

    A stuck `received` row falls to `unposted` on purpose: it did not post, and it says the
    machine stopped mid-document. A `skipped` row with a NULL `reason_code` falls there too
    (`NULL IN (...)` is NULL): an unexplained skip is a row a reader should see.

    ponytail: a CASE in the WHERE clause cannot use an index. Correct at this repo's volumes
    (largest business table holds 342 rows — docs/SQL_PERFORMANCE_AUDIT.md); if a BU ever
    grows into it, expand the CASE back into explicit clauses keyed off this function so
    there is still one place to read.
    """
    return case(
        (EmailDocument.status == "posted", "success"),
        (_wants_a_human(), "review"),
        (
            and_(
                EmailDocument.status == "skipped",
                EmailDocument.reason_code.in_(NOISE_REASONS),
            ),
            NOISE,
        ),
        else_="unposted",
    )


def _manual_row(card: CreditCard, task: OCRTask, name: str | None) -> ActivityRow:
    """A manual scan, as a row of the same shape an email document produces.

    A posted scan is timestamped by `submitted_at`. One never posted is timestamped by when it
    was charged and wears `status="scanned"`: nothing can resume it, because line items are
    never persisted. `_manual_when` is the same rule in SQL.

    The pending-only fields stay at their defaults: `total: 0.00` would be a wrong number, not
    a missing one (as in `_summarise`).

    `name` is the scanner, resolved in bulk by the caller.

    `input_tax_owed` needs `tax_amt`, stamped with the JV since 20260929000000; an older card
    has none and owes nothing as far as anyone knows.
    """
    posted = card.submitted_at is not None
    return ActivityRow(
        id=str(card.id),
        source="manual",
        created_at=card.submitted_at if posted else card.created_at,
        attachment=task.original_filename,
        status="posted" if posted else "scanned",
        bank_code=card.bank_code,
        doc_no=card.doc_no,
        jv_no=card.jv_no,
        posted_by_name=name,
        input_tax_owed=owes_input_tax(card),
        card_id=str(card.id),
    )


def _email_row(e: EmailDocument, card: CreditCard | None) -> ActivityRow:
    """An email document, plus what only its card knows: whether its input tax is still
    owed, and the card id the input-tax endpoints are keyed on (CA-111)."""
    row = ActivityRow(**to_review_row(e).model_dump(), source="email")
    if card is not None:
        row.card_id = str(card.id)
        row.input_tax_owed = owes_input_tax(card)
    return row


async def _email_cards(
    db: AsyncSession, tenant_id: uuid.UUID, emails: Sequence[EmailDocument]
) -> dict[Any, CreditCard]:
    """The live cards behind the window's posted email rows, by task — one query, and none at
    all when nothing in the window has posted. Only a posted row can owe input tax; a pending
    one's card is not posted yet, and a duplicate never got a card."""
    tasks = [e.task_id for e in emails if e.status == "posted" and e.task_id is not None]
    if not tasks:
        return {}
    cards = await db.execute(
        select(CreditCard).where(
            CreditCard.tenant_id == tenant_id,
            CreditCard.task_id.in_(tasks),
            CreditCard.deleted_at.is_(None),
        )
    )
    return {c.task_id: c for c in cards.scalars().all()}


def _day_start() -> datetime:
    """Midnight ICT of the day the reader is having. Aware, so Postgres compares it against
    a `timestamptz` column without either side guessing at a zone."""
    return datetime.now(ICT).replace(hour=0, minute=0, second=0, microsecond=0)


def _counts_stmt(tenant_id: uuid.UUID, day_start: datetime, narrow: Narrow | None = None):
    """Every bucket's count, in one GROUP BY.

    The counts span the tenant's whole history. The one clock is `day_start`, which is the
    Today filter's whole definition.
    """
    # Group by the output column's name, never the CASE again: SQLAlchemy would render it a
    # second time with fresh bind parameters and Postgres rejects the SELECT's CASE as
    # ungrouped. `email_documents` has no `chip` column, so the bare name resolves to the
    # output. `literal_binds` compilation hides this, hence
    # `test_the_chip_is_grouped_by_name_not_by_a_second_case`.
    return (
        select(
            _chip_expr().label("chip"),
            func.count().label("n"),
            # Today rides the same GROUP BY rather than costing a round trip.
            func.count().filter(EmailDocument.created_at >= day_start).label("today"),
        )
        .where(EmailDocument.tenant_id == tenant_id, _visible(), *_email_narrow(narrow))
        .group_by(literal_column("chip"))
    )


def _email_stmt(
    tenant_id: uuid.UUID,
    chip: str | None,
    since: datetime | None = None,
    narrow: Narrow | None = None,
):
    """The window, filtered by the same expression the counts group by.

    `chip` is None for `all` and for `today` — neither selects on state; what narrows
    `today` is `since`. Neither escapes `_visible()`.
    """
    stmt = select(EmailDocument).where(
        EmailDocument.tenant_id == tenant_id, _visible(), *_email_narrow(narrow)
    )
    if chip is not None:
        stmt = stmt.where(_chip_expr() == chip)
    if since is not None:
        stmt = stmt.where(EmailDocument.created_at >= since)
    return stmt.order_by(EmailDocument.created_at.desc())


# When a manual row happened, as `_manual_row` timestamps it: posted → when it became a JV,
# never posted → when it was scanned (and charged).
_manual_when = func.coalesce(CreditCard.submitted_at, CreditCard.created_at)


def _manual_where(tenant_id: uuid.UUID):
    """Manual scans only: email ingestion calls the same `finalize_extraction`, so every
    ingested document also has a `credit_cards` row, and the NOT EXISTS keeps it from showing
    twice.

    No charge predicate: a failed extraction is refunded before `finalize_extraction`, so a
    `credit_cards` row means it was charged.
    """
    ingested = select(EmailDocument.id).where(EmailDocument.task_id == CreditCard.task_id).exists()
    return (
        CreditCard.tenant_id == tenant_id,
        CreditCard.deleted_at.is_(None),
        ~ingested,
    )


def _manual_stmt(
    tenant_id: uuid.UUID,
    since: datetime | None = None,
    posted: bool | None = None,
    narrow: Narrow | None = None,
):
    """The manual window. `posted` narrows it — see `MANUAL_CHIPS`."""
    stmt = (
        select(CreditCard, OCRTask)
        .join(OCRTask, OCRTask.id == CreditCard.task_id)
        .where(*_manual_where(tenant_id), *_manual_narrow(narrow))
    )
    if posted is True:
        stmt = stmt.where(CreditCard.submitted_at.is_not(None))
    elif posted is False:
        stmt = stmt.where(CreditCard.submitted_at.is_(None))
    if since is not None:
        stmt = stmt.where(_manual_when >= since)
    return stmt.order_by(_manual_when.desc())


def _manual_counts_stmt(tenant_id: uuid.UUID, day_start: datetime, narrow: Narrow | None = None):
    """Posted, never-posted and today's manual scans, in one round trip."""
    return (
        select(
            func.count().filter(CreditCard.submitted_at.is_not(None)).label("posted"),
            func.count().filter(CreditCard.submitted_at.is_(None)).label("unposted"),
            func.count().filter(_manual_when >= day_start).label("today"),
        )
        # The join is for `_manual_narrow`'s filename search; every card has its task.
        .join(OCRTask, OCRTask.id == CreditCard.task_id)
        .where(*_manual_where(tenant_id), *_manual_narrow(narrow))
    )


# PMS days (CA-119), the third source: one row per BU × Data Bank day. Same chips, by status:
# parked = `review`, posted = `success`, rejected or failed = `unposted`. `received` (a day
# being read right now) is in no view.
_PMS_VISIBLE = (PENDING, "posted", "rejected", "failed")


def _pms_chip_expr():
    return case(
        (PmsEvent.status == PENDING, "review"),
        (PmsEvent.status == "posted", "success"),
        else_="unposted",
    )


def _pms_counts_stmt(tenant_id: uuid.UUID, day_start: datetime, narrow: Narrow | None = None):
    """Every chip's PMS count, in one round trip."""
    return select(
        func.count().filter(PmsEvent.status == PENDING).label("review"),
        func.count().filter(PmsEvent.status == "posted").label("success"),
        func.count().filter(PmsEvent.status.in_(("rejected", "failed"))).label("unposted"),
        func.count().filter(PmsEvent.created_at >= day_start).label("today"),
    ).where(
        PmsEvent.tenant_id == tenant_id, PmsEvent.status.in_(_PMS_VISIBLE), *_pms_narrow(narrow)
    )


def _pms_stmt(
    tenant_id: uuid.UUID,
    chip: str | None,
    since: datetime | None = None,
    narrow: Narrow | None = None,
):
    stmt = select(PmsEvent).where(
        PmsEvent.tenant_id == tenant_id, PmsEvent.status.in_(_PMS_VISIBLE), *_pms_narrow(narrow)
    )
    if chip is not None:
        stmt = stmt.where(_pms_chip_expr() == chip)
    if since is not None:
        stmt = stmt.where(PmsEvent.created_at >= since)
    return stmt.order_by(PmsEvent.created_at.desc())


async def _pms_counts(
    db: AsyncSession, tenant_id: uuid.UUID, day_start: datetime, narrow: Narrow | None = None
):
    return (await db.execute(_pms_counts_stmt(tenant_id, day_start, narrow))).one()


def _dmy(iso: str) -> str:
    """`2024-09-05` → `05/09/2024`, the API's date convention for a document's date."""
    y, m, d = (iso.split("-") + ["", ""])[:3]
    return f"{d}/{m}/{y}" if y and m and d else iso


def _pms_row(e: PmsEvent) -> ActivityRow:
    """A PMS day, as a row of the shape an email document produces.

    `bank_code` is `PMS` and `doc_no` the day, so the Document column reads `PMS 05/09/2024`
    over `Comanche · Daily`. While parked, `unmapped`/`guessed` name the PMS codes the flags
    are about, which `QueueRow.reasonFor` prints.
    """
    hook = e.payload or {}
    p = (e.review_payload or {}) if e.status == PENDING else {}
    day = _dmy(str(hook.get("DocDate") or "")[:10])
    return ActivityRow(
        id=str(e.id),
        source="pms",
        created_at=e.created_at,
        attachment=f"{hook.get('InterfaceName') or ''} · {hook.get('DocType') or ''}",
        status=e.status,
        bank_code="PMS",
        doc_no=day,
        doc_date=day if p else None,
        line_count=len(p.get("rows") or []),
        flags=p.get("flags") or [],
        unmapped=short_labels(p.get("missing") or []),
        guessed=short_labels(p.get("ai") or []),
        jv_no=e.jv_no,
        reason_code=e.reason_code,
        error_message=e.error_message,
        reviewed_by_name=e.reviewed_by_name,
        reviewed_at=e.reviewed_at,
    )


async def _pms_rows(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    chip: str | None,
    since: datetime | None,
    window: int,
    narrow: Narrow | None = None,
) -> list[ActivityRow]:
    stmt = _pms_stmt(tenant_id, chip, since, narrow).limit(window)
    days = (await db.execute(stmt)).scalars().all()
    return [_pms_row(d) for d in days]


# `limit + offset` past which a page is built from keys, not rows: a deep window pays two
# round trips per source to avoid hydrating the whole window.
DEEP_WINDOW = 500


async def _deep_rows(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    chip: str | None,
    since: datetime | None,
    narrow: Narrow | None,
    wants_manual: bool,
    email_stmt,
    manual_stmt,
    offset: int,
    limit: int,
) -> list[ActivityRow]:
    """The page at `offset`, without loading the `offset` rows before it.

    1. **Keys.** Each source's own statement, reduced to `(id, when)`, ordered `when DESC, id
       DESC`, `LIMIT limit+offset`. `when` is what `_email_row` / `_manual_row` / `_pms_row`
       put in `created_at`, so the merge sorts on the same value the rows would have carried.
    2. **Slice.** Concatenated email → manual → PMS and stable-sorted, as the shallow path
       does, then `[offset : offset+limit]` — at most `limit` ids.
    3. **Rows.** Only those ids are loaded, per source, and `_email_cards` / `username_map`
       look up for that page alone.

    Ties have no promised order on the shallow path; here they break by `id`, so two tied rows
    can swap places across `DEEP_WINDOW` (rare: microsecond `timestamptz`).
    """
    window = offset + limit

    def keyed(stmt, model, when):
        return (
            stmt.with_only_columns(model.id, when, maintain_column_froms=True)
            .order_by(None)
            .order_by(when.desc(), model.id.desc())
            .limit(window)
        )

    # (when, source, id): 0 email, 1 manual, 2 PMS — the order the shallow path concatenates in.
    keys: list[tuple[datetime, int, Any]] = []
    for rank, stmt, model, when in (
        (0, email_stmt, EmailDocument, EmailDocument.created_at),
        (1, manual_stmt if wants_manual else None, CreditCard, _manual_when),
        (2, _pms_stmt(tenant_id, chip, since, narrow), PmsEvent, PmsEvent.created_at),
    ):
        if stmt is None:
            continue
        found = (await db.execute(keyed(stmt, model, when))).all()
        keys += [(w or _EPOCH, rank, i) for i, w in found]
    keys.sort(key=lambda k: k[0], reverse=True)
    page = keys[offset : offset + limit]

    def ids(rank: int) -> list[Any]:
        return [i for _, r, i in page if r == rank]

    built: dict[tuple[int, Any], ActivityRow] = {}
    if ids(0):
        emails = (
            (
                await db.execute(
                    select(EmailDocument).where(
                        EmailDocument.tenant_id == tenant_id, EmailDocument.id.in_(ids(0))
                    )
                )
            )
            .scalars()
            .all()
        )
        cards = await _email_cards(db, tenant_id, emails)
        built.update({(0, e.id): _email_row(e, cards.get(e.task_id)) for e in emails})
    if ids(1):
        manuals = (
            await db.execute(
                select(CreditCard, OCRTask)
                .join(OCRTask, OCRTask.id == CreditCard.task_id)
                .where(CreditCard.tenant_id == tenant_id, CreditCard.id.in_(ids(1)))
            )
        ).all()
        names = await username_map(db, [c.carmen_user_id for c, _ in manuals])
        built.update(
            {
                (1, c.id): _manual_row(c, t, names.get(str(c.carmen_user_id or "")))
                for c, t in manuals
            }
        )
    if ids(2):
        days = (
            (
                await db.execute(
                    select(PmsEvent).where(PmsEvent.tenant_id == tenant_id, PmsEvent.id.in_(ids(2)))
                )
            )
            .scalars()
            .all()
        )
        built.update({(2, d.id): _pms_row(d) for d in days})
    # A row deleted since phase 1 is simply absent.
    return [built[(r, i)] for _, r, i in page if (r, i) in built]


async def list_activity(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    filter: str,
    limit: int,
    offset: int,
    narrow: Narrow | None = None,
) -> ActivityPage:
    """`GET /api/v1/credit-card/activity` — see the route's docstring for the filters."""
    if filter not in CHIPS:
        filter = "all"
    chip = filter if filter in STATUS_CHIPS else None
    day_start = _day_start()
    since = day_start if filter == TODAY else None

    email_stmt = _email_stmt(tenant_id, chip, since, narrow)
    wants_manual = filter in MANUAL_CHIPS
    manual_stmt = _manual_stmt(tenant_id, since, MANUAL_CHIPS.get(filter), narrow)

    # Counts span every row the reader's narrowing admits, not the page: one GROUP BY for
    # email plus one aggregate each for manual and PMS, rather than a round trip per chip.
    groups = (await db.execute(_counts_stmt(tenant_id, day_start, narrow))).all()
    manual = (await db.execute(_manual_counts_stmt(tenant_id, day_start, narrow))).one()
    pms = await _pms_counts(db, tenant_id, day_start, narrow)
    counts = dict.fromkeys(LEDGER_BUCKETS, 0)
    for g in groups:
        counts[g.chip] += g.n
    counts["success"] += manual.posted
    counts["unposted"] += manual.unposted
    for bucket in STATUS_CHIPS:
        counts[bucket] += getattr(pms, bucket)
    counts["all"] = sum(counts.values())
    # After `all`, deliberately: Today is a window over the chips, not a pile beside them.
    counts[TODAY] = sum(g.today for g in groups) + manual.today + pms.today

    # The chip's own size, so the Pager never counts a different pile than the table lists.
    total = counts[filter]

    # ponytail: merged in Python, not a SQL UNION; fine for the first pages. Past `DEEP_WINDOW`
    # it hands over to `_deep_rows`, which sorts keys instead of rows (20,000 hydrated rows
    # was 1.1 s at the last page, p50).
    window = limit + offset
    if window > DEEP_WINDOW:
        deep = await _deep_rows(
            db, tenant_id, chip, since, narrow, wants_manual, email_stmt, manual_stmt, offset, limit
        )
        return ActivityPage(total=total, limit=limit, offset=offset, data=deep, counts=counts)
    emails = (await db.execute(email_stmt.limit(window))).scalars().all()
    cards = await _email_cards(db, tenant_id, emails)
    rows = [_email_row(e, cards.get(e.task_id)) for e in emails]
    if wants_manual:
        manuals = (await db.execute(manual_stmt.limit(window))).all()
        # `ocr_sessions` is the only table holding the username; business tables carry the
        # opaque `carmen_user_id`. An unresolvable id is absent and the row names nobody.
        names = await username_map(db, [c.carmen_user_id for c, _ in manuals])
        rows += [
            _manual_row(card, task, names.get(str(card.carmen_user_id or "")))
            for card, task in manuals
        ]
    rows += await _pms_rows(db, tenant_id, chip, since, window, narrow)
    rows.sort(key=lambda r: r.created_at or _EPOCH, reverse=True)

    return ActivityPage(
        total=total,
        limit=limit,
        offset=offset,
        data=rows[offset : offset + limit],
        counts=counts,
    )
