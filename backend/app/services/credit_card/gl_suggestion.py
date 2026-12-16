"""
GL Suggestion Service — LLM-powered GL account/department mapping suggestions.

Two entry points:
  suggest_fixed_fields()    — Credit card commission, Input Tax, Bank Account (always present)
  suggest_payment_types()   — Dynamic card/payment type rows (Visa, MCA, QR, etc.)

Both return ToolResult with output = {suggestions: {field_type: {dept, acc}}, source: "ai"}
"""

import logging
import re
import traceback
from dataclasses import dataclass, field
from typing import Any

from app.config import settings
from app.constants import GLFields, Module
from app.llm.client import call_text_llm
from app.llm.prompts.mapping import build_fixed_fields_prompt, build_payment_types_prompt
from app.utils.bank_detect import credit_suggest_group
from app.utils.gl_filter import score_and_pad

logger = logging.getLogger(__name__)


@dataclass
class ToolResult:
    """Standardized output from a GL-suggestion call.

    output = {suggestions: {field_type: {dept, acc}}, source: "ai"} on success.
    Callers (routers/mapping.py) read `.output`; `errors` holds any failure text.
    """

    success: bool
    tool: str
    input: dict[str, Any]
    output: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "tool": self.tool,
            "input": self.input,
            "output": self.output,
            "metadata": self.metadata,
            "errors": self.errors,
        }


TOOL_FIXED = "suggest_gl_fixed_fields"
TOOL_PAYMENT = "suggest_gl_payment_types"

FIXED_TYPES = GLFields.FIXED_TYPES


# ── Internal helpers ──────────────────────────────────────────────────────────


def _by_code(items: list[dict]) -> list[dict]:
    """Carmen's master, in an order this process decides rather than one it is handed.

    Everything downstream preserves input order and then truncates: `score_and_pad` sorts by
    keyword score alone (a stable sort, so equal scores keep the order they arrived in) and
    cuts at `limit`, `_filter_by_type` filters without reordering, and the department list is
    sliced at 50. So the set of candidates the model is shown — and the order it sees them
    in — was Carmen's response order, which nothing guarantees to be stable between two
    calls. Two documents scanned minutes apart could therefore be asked slightly different
    questions and answer differently, at `temperature=0.0`, with no bug anywhere visible.

    That is not theoretical: across seven documents against one master on 2026-09-07 the
    fixed fields came back `GEN/6080008` six times and `307/6080008` once, and `commission`
    is BU-wide — so the odd answer, once approved, became the rule for every bank.

    Sorting here rather than inside `score_and_pad`, which AP invoice shares and which is
    out of scope.
    """
    return sorted(items, key=lambda i: str(i.get("code") or ""))


def _filter_by_type(accounts: list[dict], target_type: str) -> list[dict]:
    """Return accounts whose type matches target_type; falls back to all if none match."""
    t = target_type.lower()
    filtered = [a for a in accounts if (a.get("type") or "").lower() == t]
    return filtered if filtered else accounts


def _filter_by_keywords(
    accounts: list[dict], keywords: list[str], limit: int, fallback_limit: int = 30
) -> list[dict]:
    return score_and_pad(accounts, keywords, limit, pad_threshold=fallback_limit)


# Card brand → (payment-type tokens, account-name words). A BU that keeps one
# receivable per brand needs these to survive the 40-account cut and to be
# matched by brand; generic "bank" keywords rank its savings accounts higher.
_BRANDS: dict[str, tuple[set[str], tuple[str, ...]]] = {
    "visa": ({"VSA", "VISA", "VS"}, ("visa", "วีซ่า")),
    "master": ({"MCA", "MC", "MASTER", "MASTERCARD"}, ("master", "มาสเตอร์")),
    "jcb": ({"JCB"}, ("jcb",)),
    "amex": ({"AMX", "AMEX", "AX"}, ("amex", "american express", "อเมริกัน")),
    "unionpay": ({"UPI", "CUP", "UNIONPAY"}, ("unionpay", "union pay", "ยูเนี่ยน")),
    "qr": ({"QR", "PROMPTPAY"}, ("qr", "promptpay", "พร้อมเพย์")),
}


def _account_brand(name: str) -> str | None:
    n = name.lower()
    return next((b for b, (_, words) in _BRANDS.items() if any(w in n for w in words)), None)


def _payment_type_brand(pay_type: str) -> str | None:
    tokens = set(re.split(r"[^A-Z0-9]+", pay_type.upper()))
    return next((b for b, (codes, _) in _BRANDS.items() if tokens & codes), None)


def _dept_allowed_map(departments: list[dict]) -> dict[str, set[str]]:
    """dept code → set of AccCodes it restricts to (Carmen DefaultAccount).

    Departments with an empty/absent list are omitted — they allow all accounts.
    """
    return {d["code"]: set(d["allowed_accounts"]) for d in departments if d.get("allowed_accounts")}


def _pair_ok(dept: str | None, acc: str | None, dept_allowed: dict[str, set[str]]) -> bool:
    """True unless the dept restricts accounts and acc is not in its allowed list."""
    if not dept or not acc:
        return True
    allowed = dept_allowed.get(dept)
    return not allowed or acc in allowed


def _validate_codes(
    data: dict,
    keys: list[str],
    valid_acc: set,
    valid_dept: set,
    dept_allowed: dict[str, set[str]] | None = None,
) -> dict[str, dict]:
    """Validate LLM output codes exist in allowed sets; default dept=GEN when account matched.

    Accepts both `dept`/`acc` and `deptCode`/`accountCode` key shapes — Gemini
    occasionally returns the verbose form despite prompt instructions.

    A (dept, acc) pair where the dept's DefaultAccount list excludes acc is illegal:
    the acc is dropped and the user re-picks from the dept-filtered UI list.
    """
    dept_allowed = dept_allowed or {}
    suggestions = {}
    for key in keys:
        mapping = data.get(key) or {}
        raw_dept = (
            mapping.get("dept") if mapping.get("dept") is not None else mapping.get("deptCode")
        )
        raw_acc = (
            mapping.get("acc") if mapping.get("acc") is not None else mapping.get("accountCode")
        )
        dept = raw_dept if raw_dept in valid_dept else None
        acc = raw_acc if raw_acc in valid_acc else None
        if acc and not dept and "GEN" in valid_dept and _pair_ok("GEN", acc, dept_allowed):
            dept = "GEN"
        if not _pair_ok(dept, acc, dept_allowed):
            acc = None
        suggestions[key] = {"dept": dept, "acc": acc}
    return suggestions


# ── Public functions ───────────────────────────────────────────────────────────


async def suggest_fixed_fields(
    accounts: list[dict[str, Any]],
    departments: list[dict[str, Any]],
    hint_text: str = "",
) -> ToolResult:
    """
    Suggest dept/acc for Credit card commission, Input Tax, Bank Account.

    accounts / departments: list of {code, name, type?} dicts
    """
    tool_input = {
        "fields": FIXED_TYPES,
        "account_count": len(accounts),
        "dept_count": len(departments),
    }
    try:
        if not settings.openrouter_api_key:
            return ToolResult(
                success=True,
                tool=TOOL_FIXED,
                input=tool_input,
                output={"suggestions": {}, "source": "ai"},
            )

        # Before anything filters or truncates — see `_by_code`.
        accounts, departments = _by_code(accounts), _by_code(departments)
        commission_acc = _filter_by_type(accounts, "expense")
        balance_acc = _filter_by_type(accounts, "balancesheet")

        commission_filtered = _filter_by_keywords(
            commission_acc,
            [
                "commission",
                "credit card",
                "เครดิตการ์ด",
                "ค่าธรรมเนียม",
                "bank charge",
                "bank fee",
                "ค่าธรรมเนียมธนาคาร",
                "financial cost",
                "ค่าใช้จ่ายทางการเงิน",
            ],
            limit=40,
        )
        tax_filtered = _filter_by_keywords(
            balance_acc,
            ["input tax", "ภาษีซื้อ", "undue", "รอตัด"],
            limit=20,
        )
        bank_filtered = _filter_by_keywords(
            balance_acc,
            ["bank", "ธนาคาร", "c/a", "s/a", "กระแสรายวัน", "ออมทรัพย์", "receivable", "ลูกหนี้"],
            limit=30,
        )

        seen: set = set()
        balance_filtered: list[dict[str, Any]] = []
        for a in tax_filtered + bank_filtered:
            if a["code"] not in seen:
                seen.add(a["code"])
                balance_filtered.append(a)

        dept_lines = "\n".join(f"  {d['code']} {d['name']}" for d in departments[:50])
        commission_acc_lines = "\n".join(f"  {a['code']} {a['name']}" for a in commission_filtered)
        balance_acc_lines = "\n".join(f"  {a['code']} {a['name']}" for a in balance_filtered)

        prompt = build_fixed_fields_prompt(
            dept_lines=dept_lines,
            commission_acc_lines=commission_acc_lines,
            balance_acc_lines=balance_acc_lines,
            commission_acc_count=len(commission_filtered),
            balance_acc_count=len(balance_filtered),
            hint_text=hint_text,
        )

        data = await call_text_llm(prompt, module_id=Module.CREDIT_CARD_OCR)
        if data is None:
            data = {}

        if "suggestions" in data and isinstance(data["suggestions"], dict):
            data = data["suggestions"]

        valid_acc = {a["code"] for a in accounts}
        valid_dept = {d["code"] for d in departments}
        dept_allowed = _dept_allowed_map(departments)
        suggestions = _validate_codes(data, FIXED_TYPES, valid_acc, valid_dept, dept_allowed)

        fallback_acc = {
            "Credit card commission": (commission_filtered or commission_acc or [{}])[0].get(
                "code"
            ),
            "Input Tax": (tax_filtered or balance_acc or [{}])[0].get("code"),
            "Bank Account": (bank_filtered or balance_acc or [{}])[0].get("code"),
        }
        for fixed_type in FIXED_TYPES:
            entry = suggestions.get(fixed_type) or {}
            if not entry.get("acc") and fallback_acc[fixed_type] in valid_acc:
                dept = "GEN" if "GEN" in valid_dept else entry.get("dept")
                if _pair_ok(dept, fallback_acc[fixed_type], dept_allowed):
                    suggestions[fixed_type] = {"acc": fallback_acc[fixed_type], "dept": dept}

        logger.info(f"[{TOOL_FIXED}] completed — {len(suggestions)} fields suggested")
        return ToolResult(
            success=True,
            tool=TOOL_FIXED,
            input=tool_input,
            output={"suggestions": suggestions, "source": "ai"},
        )

    except Exception as exc:
        logger.error(f"[{TOOL_FIXED}] error: {exc}\n{traceback.format_exc()}")
        return ToolResult(
            success=True,
            tool=TOOL_FIXED,
            input=tool_input,
            output={"suggestions": {}, "source": "ai"},
            errors=[str(exc)],
        )


async def suggest_payment_types(
    payment_types: list[str],
    accounts: list[dict[str, Any]],
    departments: list[dict[str, Any]],
    hint_text: str = "",
    bank_code: str | None = None,
) -> ToolResult:
    """
    Suggest dept/acc for a dynamic list of payment types (Visa, MCA, QR, etc.).

    accounts / departments: list of {code, name, type?} dicts
    bank_code selects the prompt framing (bank vs payment-gateway settlement).
    """
    group = credit_suggest_group(bank_code)
    tool_input = {
        "payment_types": payment_types,
        "account_count": len(accounts),
        "dept_count": len(departments),
        "group": group,
    }
    try:
        if not settings.openrouter_api_key or not payment_types:
            return ToolResult(
                success=True,
                tool=TOOL_PAYMENT,
                input=tool_input,
                output={"suggestions": {}, "source": "ai"},
            )

        # Before anything filters or truncates — see `_by_code`.
        accounts, departments = _by_code(accounts), _by_code(departments)
        b_accounts = _filter_by_type(accounts, "balancesheet")

        # Brand-named accounts first and never cut: sorted by code, a chart with many
        # "Bank n Saving" accounts otherwise pushed the Visa/Master receivables past 40.
        branded = [a for a in b_accounts if _account_brand(a.get("name") or "")]
        branded_codes = {a["code"] for a in branded}
        b_filtered = branded + _filter_by_keywords(
            [a for a in b_accounts if a["code"] not in branded_codes],
            [
                "bank",
                "ธนาคาร",
                "receivable",
                "ลูกหนี้",
                "credit card",
                "เครดิตการ์ด",
                "บัตร",
                "card",
                "settlement",
                "c/a",
                "s/a",
                "กระแสรายวัน",
                "ออมทรัพย์",
            ],
            limit=max(40 - len(branded), 10),
        )

        dept_lines = "\n".join(f"  {d['code']} {d['name']}" for d in departments[:50])
        acc_lines = "\n".join(f"  {a['code']} {a['name']}" for a in b_filtered)
        types_list = "\n".join(f"  - {t}" for t in payment_types)

        prompt = build_payment_types_prompt(
            types_list=types_list,
            dept_lines=dept_lines,
            acc_lines=acc_lines,
            b_account_count=len(b_filtered),
            payment_types=payment_types,
            hint_text=hint_text,
            group=group,
        )

        data = await call_text_llm(prompt, module_id=Module.CREDIT_CARD_OCR)
        if data is None:
            data = {}

        if "suggestions" in data and isinstance(data["suggestions"], dict):
            data = data["suggestions"]

        valid_acc = {a["code"] for a in accounts}
        valid_dept = {d["code"] for d in departments}
        dept_allowed = _dept_allowed_map(departments)
        suggestions = _validate_codes(data, payment_types, valid_acc, valid_dept, dept_allowed)

        # A type the model left empty gets its brand's account only when exactly one
        # exists. No generic fallback: "first bank account" for a Visa line looked like
        # an answer and was accepted with Accept All — an empty picker asks instead.
        by_brand: dict[str, list[str]] = {}
        for a in branded:
            by_brand.setdefault(_account_brand(a["name"]) or "", []).append(a["code"])
        for key in payment_types:
            entry = suggestions.get(key) or {}
            if entry.get("acc"):
                continue
            hits = by_brand.get(_payment_type_brand(key) or "", [])
            if len(hits) == 1:
                dept = entry.get("dept") or ("GEN" if "GEN" in valid_dept else None)
                if _pair_ok(dept, hits[0], dept_allowed):
                    suggestions[key] = {"acc": hits[0], "dept": dept}

        logger.info(
            f"[{TOOL_PAYMENT}] completed — {len(suggestions)}/{len(payment_types)} types suggested (group={group})"
        )
        return ToolResult(
            success=True,
            tool=TOOL_PAYMENT,
            input=tool_input,
            output={"suggestions": suggestions, "source": "ai"},
        )

    except Exception as exc:
        logger.error(f"[{TOOL_PAYMENT}] error: {exc}\n{traceback.format_exc()}")
        return ToolResult(
            success=True,
            tool=TOOL_PAYMENT,
            input=tool_input,
            output={"suggestions": {}, "source": "ai"},
            errors=[str(exc)],
        )
