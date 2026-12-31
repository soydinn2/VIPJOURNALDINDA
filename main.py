"""
DCT Performance Summary & Trading Journal — Connected Backend Server
Serves index.html + PWA files and exposes live API endpoints for:
- Global TradingView Symbol Logo Search (Forex, Futures, Crypto, Bonds, Global & IDX Stocks)
- TradingView Chart Snapshot Resolver & Image Proxy
- Universal File Import Parser (DOCX, DOC, PDF, XLSX, XLS, CSV, TXT, JSON) with zero truncation
- Institutional Quantitative Analytics (quant.py)
- Remote Realtime Database Account Persistence Bridge
"""

import asyncio
import csv
import hashlib
import hmac
import time
import io
import os
import re
import json
import zipfile
import urllib.parse
from datetime import date, datetime
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

try:
    import quant
except ImportError:
    import adiquant as quant

BASE_DIR = Path(__file__).resolve().parent
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
DATA_ENDPOINT_BASE = os.environ.get(
    "DCT_RTDB_URL",
    "https://dct-journal-vip3-default-rtdb.firebaseio.com",
).rstrip("/")

app = FastAPI(
    title="DCT Trading Journal Backend",
    version="4.0.0",
    docs_url="/api/docs",
    redoc_url=None,
)
app.add_middleware(GZipMiddleware, minimum_size=1000)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}


# ---------------------------------------------------------------------------
# Health & Static Multi-Device Frontend Routes
# ---------------------------------------------------------------------------
@app.get("/{name}.png")
async def app_icon(name: str):
    path = BASE_DIR / f"{name}.png"
    if name not in ("icon-192", "icon-512", "apple-touch-icon") or not path.exists():
        raise HTTPException(status_code=404)
    return Response(content=path.read_bytes(), media_type="image/png")


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    return {"status": "ok", "service": "dct-journal-server", "version": "4.0.0"}


@app.get("/")
async def serve_index():
    idx = BASE_DIR / "index.html"
    if not idx.exists():
        raise HTTPException(status_code=404, detail="index.html not found")
    return FileResponse(idx, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
async def serve_manifest():
    f = BASE_DIR / "manifest.json"
    if not f.exists():
        raise HTTPException(status_code=404, detail="manifest.json not found")
    return FileResponse(f, media_type="application/manifest+json")


@app.get("/sw.js")
async def serve_sw():
    f = BASE_DIR / "sw.js"
    if not f.exists():
        raise HTTPException(status_code=404, detail="sw.js not found")
    return FileResponse(f, media_type="application/javascript", headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------------------
# 1. Global TradingView Symbol Search & Logo Resolver
# ---------------------------------------------------------------------------
_SYMBOL_CACHE: Dict[str, List[Dict[str, Any]]] = {}


@app.get("/api/symbol-search")
async def symbol_search(q: str = Query(..., min_length=1, max_length=40), start: int = Query(0, ge=0, le=1000)):
    key = re.sub(r"[^A-Z0-9]", "", q.upper())
    if not key:
        return {"symbols": []}
    cache_key = f"{q.upper()}|{start}"
    if cache_key in _SYMBOL_CACHE:
        return {**_SYMBOL_CACHE[cache_key], "cached": True}

    tv_url = (
        "https://symbol-search.tradingview.com/symbol_search/v3/"
        f"?text={urllib.parse.quote(q)}&hl=0&exchange=&lang=en&domain=production&start={start}"
    )
    try:
        async with httpx.AsyncClient(timeout=8.0, headers=DEFAULT_HEADERS) as client:
            resp = await client.get(
                tv_url,
                headers={"Origin": "https://www.tradingview.com", "Referer": "https://www.tradingview.com/"},
            )
            if resp.status_code != 200:
                return {"symbols": []}
            raw = resp.json()
            items = raw if isinstance(raw, list) else raw.get("symbols", [])
            parsed = []
            for item in items[:50]:
                logoid = item.get("logoid") or ""
                base_currency_logoid = item.get("base-currency-logoid") or ""
                currency_logoid = item.get("currency-logoid") or ""
                chosen = logoid or base_currency_logoid or currency_logoid
                parsed.append(
                    {
                        "symbol": re.sub(r"<[^>]*>", "", item.get("symbol", "")),
                        "description": item.get("description", ""),
                        "exchange": item.get("exchange", ""),
                        "type": item.get("type", ""),
                        "country": item.get("country", ""),
                        "logoid": chosen,
                        "base-currency-logoid": base_currency_logoid,
                        "currency-logoid": currency_logoid,
                        "logo_url": (
                            f"https://s3-symbol-logo.tradingview.com/{chosen}--big.svg"
                            if chosen
                            else ""
                        ),
                    }
                )
            result = {"symbols": parsed, "remaining": 0 if isinstance(raw, list) else raw.get("symbols_remaining", 0)}
            _SYMBOL_CACHE[cache_key] = result
            return {**result, "cached": False}
    except Exception:
        return {"symbols": []}


# Logo per simbol: mendukung EXCHANGE:SYMBOL, akhiran broker, saham .JK dll, dan ikon ganda
LOGO_CACHE_FILE = BASE_DIR / "logo_cache.json"
try:
    _LOGO_CACHE: Dict[str, List[str]] = json.loads(LOGO_CACHE_FILE.read_text("utf-8"))
except (OSError, ValueError):
    _LOGO_CACHE = {}

_SUFFIX_EXCHANGE = {"JK": "IDX", "HK": "HKEX", "T": "TSE", "SI": "SGX", "L": "LSE", "DE": "XETR", "AX": "ASX", "PA": "EURONEXT", "AS": "EURONEXT", "SW": "SIX"}
_ALIAS = {"GOLD": "XAUUSD", "SILVER": "XAGUSD", "NAS100": "NDX", "US100": "NDX", "USTEC": "NDX", "US500": "SPX", "SPX500": "SPX", "US30": "DJI", "DJ30": "DJI", "GER40": "DAX", "DE40": "DAX"}


_FUTURES = set("ES NQ YM RTY MES MNQ MYM M2K CL MCL BZ NG RB HO GC MGC SI SIL HG PL PA ZB ZN ZF ZT UB ZC ZS ZW ZL ZM KC SB CC CT LE HE 6E 6B 6J 6A 6C 6S 6N BTC MBT ETH MET DX VX FDAX FESX NK".split())


def _symbol_queries(symbol: str) -> List[tuple]:
    """Daftar (teks, exchange) yang dicoba, dari yang paling persis."""
    s = symbol.upper().strip()
    exchange, _, s = s.rpartition(":")
    m = re.fullmatch(r"(.+)\.([A-Z]{1,2})", s)
    if m and m.group(2) in _SUFFIX_EXCHANGE:
        s, exchange = m.group(1), exchange or _SUFFIX_EXCHANGE[m.group(2)]
    s = re.sub(r"(\.(CASH|PRO|RAW|ECN|M|C|P)|\d?!)$", "", s)
    s = re.sub(r"[^A-Z0-9.]", "", s)
    s = re.sub(r"^([A-Z]{6})[MC]$", r"\1", s)
    out = [(s, exchange)]
    # futures: NQ1, CL2, NQZ2026, GCG7 -> cari juga kode dasarnya
    for tail in (r"[12]", r"[FGHJKMNQUVXZ](?:20)?\d{1,2}"):
        f = re.fullmatch(rf"([A-Z0-9]{{1,4}}?){tail}", s)
        if f and f.group(1) in _FUTURES:
            out.append((f.group(1), exchange))
    if exchange:
        out.append((s, ""))
    if s in _ALIAS:
        out.append((_ALIAS[s], ""))
    return [q for q in out if q[0]]


def _logo_urls(item: Dict[str, Any]) -> List[str]:
    logo = item.get("logo") or {}
    pair = [item.get("base-currency-logoid"), item.get("currency-logoid")]
    if all(pair):
        ids = pair
    elif logo.get("logoid2"):
        ids = [logo.get("logoid"), logo.get("logoid2")]
    else:
        ids = [item.get("logoid") or logo.get("logoid") or pair[0] or pair[1]]
        if not ids[0]:
            # tanpa logo aset: pakai bendera negara, lalu logo bursa/sumber data
            country = item.get("country")
            source = item.get("source-logoid") or (item.get("source2") or {}).get("logoid")
            ids = [f"country/{country}" if country else source]
    return [f"https://s3-symbol-logo.tradingview.com/{i}--big.svg" for i in ids if i]


async def _scanner_logos(client: httpx.AsyncClient, text: str, exchange: str, errors: List[str]) -> List[str]:
    """Sumber cadangan: screener TradingView, nama simbol harus sama persis."""
    filters = [{"left": "name", "operation": "equal", "right": text}]
    if exchange:
        filters.append({"left": "exchange", "operation": "equal", "right": exchange})
    try:
        r = await client.post(
            "https://scanner.tradingview.com/global/scan",
            json={"filter": filters, "columns": ["logoid", "base_currency_logoid", "currency_logoid"],
                  "sort": {"sortBy": "volume", "sortOrder": "desc"}, "range": [0, 10]},
        )
        r.raise_for_status()
        for row in r.json().get("data") or []:
            logoid, base, quote = (list(row.get("d") or []) + [None] * 3)[:3]
            logos = _logo_urls({"logoid": logoid, "base-currency-logoid": base, "currency-logoid": quote})
            if logos:
                return logos
    except (httpx.HTTPError, ValueError) as e:
        errors.append(f"scanner: {str(e)[:90]}")
    return []


def _save_logo(key: str, logos: List[str]) -> Dict[str, Any]:
    _LOGO_CACHE[key] = logos
    try:
        LOGO_CACHE_FILE.write_text(json.dumps(_LOGO_CACHE), "utf-8")
    except OSError:
        pass
    return {"logos": logos}


@app.get("/api/symbol-logo")
async def symbol_logo(symbol: str = Query(..., min_length=1, max_length=40)):
    key = symbol.upper().strip()
    if key in _LOGO_CACHE:
        return {"logos": _LOGO_CACHE[key]}
    headers = {**DEFAULT_HEADERS, "Origin": "https://www.tradingview.com", "Referer": "https://www.tradingview.com/"}
    errors: List[str] = []
    async with httpx.AsyncClient(timeout=8.0, headers=headers) as client:
        for text, exchange in _symbol_queries(symbol):
            try:
                r = await client.get(
                    "https://symbol-search.tradingview.com/symbol_search/v3/",
                    params={"text": text, "exchange": exchange, "hl": 0, "lang": "en", "domain": "production"},
                )
                r.raise_for_status()
                raw = r.json()
            except (httpx.HTTPError, ValueError) as e:
                errors.append(f"search: {str(e)[:90]}")
                continue
            items = raw if isinstance(raw, list) else raw.get("symbols", [])
            for item in items:
                # hanya simbol yang sama persis, supaya ikon tidak tertukar
                if re.sub(r"<[^>]*>", "", item.get("symbol", "")).upper().rstrip("!") != text:
                    continue
                logos = _logo_urls(item)
                if not logos:  # futures kontinu: logo bisa ada di daftar kontraknya
                    logos = next(filter(None, (_logo_urls(c) for c in item.get("contracts") or [])), [])
                if logos:
                    return _save_logo(key, logos)
        for text, exchange in _symbol_queries(symbol):
            logos = await _scanner_logos(client, text, exchange, errors)
            if logos:
                return _save_logo(key, logos)
    return {"logos": [], "errors": errors[:2]}


@app.get("/api/symbol-logo-check")
async def symbol_logo_check(symbols: str = Query(..., max_length=1000)):
    """Cek banyak simbol sekaligus: ?symbols=AAPL,NQ1!,US10Y"""
    found, missing = {}, {}
    for sym in [x.strip() for x in symbols.split(",") if x.strip()][:50]:
        result = await symbol_logo(sym)
        logos = result["logos"]
        if logos:
            found[sym] = logos
        else:
            missing[sym] = result.get("errors") or "tidak ditemukan"
    return {"found": found, "missing": missing}


# ---------------------------------------------------------------------------
# 2. TradingView Snapshot Direct Image Proxy (Handles lower/upper bucket & og:image)
# ---------------------------------------------------------------------------
def _extract_tv_id(url: str) -> str:
    m = re.search(r"tradingview\.com/x/([A-Za-z0-9]{6,10})", url or "", re.IGNORECASE)
    return m.group(1)[:8] if m else ""


@app.get("/api/snapshot")
async def resolve_snapshot(url: str = Query(..., min_length=6)):
    snap_id = _extract_tv_id(url)
    if not snap_id:
        raise HTTPException(status_code=400, detail="Invalid TradingView snapshot URL")

    first = snap_id[0]
    candidates = [
        f"https://s3.tradingview.com/snapshots/{first.lower()}/{snap_id}.png",
        f"https://s3.tradingview.com/snapshots/{first.upper()}/{snap_id}.png",
    ]
    async with httpx.AsyncClient(
        timeout=10.0, follow_redirects=True, headers=DEFAULT_HEADERS
    ) as client:
        for img_url in candidates:
            try:
                r = await client.get(img_url)
                ct = r.headers.get("content-type", "")
                if r.status_code == 200 and ct.startswith("image/"):
                    return Response(
                        content=r.content,
                        media_type=ct,
                        headers={"Cache-Control": "public, max-age=86400"},
                    )
            except Exception:
                continue

        # Fallback: scrape og:image from TradingView snapshot page
        try:
            page = await client.get(f"https://www.tradingview.com/x/{snap_id}/")
            if page.status_code == 200:
                m_og = re.search(
                    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
                    page.text,
                    re.IGNORECASE,
                )
                if m_og:
                    og_url = m_og.group(1)
                    ir = await client.get(og_url)
                    ct = ir.headers.get("content-type", "")
                    if ir.status_code == 200 and ct.startswith("image/"):
                        return Response(
                            content=ir.content,
                            media_type=ct,
                            headers={"Cache-Control": "public, max-age=86400"},
                        )
        except Exception:
            pass

    raise HTTPException(status_code=404, detail="Snapshot image unavailable")


# ---------------------------------------------------------------------------
# 3. Universal File Import Engine (DOCX, DOC, PDF, XLSX, CSV, TXT, JSON)
# ---------------------------------------------------------------------------
def _sanitize_text(raw: str) -> str:
    s = (raw or "").replace("\ufeff", "\n").replace("\u200b", "\n").replace("\xa0", " ")
    # Repair pasted text breaking inside an 8-char TradingView ID (e.g. K41...OTnYU)
    def _repair_split(m: re.Match) -> str:
        p1, mid, p2 = m.group(1), m.group(2), m.group(3)
        if len(p1) + len(p2) == 8 and " " in mid and "http" not in mid.lower():
            return f"{mid} https://www.tradingview.com/x/{p1}{p2} "
        return m.group(0)

    s = re.sub(
        r"https?://(?:www\.)?tradingview\.com/x/([A-Za-z0-9]{2,6})([^\n]{5,90}?)([A-Za-z0-9]{3,6})(?=(?:reversal|continue|before|after|tgl|https?:|\s|$))",
        _repair_split,
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"(https?://(?:www\.)?tradingview\.com/x/[A-Za-z0-9]{6,10})(https?://)", r"\1 \2", s, flags=re.IGNORECASE)
    s = re.sub(r"([^\s])(https?://(?:www\.)?tradingview\.com/x/)", r"\1 \2", s, flags=re.IGNORECASE)
    s = re.sub(r"(before|after)(https?://)", r"\1 \2", s, flags=re.IGNORECASE)
    return s


def _extract_urls(text: str) -> List[str]:
    found = re.findall(r"https?://(?:www\.)?tradingview\.com/x/([A-Za-z0-9]{6,10})", text, flags=re.IGNORECASE)
    seen, out = set(), []
    for raw_id in found:
        tid = raw_id[:8]
        if tid not in seen:
            seen.add(tid)
            out.append(f"https://www.tradingview.com/x/{tid}/")
    return out


def _extract_date(text: str) -> str:
    m_iso = re.search(r"\b(20\d{2}|19\d{2})-(\d{1,2})-(\d{1,2})\b", text)
    if m_iso:
        return f"{m_iso.group(1)}-{int(m_iso.group(2)):02d}-{int(m_iso.group(3)):02d}"
    m_dmy = re.search(r"\b(\d{1,2})[\/\-](\d{1,2})[\/\-](\d{2,4})\b", text)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if y < 100:
            y = 2000 + y if y <= 50 else 1900 + y
        if mo > 12 and d <= 12:
            d, mo = mo, d
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return ""


def _extract_time(text: str) -> str:
    m12 = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text, flags=re.IGNORECASE)
    if m12:
        h, mi, mer = int(m12.group(1)), int(m12.group(2) or 0), m12.group(3).lower()
        if mer == "pm" and h < 12:
            h += 12
        if mer == "am" and h == 12:
            h = 0
        return f"{h:02d}:{mi:02d}"
    m24 = re.search(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?!\d)", text)
    if m24:
        return f"{int(m24.group(1)):02d}:{m24.group(2)}"
    return ""


def _detect_session(t: str) -> str:
    if not t:
        return "NY AM"
    h, m = [int(x) for x in t.split(":")]
    mins = h * 60 + m
    if 120 <= mins < 420:
        return "London"
    if 420 <= mins < 720:
        return "NY AM"
    if 720 <= mins < 1020:
        return "NY PM"
    return "Asia"


def _parse_text_to_trades(raw_text: str, default_pair: str, market_class: str) -> List[Dict[str, Any]]:
    cleaned = _sanitize_text(raw_text)
    raw_lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    chunks: List[Dict[str, str]] = []
    cur = ""
    active_date = ""
    pair = re.sub(r"[^A-Z0-9]", "", default_pair.upper()) or "NAS100"

    for line in raw_lines:
        if re.fullmatch(r"(nas100|xauusd|eurusd|gbpusd|us30|spx500|btcusd|ethusd)", line, re.IGNORECASE):
            pair = re.sub(r"[^A-Z0-9]", "", line.upper())
            continue
        expanded = re.sub(
            r"(after\s+https?://(?:www\.)?tradingview\.com/x/[A-Za-z0-9]{6,10}/?)\s+(?=(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|reversal|continue|tgl\b|\d{1,2}[\/\-]\d{1,2}[\/\-]\d{2,4}))",
            r"\1\n",
            line,
            flags=re.IGNORECASE,
        ).splitlines()
        for sub in [x.strip() for x in expanded if x.strip()]:
            is_url_only = bool(re.match(r"^(?:before|after)?\s*https?://", sub, re.IGNORECASE))
            has_date = bool(_extract_date(sub))
            has_setup = bool(re.match(r"^(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|reversal|continue|manipulation|like\s+this|pda|fvg|ob\b|breaker|irl\b)", sub, re.IGNORECASE))
            cur_urls = _extract_urls(cur)
            if cur and not is_url_only and (
                (has_date and (cur_urls or len(cur) > 20))
                or (len(cur_urls) >= 2 and has_setup)
                or (re.search(r"after\s+https?://", cur, re.IGNORECASE) and has_setup)
            ):
                chunks.append({"text": cur, "date": active_date, "pair": pair})
                d = _extract_date(sub)
                if d:
                    active_date = d
                cur = sub
            else:
                d = _extract_date(sub)
                if d and not cur:
                    active_date = d
                cur = f"{cur}\n{sub}" if cur else sub
    if cur:
        chunks.append({"text": cur, "date": active_date, "pair": pair})

    trades: List[Dict[str, Any]] = []
    run_date = date.today().isoformat()
    carry = ""
    for ch in chunks:
        txt = ch["text"]
        d = _extract_date(txt)
        if d:
            run_date = d
        final_date = d or ch["date"] or run_date
        urls = _extract_urls(txt)
        bm = re.search(r"before\s*[:\-]?\s*(https?://(?:www\.)?tradingview\.com/x/[A-Za-z0-9]{6,10})", txt, re.IGNORECASE)
        am = re.search(r"after\s*[:\-]?\s*(https?://(?:www\.)?tradingview\.com/x/[A-Za-z0-9]{6,10})", txt, re.IGNORECASE)
        before_url = f"https://www.tradingview.com/x/{bm.group(1).split('/x/')[-1][:8]}/" if bm else ""
        after_url = f"https://www.tradingview.com/x/{am.group(1).split('/x/')[-1][:8]}/" if am else ""
        if not before_url and not after_url and len(urls) >= 2:
            before_url, after_url = urls[0], urls[1]
        elif not before_url and urls:
            before_url = urls[0]
        elif not after_url and len(urls) >= 2:
            after_url = urls[-1]

        is_loss = bool(re.search(r"(?:(?<![\d\-/])-\s*1(?![\d\-/.:])|\bloss\b|\bsl\b)", txt, re.IGNORECASE))
        rm = re.search(r"\brr\s*1\s*[:/]\s*(\d+(?:\.\d+)?)|\b1\s*[:/]\s*(\d+(?:\.\d+)?)", txt, re.IGNORECASE)
        if not urls and not rm and not is_loss and not re.search(r"\b(cisd|fvg|ifvg|ob|breaker|reversal|continue|mss|bos)\b", txt, re.IGNORECASE):
            extra = re.sub(r"\n+", " ", txt).strip()
            if trades:
                trades[-1]["notes"] += " " + extra
            else:
                carry += extra + " "
            continue
        rew = float(rm.group(1) or rm.group(2)) if rm else (1.0 if is_loss else 3.0)
        tm = _extract_time(txt) or "09:00"
        trades.append(
            {
                "pair": ch["pair"],
                "marketClass": market_class,
                "date": final_date,
                "time": tm,
                "session": _detect_session(tm),
                "side": "SHORT" if re.search(r"\b(sell|short|bearish)\b", txt, re.IGNORECASE) else "LONG",
                "outcome": "LOSS" if is_loss else "WIN",
                "rrText": "-1R" if is_loss else f"1:{rew:g}",
                "rrVal": -1.0 if is_loss else rew,
                "pnl": 0.0,
                "fee": 0.0,
                "style": "Day Trade",
                "news": ["No News"],
                "psych": [],
                "beforeUrl": before_url,
                "afterUrl": after_url,
                "notes": (carry + re.sub(r"\n+", " ", txt)).strip(),
            }
        )
        carry = ""
    return trades


def _extract_docx_text(raw_bytes: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        rels: Dict[str, str] = {}
        if "word/_rels/document.xml.rels" in zf.namelist():
            rel_root = ET.fromstring(zf.read("word/_rels/document.xml.rels"))
            for elem in rel_root:
                tgt = elem.attrib.get("Target", "")
                if tgt.startswith("http"):
                    rels[elem.attrib.get("Id", "")] = tgt

        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))
        ns_r = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        lines: List[str] = []
        for p in root.iter():
            if not p.tag.endswith("}p"):
                continue
            buf: List[str] = []
            for elem in p.iter():
                if elem.tag.endswith("}t") and elem.text:
                    buf.append(elem.text)
                elif elem.tag.endswith("}br"):
                    buf.append("\n")
                elif elem.tag.endswith("}tab"):
                    buf.append(" ")
                elif elem.tag.endswith("}hyperlink"):
                    rid = elem.attrib.get(ns_r, "")
                    if rid and rid in rels:
                        buf.append(f" {rels[rid]} ")
            line = "".join(buf).strip()
            if line:
                lines.append(line)

        for name in zf.namelist():
            if re.fullmatch(r"word/(header\d*|footer\d*|footnotes|endnotes)\.xml", name):
                for p in ET.fromstring(zf.read(name)).iter():
                    if p.tag.endswith("}p"):
                        line = "".join(e.text or "" for e in p.iter() if e.tag.endswith("}t")).strip()
                        if line:
                            lines.append(line)
        return "\n".join(lines)


def _decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _num(v: Any) -> float:
    """Baca 1,234.56 / 1.234,56 / Rp 1.500.000 / (50) / -$50."""
    raw = str(v).strip()
    s = re.sub(r"[^0-9.,]", "", raw).strip(".,")
    if not s:
        return 0.0
    if "." in s and "," in s:
        dec = "." if s.rfind(".") > s.rfind(",") else ","
        s = s.replace("," if dec == "." else ".", "").replace(dec, ".")
    elif re.fullmatch(r"[1-9]\d{0,2}([.,]\d{3}){2,}", s) or re.fullmatch(r"[1-9]\d{0,2},\d{3}", s) or (
        "rp" in raw.lower() and re.fullmatch(r"\d{1,3}\.\d{3}", s)
    ):
        s = s.replace(".", "").replace(",", "")
    else:
        s = s.replace(",", ".")
    try:
        n = float(s)
    except ValueError:
        return 0.0
    negative = "-" in raw or (raw.startswith("(") and raw.endswith(")"))
    return -n if negative else n


def _cell(v: Any) -> str:
    if isinstance(v, datetime) and not (v.hour or v.minute):
        return v.date().isoformat()
    return "" if v is None else str(v).strip()


_HEADERS = {"pair", "symbol", "asset", "date", "tgl", "outcome", "result", "pnl", "profit", "notes"}


def _parse_rows(rows: List[List[str]], default_pair: str, market_class: str) -> List[Dict[str, Any]]:
    """Satu baris tabel = satu trade. Tanpa baris judul kolom, baca sebagai teks."""
    rows = [r for r in rows if any(r)]
    head = next((i for i, r in enumerate(rows[:10]) if len(_HEADERS & {c.lower() for c in r}) >= 2), None)
    if head is None:
        return _parse_text_to_trades("\n".join(" ".join(filter(None, r)) for r in rows), default_pair, market_class)

    keys = [c.lower() for c in rows[head]]
    trades: List[Dict[str, Any]] = []
    for r in rows[head + 1:]:
        col = {k: v for k, v in zip(keys, r) if v}
        get = lambda *names: next((col[n] for n in names if n in col), "")
        joined = " ".join(filter(None, r))
        res = (get("outcome", "result", "status") or ("LOSS" if _num(get("pnl", "profit")) < 0 else "") or get("rr", "r:r", "ratio") or get("notes", "note")).upper()
        outcome = "LOSS" if re.search(r"LOSS|(?<![\d-])-\s*1(?![\d-])|\bSL\b", res) else "BE" if re.search(r"\bBE\b", res) else "WIN"
        rr = get("rr", "r:r", "ratio") or ("-1R" if outcome == "LOSS" else "1:3")
        rm = re.search(r"1\s*[:/]\s*(\d+(?:\.\d+)?)", rr)
        tm = _extract_time(joined)
        tm = _extract_time(get("time")) or tm
        tm = tm or "09:00"
        urls = _extract_urls(_sanitize_text(joined))
        trades.append({
            "pair": re.sub(r"[^A-Z0-9]", "", (get("pair", "symbol", "asset") or default_pair).upper()),
            "marketClass": market_class,
            "date": _extract_date(get("date", "tgl") or joined) or date.today().isoformat(),
            "time": tm,
            "session": get("session") or _detect_session(tm),
            "side": "SHORT" if re.search(r"short|sell", get("side", "direction"), re.IGNORECASE) else "LONG",
            "outcome": outcome,
            "rrText": rr,
            "rrVal": -1.0 if outcome == "LOSS" else 0.0 if outcome == "BE" else float(rm.group(1)) if rm else 3.0,
            "pnl": _num(get("pnl", "profit")),
            "fee": _num(get("fee", "commission")),
            "style": get("style") or "Day Trade",
            "news": ["No News"],
            "psych": [],
            "beforeUrl": get("before", "beforeurl") or (urls[0] if urls else ""),
            "afterUrl": get("after", "afterurl") or (urls[1] if len(urls) > 1 else ""),
            "notes": get("notes", "note") or joined,
        })
    return trades


@app.post("/api/import")
async def universal_import(
    file: UploadFile = File(...),
    default_pair: str = Form("NAS100"),
    market_class: str = Form("Forex / CFD / Futures"),
):
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File terlalu besar (maks 15 MB)")
    ext = (file.filename or "").lower().split(".")[-1]
    trades: List[Dict[str, Any]] = []

    if ext in ("doc", "xls"):
        raise HTTPException(status_code=415, detail=f"Format .{ext} lama belum didukung, simpan ulang sebagai .{ext}x")
    if ext == "docx":
        try:
            text = _extract_docx_text(raw)
        except (zipfile.BadZipFile, ET.ParseError):
            raise HTTPException(status_code=400, detail="File .docx rusak atau tidak valid")
        trades = _parse_text_to_trades(text, default_pair, market_class)
    elif ext == "pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(raw))
            chunks = []
            for page in reader.pages:
                chunks.append(page.extract_text() or "")
                annots = page.get("/Annots") or []
                for annot in annots:
                    obj = annot.get_object()
                    a = obj.get("/A")
                    if a and a.get("/URI"):
                        chunks.append(str(a.get("/URI")))
            trades = _parse_text_to_trades("\n".join(chunks), default_pair, market_class)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Gagal membaca file .{ext}: {str(e)[:120]}")
    elif ext in ("xlsx", "xlsm"):
        try:
            import openpyxl

            wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
            for ws in wb.worksheets:
                rows = []
                for row in ws.iter_rows():
                    vals = []
                    for c in row:
                        v = _cell(c.value)
                        link = c.hyperlink.target if c.hyperlink else None
                        if link and link.startswith("http") and link not in v:
                            v = f"{v} {link}".strip()
                        vals.append(v)
                    rows.append(vals)
                trades += _parse_rows(rows, default_pair, market_class)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Gagal membaca file .{ext}: {str(e)[:120]}")
    elif ext == "json":
        try:
            obj = json.loads(_decode(raw))
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Invalid JSON file")
        trades = obj if isinstance(obj, list) else (obj.get("trades") or obj.get("backtestTrades") or [])
    elif ext in ("csv", "tsv"):
        txt = _decode(raw)
        delim = "\t" if ext == "tsv" else ";" if txt.split("\n", 1)[0].count(";") > txt.split("\n", 1)[0].count(",") else ","
        rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(txt, newline=""), delimiter=delim)]
        trades = _parse_rows(rows, default_pair, market_class)
    else:
        trades = _parse_text_to_trades(_decode(raw), default_pair, market_class)

    return {"filename": file.filename, "count": len(trades), "trades": trades}


# ---------------------------------------------------------------------------
# 4. Quantitative Risk & Analytics API (Powered by quant.py)
# ---------------------------------------------------------------------------
class QuantRequest(BaseModel):
    trades: List[Dict[str, Any]]
    start_capital: float = 0.0
    risk_pct: float = 1.0


@app.post("/api/quant/metrics")
async def compute_quant_metrics(payload: QuantRequest):
    return quant.analyze_portfolio(
        trades=payload.trades,
        start_capital=payload.start_capital,
        risk_pct=payload.risk_pct,
    )


# ---------------------------------------------------------------------------
# 5. Account Workspace Persistence Bridge
# ---------------------------------------------------------------------------
# Verifikasi login aktif hanya jika kedua env ini diisi
# >>> TEMPEL DATABASE SECRET DI ANTARA TANDA KUTIP (hanya jika repo GitHub PRIVATE) <<<
SECRET_MANUAL = ""
RTDB_SECRET = (os.environ.get("DCT_RTDB_SECRET") or SECRET_MANUAL).strip()
# Token tetap sama di semua instance server; turunan dari secret database bila SESSION_SECRET kosong
SESSION_SECRET = os.environ.get("SESSION_SECRET", "").strip() or (
    hashlib.sha256(f"dct-session:{RTDB_SECRET}".encode()).hexdigest() if RTDB_SECRET else ""
)
SESSION_DAYS = 36500  # seumur hidup (100 tahun); ganti SESSION_SECRET untuk mengeluarkan semua perangkat
AUTH_ON = bool(SESSION_SECRET and RTDB_SECRET)
GOOGLE_CLIENT_ID = "1025371532226-oi71bguqi7atio3jrd7pshdudc1thldo.apps.googleusercontent.com"
RTDB_PARAMS = {"auth": RTDB_SECRET} if RTDB_SECRET else {}


def _sign(data: str) -> str:
    return hmac.new(SESSION_SECRET.encode(), data.encode(), hashlib.sha256).hexdigest()


def _check_owner(user_key: str, authorization: str) -> None:
    if not AUTH_ON:
        return
    key, _, rest = authorization.removeprefix("Bearer ").partition(".")
    exp, _, sig = rest.partition(".")
    valid = hmac.compare_digest(sig.encode(), _sign(f"{key}.{exp}").encode())
    if not valid or not exp.isdigit() or int(exp) < time.time():
        raise HTTPException(status_code=401, detail="Silakan login ulang")
    if key != user_key:
        raise HTTPException(status_code=403, detail="Bukan akun Anda")


# Signal Recap (webhook TradingView)
from signals import build_router
app.include_router(build_router(_check_owner, AUTH_ON))


class GoogleToken(BaseModel):
    id_token: str = ""
    access_token: str = ""


@app.post("/api/session")
async def create_session(body: GoogleToken):
    if not AUTH_ON:
        return {"token": ""}
    params = {"id_token": body.id_token} if body.id_token else {"access_token": body.access_token}
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.get("https://oauth2.googleapis.com/tokeninfo", params=params)
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Google tidak bisa dihubungi")
    info = r.json() if r.status_code == 200 else {}
    if info.get("aud") != GOOGLE_CLIENT_ID or str(info.get("email_verified")).lower() != "true":
        raise HTTPException(status_code=401, detail="Token Google tidak valid")
    key = re.sub(r"[^a-z0-9]", "_", info["email"].lower().strip())[:120]
    data = f"{key}.{int(time.time()) + SESSION_DAYS * 86400}"
    return {"token": f"{data}.{_sign(data)}"}


# Realtime Database menolak karakter . $ # [ ] / pada nama key, jadi disandikan saat disimpan
def _encode_keys(v: Any) -> Any:
    if isinstance(v, dict):
        return {
            re.sub(r"[%.$#\[\]/\x00-\x1f\x7f]", lambda m: f"%{ord(m.group()):02X}", k) or "%00": _encode_keys(x)
            for k, x in v.items()
        }
    if isinstance(v, list):
        return [_encode_keys(x) for x in v]
    return v


def _decode_keys(v: Any) -> Any:
    if isinstance(v, dict):
        return {("" if k == "%00" else urllib.parse.unquote(k)): _decode_keys(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_decode_keys(x) for x in v]
    return v


async def _rtdb(method: str, path: str, **kwargs: Any) -> Any:
    params = {**RTDB_PARAMS, **kwargs.pop("params", {})}
    r = None
    # ulangi sampai 3 kali bila jaringan atau database sedang gangguan
    async with httpx.AsyncClient(timeout=20.0) as client:
        for attempt in range(3):
            try:
                r = await client.request(method, f"{DATA_ENDPOINT_BASE}/{path}.json", params=params, **kwargs)
                if r.status_code < 500:
                    break
            except httpx.HTTPError:
                r = None
            if attempt < 2:
                await asyncio.sleep(0.5 * (attempt + 1))
    if r is None:
        raise HTTPException(status_code=502, detail="Database tidak bisa dihubungi")
    if r.status_code in (401, 403):
        # masalah konfigurasi server, bukan sesi pengguna
        raise HTTPException(status_code=503, detail="Database menolak server: cek DCT_RTDB_SECRET")
    if r.status_code >= 400:
        raise HTTPException(status_code=502, detail=f"Database error {r.status_code}: {r.text[:200]}")
    return r.json()


def _account_path(user_key: str, authorization: str) -> str:
    safe_key = re.sub(r"[^a-zA-Z0-9_]", "_", user_key)[:120]
    _check_owner(safe_key, authorization)
    return f"dct_accounts/{safe_key}/workspace"


@app.get("/api/sync-status")
async def sync_status() -> Dict[str, Any]:
    """Tes tulis dan baca sungguhan, beserta saran perbaikan."""
    try:
        stamp = int(time.time())
        await _rtdb("PUT", "dct_accounts/_health", json={"ping": stamp})
        saved = await _rtdb("GET", "dct_accounts/_health/ping")
        database = "ok" if saved == stamp else "data tes tidak terbaca kembali"
    except HTTPException as e:
        database = str(e.detail)
    if database != "ok":
        fix = ("DCT_RTDB_SECRET salah: salin ulang dari Firebase" if RTDB_SECRET
               else "Isi env DCT_RTDB_SECRET lalu deploy ulang")
    elif not AUTH_ON:
        fix = "Sinkron bisa, tetapi data belum terlindungi: isi DCT_RTDB_SECRET"
    else:
        fix = "Server siap. Keluar lalu login Google ulang di setiap perangkat"
    # hanya NAMA variabel yang ditampilkan, tidak pernah isinya
    names = sorted(k for k in os.environ if any(w in k.upper() for w in ("RTDB", "SECRET", "FIREBASE", "DCT_")) and not k.startswith(("AWS_", "VERCEL_")))
    return {"login_protection": AUTH_ON, "secret_terisi": bool(RTDB_SECRET), "database": database, "solusi": fix,
            "lingkungan": os.environ.get("VERCEL_ENV", "bukan vercel"), "nama_variabel_terbaca": names}


@app.get("/api/account/{user_key}")
async def get_account_workspace(user_key: str, authorization: str = Header("")):
    data = await _rtdb("GET", _account_path(user_key, authorization))
    return JSONResponse(content=_decode_keys(data or {}), headers={"Cache-Control": "no-store"})


@app.get("/api/account/{user_key}/version")
async def get_account_version(user_key: str, authorization: str = Header("")):
    # hanya waktu perubahan, supaya cek berkala tidak mengunduh seluruh data
    updated = await _rtdb("GET", f"{_account_path(user_key, authorization)}/updatedAt")
    return JSONResponse(content={"updatedAt": updated or 0}, headers={"Cache-Control": "no-store"})


_SAVE_LOCKS: Dict[str, asyncio.Lock] = {}


@app.put("/api/account/{user_key}")
async def put_account_workspace(user_key: str, body: Dict[str, Any], authorization: str = Header("")):
    if not isinstance(body.get("accounts"), list) or not isinstance(body.get("updatedAt"), (int, float)):
        raise HTTPException(status_code=422, detail="Data workspace tidak lengkap")
    path = _account_path(user_key, authorization)
    # satu antrean per akun agar dua perangkat tidak menyimpan bersamaan (berlaku per instance server)
    async with _SAVE_LOCKS.setdefault(path, asyncio.Lock()):
        # tolak simpanan lama agar perangkat yang tertinggal tidak menimpa data terbaru
        current = await _rtdb("GET", f"{path}/updatedAt")
        if isinstance(current, (int, float)) and current > body["updatedAt"]:
            raise HTTPException(status_code=409, detail="Data di server lebih baru, muat ulang")
        await _rtdb("PUT", path, json=_encode_keys(body))
    return {"saved": True, "updatedAt": body["updatedAt"]}


# Pekerja otomatis (dipanggil cron)
from worker import build_worker
app.include_router(build_worker(_rtdb, _encode_keys, _decode_keys, _check_owner))


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)
