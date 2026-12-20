"""
main.py — D Capital Traders FastAPI Backend & Realtime Database Gateway

Dependencies (install via pip):
    pip install fastapi uvicorn httpx pydantic

Optional for Admin SDK service-account authentication:
    pip install firebase-admin

Environment Variables (optional / recommended for production):
    GOOGLE_CLIENT_ID         Default: 1025371532226-oi71bguqi7atio3jrd7pshdudc1thldo.apps.googleusercontent.com
    RTDB_URL                 Default: https://dct-journal-vip3-default-rtdb.firebaseio.com
    FIREBASE_DATABASE_SECRET Optional legacy DB secret for RTDB REST auth
    GOOGLE_APPLICATION_CREDENTIALS Optional path to service account JSON
    ALLOWED_ORIGINS          Comma-separated CORS origins (default: "*")

Run locally:
    uvicorn main:app --host 0.0.0.0 --port 8000 --reload
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

import quant


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
GOOGLE_CLIENT_ID = os.getenv(
    "GOOGLE_CLIENT_ID",
    "1025371532226-oi71bguqi7atio3jrd7pshdudc1thldo.apps.googleusercontent.com",
).strip()

RTDB_URL = os.getenv(
    "RTDB_URL",
    "https://dct-journal-vip3-default-rtdb.firebaseio.com",
).rstrip("/")

DATABASE_SECRET = os.getenv("FIREBASE_DATABASE_SECRET", "").strip()
CREDENTIALS_PATH = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
BASE_DIR = Path(__file__).resolve().parent

_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", "*").split(",")
    if origin.strip()
]

# Optional Firebase Admin initialization (used automatically if credentials exist)
_admin_db = None
if CREDENTIALS_PATH and Path(CREDENTIALS_PATH).exists():
    try:
        import firebase_admin
        from firebase_admin import credentials, db as fb_db

        if not firebase_admin._apps:
            firebase_admin.initialize_app(
                credentials.Certificate(CREDENTIALS_PATH),
                {"databaseURL": RTDB_URL},
            )
        _admin_db = fb_db
    except Exception:
        _admin_db = None


# ---------------------------------------------------------------------------
# FastAPI App
# ---------------------------------------------------------------------------
app = FastAPI(
    title="D Capital Traders API",
    version="1.0.0",
    docs_url="/api/docs",
    redoc_url=None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS if _ALLOWED_ORIGINS != ["*"] else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Pydantic Schemas
# ---------------------------------------------------------------------------
class GoogleAuthPayload(BaseModel):
    id_token: Optional[str] = None
    access_token: Optional[str] = None


class JournalPayload(BaseModel):
    customTraderName: str = "DCT"
    accounts: List[Dict[str, Any]] = Field(default_factory=list)
    trades: List[Dict[str, Any]] = Field(default_factory=list)
    dayReviews: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    customSymbols: Dict[str, List[str]] = Field(default_factory=dict)
    customRegions: Dict[str, List[str]] = Field(default_factory=dict)
    updatedAt: Optional[int] = None


class TradeItem(BaseModel):
    id: str
    accountId: str
    pair: str
    date: str
    outcome: str = "WIN"
    direction: str = "BUY"
    session: str = "NY AM"
    marketClass: str = "Forex / CFD / Futures"
    region: str = ""
    style: str = "Intraday"
    time: str = "20:30"
    rr: float = 0.0
    pnl: float = 0.0
    fee: float = 0.0
    grade: str = "A"
    emotions: List[str] = Field(default_factory=list)
    psychNote: str = ""
    setups: List[str] = Field(default_factory=list)
    beforeUrl: str = ""
    afterUrl: str = ""
    notes: str = ""
    updatedAt: Optional[int] = None


class PositionSizeRequest(BaseModel):
    account_balance: float = Field(..., ge=0)
    risk_pct: float = Field(..., gt=0, le=100)
    stop_distance: float = Field(..., gt=0)
    value_per_unit: float = Field(1.0, gt=0)


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------
def _safe_rtdb_key(identifier: str) -> str:
    """Convert Google sub/email into a safe Realtime Database key."""
    return re.sub(r"[.#$\[\]/]", "_", str(identifier or "default").strip().lower())


async def verify_google_token(bearer_token: str) -> Dict[str, Any]:
    """
    Validate either a Google ID token (JWT) or OAuth2 access token against
    Google's official verification endpoints and confirm audience/client ID.
    """
    token = bearer_token.strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing authentication token")

    async with httpx.AsyncClient(timeout=10.0) as client:
        # JWT ID Token has 3 dot-separated segments
        if token.count(".") == 2:
            resp = await client.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"id_token": token},
            )
            if resp.status_code != 200:
                raise HTTPException(status_code=401, detail="Invalid Google ID token")
            info = resp.json()
            aud = info.get("aud", "")
            if aud != GOOGLE_CLIENT_ID:
                raise HTTPException(status_code=401, detail="Google Client ID mismatch")
            email = str(info.get("email") or "").lower()
            if not email:
                raise HTTPException(status_code=401, detail="Email missing in Google token")
            return {
                "uid": info.get("sub") or _safe_rtdb_key(email),
                "email": email,
                "name": info.get("name") or email.split("@")[0],
                "picture": info.get("picture") or "",
            }

        # OAuth2 Access Token path
        token_resp = await client.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"access_token": token},
        )
        if token_resp.status_code != 200:
            raise HTTPException(status_code=401, detail="Invalid Google access token")
        tinfo = token_resp.json()
        if tinfo.get("aud") and tinfo.get("aud") != GOOGLE_CLIENT_ID:
            raise HTTPException(status_code=401, detail="Google Client ID mismatch")

        user_resp = await client.get(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            headers={"Authorization": f"Bearer {token}"},
        )
        if user_resp.status_code != 200:
            raise HTTPException(status_code=401, detail="Failed to fetch Google profile")
        uinfo = user_resp.json()
        email = str(uinfo.get("email") or "").lower()
        if not email:
            raise HTTPException(status_code=401, detail="Email missing in Google profile")
        return {
            "uid": uinfo.get("sub") or _safe_rtdb_key(email),
            "email": email,
            "name": uinfo.get("name") or email.split("@")[0],
            "picture": uinfo.get("picture") or "",
        }


async def get_current_user(
    authorization: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    """FastAPI dependency extracting and verifying Bearer token."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authorization Bearer header required")
    token = authorization.split(" ", 1)[1].strip()
    return await verify_google_token(token)


async def rtdb_get_user(uid: str) -> Optional[Dict[str, Any]]:
    """Read user's journal node from Realtime Database."""
    safe_key = _safe_rtdb_key(uid)
    if _admin_db is not None:
        return _admin_db.reference(f"users/{safe_key}").get()

    url = f"{RTDB_URL}/users/{safe_key}.json"
    params = {"auth": DATABASE_SECRET} if DATABASE_SECRET else {}
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.get(url, params=params)
        if resp.status_code == 200:
            data = resp.json()
            return data if isinstance(data, dict) else None
        if resp.status_code in (401, 403):
            raise HTTPException(
                status_code=502,
                detail="Database permission denied. Configure FIREBASE_DATABASE_SECRET or service account.",
            )
        return None


async def rtdb_put_user(uid: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Write user's journal node to Realtime Database."""
    safe_key = _safe_rtdb_key(uid)
    if _admin_db is not None:
        _admin_db.reference(f"users/{safe_key}").set(payload)
        return payload

    url = f"{RTDB_URL}/users/{safe_key}.json"
    params = {"auth": DATABASE_SECRET} if DATABASE_SECRET else {}
    async with httpx.AsyncClient(timeout=12.0) as client:
        resp = await client.put(url, params=params, json=payload)
        if resp.status_code not in (200, 204):
            raise HTTPException(
                status_code=502,
                detail=f"Database write failed (HTTP {resp.status_code})",
            )
        return resp.json() if resp.content else payload


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/health")
async def health_check() -> Dict[str, Any]:
    """Service liveness endpoint."""
    return {
        "status": "ok",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "database_mode": "admin_sdk" if _admin_db is not None else "rest",
    }


@app.post("/api/auth/google")
async def auth_google(body: GoogleAuthPayload) -> Dict[str, Any]:
    """Verify Google credential and return user profile + stored journal."""
    token = body.id_token or body.access_token or ""
    user = await verify_google_token(token)
    data = await rtdb_get_user(user["uid"])
    return {"user": user, "data": data}


@app.get("/api/journal")
async def get_journal(user: Dict[str, Any] = Depends(get_current_user)) -> Dict[str, Any]:
    """Fetch complete journal data for the authenticated Google account."""
    data = await rtdb_get_user(user["uid"])
    return {"user": user, "data": data or {}}


@app.put("/api/journal")
async def save_journal(
    payload: JournalPayload,
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Persist complete journal snapshot for the authenticated Google account."""
    record = payload.model_dump()
    record["updatedAt"] = int(time.time() * 1000)
    record["profile"] = {
        "email": user["email"],
        "name": user["name"],
        "picture": user.get("picture", ""),
    }
    saved = await rtdb_put_user(user["uid"], record)
    return {"status": "saved", "updatedAt": saved.get("updatedAt", record["updatedAt"])}


@app.post("/api/trades")
async def upsert_trade(
    trade: TradeItem,
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Insert or update a single trade inside the authenticated user's journal."""
    current = (await rtdb_get_user(user["uid"])) or {}
    trades: List[Dict[str, Any]] = list(current.get("trades") or [])
    trade_dict = trade.model_dump()
    trade_dict["updatedAt"] = int(time.time() * 1000)

    replaced = False
    for idx, existing in enumerate(trades):
        if existing.get("id") == trade.id:
            trades[idx] = trade_dict
            replaced = True
            break
    if not replaced:
        trades.append(trade_dict)

    current["trades"] = trades
    current["updatedAt"] = trade_dict["updatedAt"]
    await rtdb_put_user(user["uid"], current)
    return {"status": "ok", "trade": trade_dict}


@app.delete("/api/trades/{trade_id}")
async def delete_trade(
    trade_id: str,
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Delete a single trade by ID."""
    current = (await rtdb_get_user(user["uid"])) or {}
    before = list(current.get("trades") or [])
    after = [t for t in before if t.get("id") != trade_id]
    current["trades"] = after
    current["updatedAt"] = int(time.time() * 1000)
    await rtdb_put_user(user["uid"], current)
    return {"status": "deleted", "removed": len(before) - len(after)}


@app.get("/api/analytics")
async def get_analytics(
    account_id: str = Query("ALL"),
    market_class: str = Query("ALL"),
    user: Dict[str, Any] = Depends(get_current_user),
) -> Dict[str, Any]:
    """Compute server-side quantitative analytics using quant.py."""
    data = (await rtdb_get_user(user["uid"])) or {}
    return quant.build_full_analytics_report(
        trades=list(data.get("trades") or []),
        accounts=list(data.get("accounts") or []),
        day_reviews=dict(data.get("dayReviews") or {}),
        account_id=account_id,
        market_class=market_class,
    )


@app.post("/api/position-size")
async def calculate_position_size(body: PositionSizeRequest) -> Dict[str, float]:
    """Stateless institutional risk sizing calculator."""
    return quant.compute_position_size(
        account_balance=body.account_balance,
        risk_pct=body.risk_pct,
        stop_distance=body.stop_distance,
        value_per_unit=body.value_per_unit,
    )


@app.get("/api/session-schedule")
async def get_session_schedule() -> Dict[str, Any]:
    """Return active global market sessions based on WIB (UTC+7)."""
    wib_now = datetime.now(timezone.utc) + timedelta(hours=7)
    hour = wib_now.hour + wib_now.minute / 60.0
    weekday = wib_now.weekday()  # 0=Mon .. 6=Sun

    if 6 <= hour < 14:
        forex_session = "Asia"
    elif 14 <= hour < 20:
        forex_session = "London"
    elif 20 <= hour < 24:
        forex_session = "NY AM"
    elif 0 <= hour < 4:
        forex_session = "NY PM"
    else:
        forex_session = "Rollover / Quiet"

    return {
        "wib_time": wib_now.strftime("%Y-%m-%d %H:%M"),
        "forex_active_session": forex_session,
        "crypto_open": True,
        "idx_open": weekday < 5 and 9.0 <= hour <= 16.0,
        "us_equity_open": weekday < 5 and (hour >= 21.5 or hour <= 4.0),
    }


@app.get("/")
async def serve_index():
    """Serve the single-file frontend index.html when running via uvicorn."""
    index_path = BASE_DIR / "index.html"
    if index_path.exists():
        return FileResponse(index_path, media_type="text/html")
    return JSONResponse({"status": "ok", "message": "DCT API running"})
