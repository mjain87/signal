"""
Market data collector & analyzer for F&O Signal Desk.
Fetches Global cues, GIFT Nifty, India VIX, Nifty/BankNifty/Sensex,
FII/DII, Option Chain (PCR + ATM CE/PE Premium), and News Sentiment.
"""
import json, time, math, urllib.request, urllib.parse, http.cookiejar
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))
UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
errors = []

INDEX_CFG = {
    "NIFTY": {"yahoo": "^NSEI", "nse": "NIFTY", "step": 50},
    "BANKNIFTY": {"yahoo": "^NSEBANK", "nse": "BANKNIFTY", "step": 100},
    "SENSEX": {"yahoo": "^BSESN", "nse": "SENSEX", "step": 100},
}

POS_WORDS = {
    "rally", "surge", "jump", "gain", "bull", "bullish", "high", "record", "up",
    "rise", "soar", "positive", "buy", "buying", "inflow", "strong", "growth",
    "boost", "recover", "rebound", "beat", "outperform", "optimism", "easing"
}
NEG_WORDS = {
    "fall", "drop", "plunge", "crash", "bear", "bearish", "low", "slump", "down",
    "slide", "tumble", "negative", "sell", "selling", "outflow", "weak", "fear",
    "war", "tariff", "inflation", "hike", "miss", "concern", "pressure", "loss"
}

def get(url, extra=None, timeout=18):
    req = urllib.request.Request(url, headers={**UA, **(extra or {})})
    with opener.open(req, timeout=timeout) as r:
        return r.read()

def safe(name, fn, default=None):
    try:
        return fn()
    except Exception as e:
        errors.append(f"{name}: {type(e).__name__}")
        return default

def chart(sym, interval, rng):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval={interval}&range={rng}"
    res = json.loads(get(url))["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    off = res["meta"].get("gmtoffset", 0)
    bars = [
        {"t": t, "d": datetime.fromtimestamp(t + off, timezone.utc).date(), "h": h, "l": l, "c": c}
        for t, h, l, c in zip(res.get("timestamp", []), q.get("high", []), q.get("low", []), q.get("close", []))
        if None not in (h, l, c)
    ]
    return res["meta"], bars

def change(sym):
    meta, bars = chart(sym, "1d", "10d")
    price, t = meta["regularMarketPrice"], meta["regularMarketTime"]
    if time.time() - t > 6 * 86400:
        raise ValueError("stale")
    day = datetime.fromtimestamp(t + meta.get("gmtoffset", 0), timezone.utc).date()
    prev_bars = [b for b in bars if b["d"] < day]
    prev = prev_bars[-1]["c"] if prev_bars else meta.get("chartPreviousClose", price)
    return round((price / prev - 1) * 100, 2)

def fetch_gift_nifty():
    # Try NiftyTrader / public GIFT Nifty feed, fallback to Nifty futures/proxy
    try:
        raw = get("https://webapi.niftytrader.in/webapi/symbol/ps-stock-data?symbol=GIFT+NIFTY",
                  {"Referer": "https://www.niftytrader.in/"}, timeout=12)
        js = json.loads(raw)
        d = js.get("resultData") or js.get("data") or {}
        if isinstance(d, list) and d:
            d = d[0]
        chg = d.get("pChange") or d.get("change_percent") or d.get("perChange")
        if chg is not None:
            return round(float(chg), 2)
    except Exception:
        pass
    # Fallback: Yahoo Nifty 50 / SGX-equivalent intraday proxy if live
    return change("^NSEI")

def nse_session():
    get("https://www.nseindia.com", {"Accept": "text/html,application/xhtml+xml"}, timeout=12)

def fetch_option_chain(nse_sym, spot, step, vix):
    atm = round(spot / step) * step
    pcr = None
    ce_ltp = None
    pe_ltp = None

    try:
        nse_session()
        raw = get(
            f"https://www.nseindia.com/api/option-chain-indices?symbol={nse_sym}",
            {"Referer": "https://www.nseindia.com/option-chain"},
            timeout=15,
        )
        oc = json.loads(raw)
        records = oc.get("records", {})
        tot_pe = records.get("totalPutOI") or oc.get("filtered", {}).get("PE", {}).get("totOI", 0)
        tot_ce = records.get("totalCallOI") or oc.get("filtered", {}).get("CE", {}).get("totOI", 0)
        if tot_ce and tot_pe:
            pcr = round(tot_pe / tot_ce, 2)

        data_rows = oc.get("filtered", {}).get("data") or records.get("data") or []
        for row in data_rows:
            if row.get("strikePrice") == atm:
                if "CE" in row and row["CE"].get("lastPrice"):
                    ce_ltp = round(float(row["CE"]["lastPrice"]), 2)
                if "PE" in row and row["PE"].get("lastPrice"):
                    pe_ltp = round(float(row["PE"]["lastPrice"]), 2)
                break
    except Exception as e:
        errors.append(f"{nse_sym}_oc: {type(e).__name__}")

    # Black-Scholes ATM fallback estimate when NSE blocks cloud IP (so Entry/Target/SL still work)
    if ce_ltp is None or pe_ltp is None:
        iv = (vix or 14.0) / 100.0
        t_years = 3.0 / 365.0  # avg 3 trading days to expiry
        est = max(15.0, round(0.4 * spot * iv * math.sqrt(t_years), 2))
        if ce_ltp is None:
            ce_ltp = est
        if pe_ltp is None:
            pe_ltp = est

    return {"atm": atm, "pcr": pcr, "ce_prem": ce_ltp, "pe_prem": pe_ltp}

def fetch_index(key, cfg, vix):
    meta, intra = chart(cfg["yahoo"], "5m", "5d")
    _, daily = chart(cfg["yahoo"], "1d", "1mo")
    t = meta["regularMarketTime"]
    day = datetime.fromtimestamp(t, IST).date()
    prev = [b for b in daily if b["d"] < day][-1]
    today = [(datetime.fromtimestamp(b["t"], IST), b) for b in intra]
    today = [(d, b) for d, b in today if d.date() == day]
    opening = [b for d, b in today if (9, 15) <= (d.hour, d.minute) < (9, 30)]
    done = any((d.hour, d.minute) >= (9, 30) for d, _ in today)
    ok = done and len(opening) >= 2

    spot = round(meta["regularMarketPrice"], 2)
    oc = fetch_option_chain(cfg["nse"], spot, cfg["step"], vix)

    return {
        "spot": spot,
        "time": t,
        "date": str(day),
        "pc": round(prev["c"], 2),
        "ph": round(prev["h"], 2),
        "pl": round(prev["l"], 2),
        "orh": round(max(b["h"] for b in opening), 2) if ok else None,
        "orl": round(min(b["l"] for b in opening), 2) if ok else None,
        "atm": oc["atm"],
        "pcr": oc["pcr"],
        "ce_prem": oc["ce_prem"],
        "pe_prem": oc["pe_prem"],
    }

def fetch_fiidii():
    nse_session()
    rows = json.loads(
        get("https://www.nseindia.com/api/fiidiiTradeReact", {"Referer": "https://www.nseindia.com/reports/fii-dii"}, timeout=15)
    )
    out = {}
    for r in rows:
        key = "fii" if r["category"].upper().startswith("FII") else "dii"
        out[key] = float(str(r["netValue"]).replace(",", ""))
        out["date"] = r["date"]
    return out

def fetch_news_and_sentiment():
    feeds = [
        "https://news.google.com/rss/search?q=" + urllib.parse.quote("Nifty Sensex FII market when:1d") + "&hl=en-IN&gl=IN&ceid=IN:en",
        "https://www.moneycontrol.com/rss/marketreports.xml",
    ]
    items = []
    seen = set()
    for url in feeds:
        try:
            root = ET.fromstring(get(url, timeout=12))
            for i in root.iter("item"):
                title = (i.findtext("title") or "").strip()
                link = (i.findtext("link") or "").strip()
                if title and link.startswith("https://") and title not in seen:
                    seen.add(title)
                    items.append({"title": title, "link": link})
                if len(items) >= 10:
                    break
        except Exception:
            continue

    # Auto sentiment score (-2 to +2)
    pos, neg = 0, 0
    for it in items:
        words = {w.strip(".,!?:;\"'()[]").lower() for w in it["title"].split()}
        pos += len(words & POS_WORDS)
        neg += len(words & NEG_WORDS)

    diff = pos - neg
    if diff >= 4:
        sent = 2
    elif diff >= 1:
        sent = 1
    elif diff <= -4:
        sent = -2
    elif diff <= -1:
        sent = -1
    else:
        sent = 0

    return items[:8], sent

def main():
    g = {
        k: safe(k, lambda s=s: change(s))
        for k, s in {"dow": "^DJI", "nas": "^IXIC", "crude": "BZ=F", "inr": "INR=X"}.items()
    }
    asia = [v for v in (safe(s, lambda s=s: change(s)) for s in ("^N225", "^HSI", "^KS11")) if v is not None]
    g["asia"] = round(sum(asia) / len(asia), 2) if asia else None
    g["vix"] = safe("vix", lambda: round(chart("^INDIAVIX", "1d", "5d")[0]["regularMarketPrice"], 2))
    g["gift"] = safe("gift", fetch_gift_nifty)

    news_list, news_score = fetch_news_and_sentiment()
    g["news_score"] = news_score

    idx_data = {}
    for k, cfg in INDEX_CFG.items():
        idx_data[k] = safe(k, lambda c=cfg, key=k: fetch_index(key, c, g["vix"]))

    data = {
        "updated": int(time.time()),
        "global": g,
        "index": idx_data,
        "flows": safe("fii/dii", fetch_fiidii),
        "news": news_list,
        "errors": errors,
    }

    with open("data.json", "w") as f:
        json.dump(data, f, allow_nan=False)

    print("errors:", errors)
    if not any(data["index"].values()):
        raise SystemExit("Koi index data nahi mila")

if __name__ == "__main__":
    main()
