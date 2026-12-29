"""The settings API behind email_settings_ui.mjs: our real schema, validation, merge and
response code over rows held in memory. No database, no Carmen, nothing leaves the machine.

    cd backend && venv/Scripts/python.exe ../scripts/qa/email_settings_stub.py [port, 8019]

One row per `bu`, so the browser checks can run side by side. `POST /ctl/{bu}` sets a BU's row,
its package (`entitled`), a neighbour's tax IDs (`other_tax`) and a delay on writes; `GET
/ctl/{bu}` reads back what is stored.
"""

import asyncio
import os
import sys
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

os.environ["DATABASE_URL"] = "postgresql+asyncpg://x:x@127.0.0.1:1/none"
os.environ["APP_DEBUG"] = "true"
os.environ["IMAP_HOST"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402

from app.exceptions import ConflictError, FieldValidationError  # noqa: E402
from app.models.schemas.email_automation import SettingsIn, TokenIn  # noqa: E402
from app.services.email_automation import ingest_settings as es  # noqa: E402

BANKS = [("BBL", "Bangkok Bank"), ("KBANK", "Kasikornbank"), ("KTC", "Krungthai Card"),
         ("SCB", "Siam Commercial Bank")]
TOKEN = {"configured": True, "fingerprint": "9c1f3a2b", "verified_at": "2026-12-28T20:00:00+00:00",
         "carmen_uri": "https://hotel.carmenwork.com"}
BUS: dict[str, dict] = {}
here: ContextVar[str] = ContextVar("bu")


def bu_state(bu: str) -> dict:
    return BUS.setdefault(bu, {"row": None, "entitled": True, "other_tax": [], "delay": 0})


def answer(value):
    async def fn(*_args, **_kwargs):
        return value(bu_state(here.get())) if callable(value) else value

    return fn


es._active_bank_codes = answer({c for c, _ in BANKS})
es._settlement_bank_codes = answer({"KBANK"})
es._bank_tax_ids = answer({"0107536000315"})
es.is_entitled = answer(lambda s: s["entitled"])
es.get_settings = answer(lambda s: s["row"])
es.document_counts = answer({"documents_total": 12, "last_received_at": "2026-12-28T03:00:00+00:00"})


def tenant(bu: str):
    here.set(bu)
    return SimpleNamespace(id=uuid4(), host="hotel.carmenwork.com", bu_code=bu)


class NoDB:
    """The one query `save_settings` makes itself: the other BUs' tax IDs."""

    async def execute(self, *_):
        others = [SimpleNamespace(tax_ids=bu_state(here.get())["other_tax"])]
        return SimpleNamespace(scalars=lambda: iter(others))

    async def scalar(self, *_):
        return None

    def add(self, _row):
        pass

    async def commit(self):
        pass

    async def refresh(self, _row):
        pass


app = FastAPI()


@app.exception_handler(FieldValidationError)
@app.exception_handler(ConflictError)
async def refused(_: Request, exc: Exception):
    status = 409 if isinstance(exc, ConflictError) else 422
    body = {"detail": str(exc), "code": getattr(exc, "code", None)}
    return JSONResponse({**body, "errors": getattr(exc, "errors", None) or []}, status)


@app.post("/ctl/{bu}")
async def set_state(bu: str, request: Request):
    body = await request.json()
    row = {"tenant_id": None, "enabled": False, "enabled_at": None, "auto_post": False,
           "ingest_tag": "a1b2c3d4", "owner_emails": [], "tax_ids": [], "rules": [],
           "gmail_confirmed_at": None, "gmail_confirm_code": None, "gmail_confirm_at": None,
           "settings_saved_at": None, **body.pop("row")}
    BUS.pop(bu, None)
    bu_state(bu).update(body, row=SimpleNamespace(**row))
    return {}


@app.get("/ctl/{bu}")
async def get_state(bu: str):
    row = bu_state(bu)["row"]
    return {"rules": row.rules, "tax_ids": row.tax_ids, "owner_emails": row.owner_emails}


@app.get("/api/v1/carmen/bank-codes")
async def bank_codes():
    return {"banks": [{"code": c, "name": n} for c, n in BANKS]}


@app.get("/api/v1/carmen/settings")
async def read(bu: str):
    t = tenant(bu)
    return await es.build_settings_response(NoDB(), t, bu_state(bu)["row"])


@app.put("/api/v1/carmen/settings")
async def write(payload: SettingsIn):
    t = tenant(payload.bu)
    await asyncio.sleep(bu_state(payload.bu)["delay"])
    row = await es.save_settings(NoDB(), t, payload)
    return await es.build_settings_response(NoDB(), t, row)


@app.get("/api/v1/carmen/settings/token")
async def read_token():
    return TOKEN


@app.put("/api/v1/carmen/settings/token")
async def write_token(_: TokenIn):
    return TOKEN


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8019
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
