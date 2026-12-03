"""Market data laata hai aur data.json banata hai. Sirf standard library."""
import json, time, urllib.request, urllib.parse, http.cookiejar
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
      "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
errors = []

def get(url, extra=None):
    with opener.open(urllib.request.Request(url, headers={**UA, **(extra or {})}), timeout=20) as r:
        return r.read()

def chart(sym, interval, rng):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval={interval}&range={rng}"
    res = json.loads(get(url))["chart"]["result"][0]
    q, off = res["indicators"]["quote"][0], res["meta"].get("gmtoffset", 0)
    bars = [{"t": t, "d": datetime.fromtimestamp(t + off, timezone.utc).date(), "h": h, "l": l, "c": c}
            for t, h, l, c in zip(res.get("timestamp", []), q.get("high", []), q.get("low", []), q.get("close", []))
            if None not in (h, l, c)]
    return res["meta"], bars

def safe(name, fn):
    try:
        return fn()
    except Exception as e:
        errors.append(f"{name}: {type(e).__name__}")
        return None

def change(sym):
    meta, bars = chart(sym, "1d", "10d")
    price, t = meta["regularMarketPrice"], meta["regularMarketTime"]
    if time.time() - t > 5 * 86400:
        raise ValueError("old")
    day = datetime.fromtimestamp(t + meta.get("gmtoffset", 0), timezone.utc).date()
    prev = [b for b in bars if b["d"] < day][-1]["c"]
    return round((price / prev - 1) * 100, 2)

def index(sym):
    meta, intra = chart(sym, "5m", "5d")
    _, daily = chart(sym, "1d", "1mo")
    t = meta["regularMarketTime"]
    day = datetime.fromtimestamp(t, IST).date()
    prev = [b for b in daily if b["d"] < day][-1]
    today = [(datetime.fromtimestamp(b["t"], IST), b) for b in intra]
    today = [(d, b) for d, b in today if d.date() == day]
    opening = [b for d, b in today if (9, 15) <= (d.hour, d.minute) < (9, 30)]
    done = any((d.hour, d.minute) >= (9, 30) for d, _ in today)
    ok = done and len(opening) == 3
    return {"spot": round(meta["regularMarketPrice"], 2), "time": t, "date": str(day),
            "pc": round(prev["c"], 2), "ph": round(prev["h"], 2), "pl": round(prev["l"], 2),
            "orh": round(max(b["h"] for b in opening), 2) if ok else None,
            "orl": round(min(b["l"] for b in opening), 2) if ok else None}

def fiidii():
    get("https://www.nseindia.com/reports/fii-dii")
    rows = json.loads(get("https://www.nseindia.com/api/fiidiiTradeReact",
                          {"Referer": "https://www.nseindia.com/reports/fii-dii"}))
    out = {}
    for r in rows:
        key = "fii" if r["category"].upper().startswith("FII") else "dii"
        out[key] = float(str(r["netValue"]).replace(",", ""))
        out["date"] = r["date"]
    return out

def news():
    url = "https://news.google.com/rss/search?q=" + urllib.parse.quote("Nifty Sensex stock market when:1d") + "&hl=en-IN&gl=IN&ceid=IN:en"
    return [{"title": i.findtext("title"), "link": i.findtext("link")} for i in ET.fromstring(get(url)).iter("item")][:8]

def main():
    g = {k: safe(k, lambda s=s: change(s)) for k, s in
         {"dow": "^DJI", "nas": "^IXIC", "crude": "BZ=F", "inr": "INR=X"}.items()}
    asia = [v for v in (safe(s, lambda s=s: change(s)) for s in ("^N225", "^HSI", "^KS11")) if v is not None]
    g["asia"] = round(sum(asia) / len(asia), 2) if asia else None
    g["vix"] = safe("vix", lambda: round(chart("^INDIAVIX", "1d", "5d")[0]["regularMarketPrice"], 2))
    data = {"updated": int(time.time()), "global": g,
            "index": {k: safe(k, lambda s=s: index(s)) for k, s in
                      {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}.items()},
            "flows": safe("fii/dii", fiidii), "news": safe("news", news) or [], "errors": errors}
    with open("data.json", "w") as f:
        json.dump(data, f, allow_nan=False)
    print("errors:", errors)
    if not any(data["index"].values()):
        raise SystemExit("Koi index data nahi mila")

if __name__ == "__main__":
    main()
