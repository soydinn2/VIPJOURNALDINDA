"""Phase 1-2: TradingView webhook receiver and Signal Recap API (read only, no trading)."""
import base64, hashlib, hmac, json, os, re, time, uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import List, Literal, Optional

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import (JSON, Column, DateTime, ForeignKey, MetaData, String, Table,
                        UniqueConstraint, create_engine, func, insert, select, update)
from sqlalchemy.exc import IntegrityError

meta = MetaData()
now = lambda: datetime.now(timezone.utc)
signals = Table("trading_signals", meta,
    Column("id", String(36), primary_key=True),
    Column("owner", String(120), nullable=False, index=True),
    Column("signal_id", String(80), nullable=False),
    Column("symbol", String(24), nullable=False, index=True),
    Column("status", String(16), nullable=False, index=True),
    Column("data", JSON, nullable=False),  # prices are decimal strings
    Column("created_at", DateTime(timezone=True), nullable=False, index=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("owner", "signal_id"))
events = Table("signal_events", meta,  # append only
    Column("id", String(36), primary_key=True),
    Column("signal_pk", String(36), ForeignKey("trading_signals.id"), nullable=False, index=True),
    Column("event", String(24), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False, index=True))
webhooks = Table("webhook_events", meta,
    Column("idempotency_key", String(64), primary_key=True),
    Column("received_at", DateTime(timezone=True), nullable=False))

_engine = None
def db():
    global _engine
    if _engine is None:
        url = os.environ.get("DATABASE_URL", "")
        if not url:
            if os.environ.get("VERCEL"):
                raise HTTPException(503, "DATABASE_URL (PostgreSQL) belum diisi")
            url = "sqlite:///signals_dev.db"
        url = re.sub(r"^postgres(ql)?://", "postgresql+psycopg://", url)
        engine = create_engine(url, pool_pre_ping=True)
        meta.create_all(engine)
        _engine = engine
    return _engine

class Payload(BaseModel):
    source: Literal["tradingview"]
    event: Literal["signal_created", "signal_updated", "signal_cancelled", "signal_expired"]
    signal_id: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")
    strategy: Optional[str] = Field(None, max_length=120)
    symbol: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9._!:-]{3,24}$")
    direction: Optional[Literal["BUY", "SELL"]] = None
    timeframe: Optional[str] = Field(None, max_length=8)
    entry: Optional[Decimal] = Field(None, gt=0)
    stop_loss: Optional[Decimal] = Field(None, gt=0)
    take_profits: Optional[List[Decimal]] = Field(None, min_length=1, max_length=3)
    risk_percent: Optional[Decimal] = Field(None, gt=0, le=100)
    created_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None

def check_levels(d: dict):
    missing = [k for k in ("symbol", "direction", "entry", "stop_loss", "take_profits") if not d.get(k)]
    if missing:
        raise HTTPException(422, f"Field wajib: {', '.join(missing)}")
    sign = 1 if d["direction"] == "BUY" else -1
    levels = [Decimal(d["stop_loss"]), Decimal(d["entry"]), *map(Decimal, d["take_profits"])]
    if any(sign * (b - a) <= 0 for a, b in zip(levels, levels[1:])):
        raise HTTPException(422, "Urutan SL, entry, dan TP tidak sesuai arah")

def view(row) -> dict:
    d, status = dict(row.data), row.status
    exp = d.get("expires_at")
    if status == "PENDING" and exp:
        t = datetime.fromisoformat(exp.replace("Z", "+00:00"))
        if (t if t.tzinfo else t.replace(tzinfo=timezone.utc)) < now():
            status = "EXPIRED"
    return {**d, "id": row.id, "signal_id": row.signal_id, "status": status, "data_source": "tradingview",
            "received_at": row.created_at.isoformat(), "updated_at": row.updated_at.isoformat()}

def build_router(check_owner, auth_on: bool) -> APIRouter:
    r = APIRouter()

    def owner_key() -> str:
        email = os.environ.get("SIGNAL_OWNER_EMAIL", "").lower().strip()
        if not email:
            raise HTTPException(503, "SIGNAL_OWNER_EMAIL belum diisi")
        return re.sub(r"[^a-z0-9]", "_", email)[:120]

    def reader(authorization: str) -> str:
        if not auth_on:  # fail closed
            raise HTTPException(503, "Proteksi login belum aktif")
        owner = owner_key()
        check_owner(owner, authorization)
        return owner

    cache = {"at": 0.0, "items": []}

    class Notice(BaseModel):
        text: str = Field(min_length=1, max_length=1000)
        image: str = Field("", max_length=3_000_000)  # PNG data URL

    @r.post("/api/telegram/notify")
    async def notify(body: Notice, authorization: str = Header("")):
        reader(authorization)  # hanya akun pemilik yang boleh mengirim
        token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if not token or not chat:
            raise HTTPException(503, "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID belum diisi")
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                api = f"https://api.telegram.org/bot{token}"
                if body.image.startswith("data:image/png;base64,"):
                    res = await client.post(f"{api}/sendPhoto", data={"chat_id": chat, "caption": body.text, "parse_mode": "HTML"},
                        files={"photo": ("signal.png", base64.b64decode(body.image.split(",", 1)[1]), "image/png")})
                else:
                    res = await client.post(f"{api}/sendMessage", json={"chat_id": chat, "text": body.text, "parse_mode": "HTML"})
        except httpx.HTTPError:
            raise HTTPException(502, "Telegram tidak bisa dihubungi")
        if res.status_code != 200:  # jangan teruskan URL: berisi token
            raise HTTPException(502, "Telegram menolak: cek token, chat id, dan sudah tekan Start di bot")
        return {"sent": True}

    @r.get("/api/news")
    async def news():
        """Kalender ekonomi minggu ini (ForexFactory), disimpan 1 jam agar tidak kena rate limit."""
        if time.time() - cache["at"] > 3600:
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    res = await client.get("https://nfs.faireconomy.media/ff_calendar_thisweek.json",
                                           headers={"User-Agent": "Mozilla/5.0"})
                res.raise_for_status()
                cache.update(at=time.time(), items=[{k: x.get(k) for k in ("title", "country", "date", "impact")} for x in res.json()])
            except (httpx.HTTPError, ValueError, AttributeError):
                cache["at"] = time.time() - 3300  # coba lagi 5 menit lagi
                if not cache["items"]:
                    raise HTTPException(502, "Kalender berita tidak bisa diambil")
        return {"items": cache["items"]}

    @r.post("/api/integrations/tradingview/webhook")
    async def webhook(request: Request):
        raw = await request.body()
        if len(raw) > 16_384:
            raise HTTPException(413, "Payload terlalu besar")
        try:
            body = json.loads(raw)
            secret = str(body.pop("secret", ""))
        except (ValueError, AttributeError, TypeError):
            raise HTTPException(400, "JSON tidak valid")
        expected = os.environ.get("TRADINGVIEW_WEBHOOK_SECRET", "")
        if not expected or not hmac.compare_digest(secret.encode(), expected.encode()):
            raise HTTPException(401, "Webhook secret salah")
        try:
            p = Payload.model_validate(body)
        except ValidationError as e:
            raise HTTPException(422, [{"field": x["loc"], "error": x["msg"]} for x in e.errors()])
        owner, t = owner_key(), now()
        key = hashlib.sha256((owner + json.dumps(body, sort_keys=True)).encode()).hexdigest()
        new = p.model_dump(mode="json", exclude_none=True, exclude={"source", "event", "signal_id"})
        try:
            with db().begin() as c:  # one transaction: dedupe + signal + event
                if c.execute(select(webhooks).where(webhooks.c.idempotency_key == key)).first():
                    return {"status": "duplicate"}
                c.execute(insert(webhooks).values(idempotency_key=key, received_at=t))
                row = c.execute(select(signals).where(signals.c.owner == owner, signals.c.signal_id == p.signal_id)
                                .with_for_update()).first()
                if p.event == "signal_created":
                    if row:
                        raise HTTPException(409, "signal_id sudah dipakai")
                    check_levels(new)
                    pk = str(uuid.uuid4())
                    c.execute(insert(signals).values(id=pk, owner=owner, signal_id=p.signal_id, status="PENDING",
                        symbol=new["symbol"].upper(), data=new, created_at=t, updated_at=t))
                else:
                    if not row:
                        raise HTTPException(404, "Sinyal tidak ditemukan")
                    if row.status != "PENDING":
                        raise HTTPException(409, "Sinyal sudah ditutup")
                    pk, data = row.id, {**row.data, **new}
                    check_levels(data)
                    status = {"signal_cancelled": "CANCELLED", "signal_expired": "EXPIRED"}.get(p.event, "PENDING")
                    c.execute(update(signals).where(signals.c.id == pk).values(
                        data=data, status=status, symbol=data["symbol"].upper(), updated_at=t))
                c.execute(insert(events).values(id=str(uuid.uuid4()), signal_pk=pk, event=p.event,
                                                payload=body, received_at=t))
        except IntegrityError:
            raise HTTPException(409, "Kiriman bersamaan, ulangi")
        return {"status": "accepted", "id": pk}

    @r.get("/api/signal-recap")
    def recap(page: int = 1, size: int = 20, symbol: str = "", status: str = "",
              date_from: Optional[datetime] = None, date_to: Optional[datetime] = None,
              authorization: str = Header("")):
        q = select(signals).where(signals.c.owner == reader(authorization)).order_by(signals.c.created_at.desc())
        if symbol: q = q.where(signals.c.symbol == symbol.upper())
        if date_from: q = q.where(signals.c.created_at >= date_from)
        if date_to: q = q.where(signals.c.created_at <= date_to)
        with db().connect() as c:
            items = [view(x) for x in c.execute(q)]
        if status: items = [x for x in items if x["status"] == status.upper()]
        page, size = max(page, 1), min(max(size, 1), 100)
        return {"items": items[(page - 1) * size:page * size], "total": len(items), "page": page, "size": size}

    @r.get("/api/signal-recap/summary")
    def summary(authorization: str = Header("")):
        with db().connect() as c:
            items = [view(x) for x in c.execute(select(signals).where(signals.c.owner == reader(authorization)))]
        count = lambda s: sum(x["status"] == s for x in items)
        return {"total": len(items), "pending": count("PENDING"), "cancelled": count("CANCELLED"),
                "expired": count("EXPIRED"),
                "execution_results": None}  # needs verified MT5 deals, never estimated

    def one(c, pk: str, owner: str):
        row = c.execute(select(signals).where(signals.c.id == pk, signals.c.owner == owner)).first()
        if not row:
            raise HTTPException(404, "Sinyal tidak ditemukan")
        return row

    @r.get("/api/signal-recap/{pk}")
    def detail(pk: str, authorization: str = Header("")):
        owner = reader(authorization)
        with db().connect() as c:
            return view(one(c, pk, owner))

    @r.get("/api/signal-recap/{pk}/events")
    def history(pk: str, authorization: str = Header("")):
        owner = reader(authorization)
        with db().connect() as c:
            one(c, pk, owner)
            rows = c.execute(select(events).where(events.c.signal_pk == pk).order_by(events.c.received_at))
            return {"items": [{"event": x.event, "payload": x.payload, "received_at": x.received_at.isoformat()} for x in rows]}

    @r.get("/api/integrations/status")
    @r.get("/api/integrations/tradingview/status")
    def status_(authorization: str = Header("")):
        owner = reader(authorization)
        with db().connect() as c:
            last = c.execute(select(func.max(events.c.received_at)).join(signals).where(signals.c.owner == owner)).scalar()
        return {"tradingview": {"configured": bool(os.environ.get("TRADINGVIEW_WEBHOOK_SECRET")),
                                "connected": last is not None, "last_received": last.isoformat() if last else None},
                "mt5": {"connected": False, "note": "Belum dibuat"}}

    return r
