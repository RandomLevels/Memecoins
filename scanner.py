"""Solana memecoin tarayici: filtrele, Telegram'a uyar, kagit uzerinde takip et.
Alim satim yapmaz, cuzdan anahtari istemez."""
import json, os, time, urllib.parse, urllib.request

# --- AYARLAR ---
MIN_LIQ = 30_000          # likidite ($)
MIN_AGE_H, MAX_AGE_H = 1, 24
MIN_VOL_H1 = 10_000       # son 1 saat hacim ($)
TAKE_X, STOP_X = 2.0, 0.65  # 2x hedef, -%35 stop
TRACK_H = 24              # uyaridan sonra takip suresi
STATE = "state.json"

DEX = "https://api.dexscreener.com"
RUG = "https://api.rugcheck.xyz/v1/tokens/{}/report"


def get_json(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except Exception as e:
        print("istek hatasi:", url, e)
        return None


def send(text):
    token, chat = os.getenv("TG_TOKEN"), os.getenv("TG_CHAT")
    if not token or not chat:
        print("TG_TOKEN / TG_CHAT yok:\n" + text)
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=20)
        return True
    except Exception as e:
        print("telegram hatasi:", e)
        return False


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def best_pairs(addresses):
    """Her token icin en likit havuz."""
    out = {}
    for i in range(0, len(addresses), 30):
        data = get_json(f"{DEX}/tokens/v1/solana/" + ",".join(addresses[i:i + 30]))
        for p in data if isinstance(data, list) else []:
            addr = (p.get("baseToken") or {}).get("address")
            liq = num((p.get("liquidity") or {}).get("usd"))
            if addr and (addr not in out or liq > num((out[addr].get("liquidity") or {}).get("usd"))):
                out[addr] = p
        time.sleep(0.3)
    return out


def age_hours(p, now):
    created = num(p.get("pairCreatedAt"))
    return (now - created / 1000) / 3600 if created else None


def passes_market(p, now):
    age = age_hours(p, now)
    if age is None or not MIN_AGE_H <= age <= MAX_AGE_H:
        return False
    if num((p.get("liquidity") or {}).get("usd")) < MIN_LIQ:
        return False
    vol = p.get("volume") or {}
    h1, h6 = num(vol.get("h1")), num(vol.get("h6"))
    if h1 < MIN_VOL_H1:
        return False
    if age >= 2 and h1 <= h6 / min(age, 6):   # hacim ortalamanin ustunde olmali
        return False
    tx = (p.get("txns") or {}).get("h1") or {}
    return num(tx.get("buys")) > num(tx.get("sells"))


def passes_safety(addr):
    """Veri eksikse reddet."""
    r = get_json(RUG.format(addr))
    if not isinstance(r, dict) or not isinstance(r.get("token"), dict):
        return False
    t = r["token"]
    if "mintAuthority" not in t or "freezeAuthority" not in t:
        return False
    if t["mintAuthority"] or t["freezeAuthority"] or r.get("rugged"):
        return False
    risks = r.get("risks")
    if not isinstance(risks, list):
        return False
    return not any(x.get("level") == "danger" for x in risks)


def load():
    try:
        with open(STATE) as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    s.setdefault("watch", {})
    s.setdefault("alerts", {})
    return s


def main():
    now = time.time()
    s = load()

    # 1) yeni adaylari izleme listesine ekle
    for path in ("/token-profiles/latest/v1", "/token-boosts/latest/v1"):
        data = get_json(DEX + path)
        for item in data if isinstance(data, list) else []:
            addr = item.get("tokenAddress")
            if item.get("chainId") == "solana" and addr and addr not in s["alerts"]:
                s["watch"].setdefault(addr, now)
    s["watch"] = {a: t for a, t in s["watch"].items() if now - t < MAX_AGE_H * 3600}

    open_alerts = [a for a, v in s["alerts"].items() if now - v["time"] < TRACK_H * 3600]
    pairs = best_pairs(list(s["watch"]) + open_alerts)

    # 2) acik uyarilarin sonucunu takip et
    for a in open_alerts:
        v = s["alerts"][a]
        price = num((pairs.get(a) or {}).get("priceUsd"))
        if not price:
            continue
        x = price / v["entry"]
        v["last_x"] = round(x, 2)
        v["max_x"] = round(max(v["max_x"], x), 2)
        v["min_x"] = round(min(v["min_x"], x), 2)
        if not v["result"] and (x >= TAKE_X or x <= STOP_X):
            v["result"] = "hedef" if x >= TAKE_X else "stop"
            send(f"{v['symbol']}: {v['result'].upper()} ({x:.2f}x)")

    # 3) yeni uyarilar
    for a in list(s["watch"]):
        p = pairs.get(a)
        if not p or not passes_market(p, now):
            continue
        price = num(p.get("priceUsd"))
        if not price or not passes_safety(a):
            continue
        symbol = (p.get("baseToken") or {}).get("symbol") or a[:6]
        msg = (f"YENI ADAY: {symbol}\n"
               f"Fiyat: {p.get('priceUsd')} $\n"
               f"Likidite: {num((p.get('liquidity') or {}).get('usd')):,.0f} $\n"
               f"1s hacim: {num((p.get('volume') or {}).get('h1')):,.0f} $\n"
               f"Yas: {age_hours(p, now):.1f} saat\n"
               f"CA: {a}\n{p.get('url', '')}\n"
               f"Garanti degildir, kontrol et.")
        if send(msg):
            s["alerts"][a] = {"symbol": symbol, "time": now, "entry": price,
                              "last_x": 1.0, "max_x": 1.0, "min_x": 1.0, "result": ""}
            del s["watch"][a]

    with open(STATE, "w") as f:
        json.dump(s, f, indent=1)

    res = [v["result"] for v in s["alerts"].values()]
    print(f"izlenen={len(s['watch'])} uyari={len(res)} "
          f"hedef={res.count('hedef')} stop={res.count('stop')}")


if __name__ == "__main__":
    main()
