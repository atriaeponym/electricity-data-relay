#!/usr/bin/env python3
"""Copies public electricity signals into static JSON files under docs/v1/, served by GitHub Pages.

  python3 relay.py tempo     # Tempo colours (RTE public calendar), current and previous season
  python3 relay.py prices    # day-ahead prices per bidding zone (Energy-Charts, CC BY 4.0 zones only)
  python3 relay.py config    # copies config.json (manual switches) to docs/v1/config.json

Standard library only. No user data ever reaches this relay: phones only download the files it writes.
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "docs", "v1")
USER_AGENT = "electricity-data-relay (Atria.Eponym; +https://github.com/atriaeponym/electricity-data-relay)"

TEMPO_LIGHT = "https://www.services-rte.com/cms/open_data/v1/tempoLight"
TEMPO_SEASON = "https://www.services-rte.com/cms/open_data/v1/tempo?season={season}"
TEMPO_FALLBACK = "https://www.api-couleur-tempo.fr/api/jourTempo/{which}"
PRICE_URL = "https://api.energy-charts.info/v2/price?bzn={zone}&start={start}&end={end}"

COLOURS = {"BLUE", "WHITE", "RED"}
# api-couleur-tempo.fr codes: 1 blue, 2 white, 3 red (0 = not known yet)
FALLBACK_CODES = {1: "BLUE", 2: "WHITE", 3: "RED"}
# Energy-Charts allows 2 calls a minute per address: one call every 31 s.
PRICE_SPACING_S = 31
# Price history kept per zone, in days before today.
PRICE_DAYS_KEPT = 8
PARIS = ZoneInfo("Europe/Paris")


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_json(url, tries=3):
    """GET a JSON document; waits on 429/5xx (Retry-After honoured, at most 120 s) and retries."""
    last = None
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 or e.code >= 500:
                wait = e.headers.get("Retry-After")
                time.sleep(min(int(wait) if wait and wait.isdigit() else 30 * (attempt + 1), 120))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            time.sleep(10 * (attempt + 1))
    raise RuntimeError(f"{url}: {last}")


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_json(path, data):
    """Writes only when the content changed (fetched_at aside), so an idle run makes no commit."""
    old = read_json(path, None)
    if old is not None and strip_stamp(old) == strip_stamp(data):
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)
    return True


def strip_stamp(d):
    return {k: v for k, v in d.items() if k != "fetched_at"} if isinstance(d, dict) else d


# ---------------------------------------------------------------- Tempo

def season_of(day):
    """Tempo seasons run from 1 September to 31 August: 2026-12-05 -> '2026-2027'."""
    y = day.year if day.month >= 9 else day.year - 1
    return f"{y}-{y + 1}"


def parse_rte_values(doc):
    """RTE's {"values": {"2026-12-05": "WHITE", "2026-12-05-fallback": "false", …}} -> {day: {c, fallback}}."""
    values = doc.get("values", {})
    days = {}
    for k, v in values.items():
        if k.endswith("-fallback"):
            continue
        if v not in COLOURS:
            continue
        dt.date.fromisoformat(k)  # raises on a malformed key
        days[k] = {"c": v, "fallback": values.get(k + "-fallback") == "true"}
    return days


def parse_fallback(doc):
    code = doc.get("codeJour")
    day = doc.get("dateJour")
    if code in FALLBACK_CODES and day:
        dt.date.fromisoformat(day)
        return {day: {"c": FALLBACK_CODES[code], "fallback": False, "src": "api-couleur-tempo.fr"}}
    return {}


def merge_tempo(old_days, new_days, today):
    """Newer values win; only the current and previous seasons are kept."""
    first = dt.date(int(season_of(today)[:4]) - 1, 9, 1)
    merged = dict(old_days)
    merged.update(new_days)
    return {k: merged[k] for k in sorted(merged) if dt.date.fromisoformat(k) >= first}


def run_tempo(today=None):
    today = today or dt.datetime.now(PARIS).date()
    path = os.path.join(OUT, "tempo.json")
    old = read_json(path, {"days": {}})
    new, source = {}, "RTE"
    try:
        season = season_of(today)
        new.update(parse_rte_values(get_json(TEMPO_SEASON.format(season=season))))
        prev = f"{int(season[:4]) - 1}-{season[:4]}"
        if not any(season_of(dt.date.fromisoformat(k)) == prev for k in old["days"]):
            new.update(parse_rte_values(get_json(TEMPO_SEASON.format(season=prev))))
        new.update(parse_rte_values(get_json(TEMPO_LIGHT)))
    except Exception as e:  # RTE down: the third-party copy, marked as such
        print(f"tempo: RTE failed ({e}), using the fallback", file=sys.stderr)
        source = "api-couleur-tempo.fr"
        for which in ("today", "tomorrow"):
            new.update(parse_fallback(get_json(TEMPO_FALLBACK.format(which=which))))
    if not new:
        raise RuntimeError("tempo: no colour from any source")
    data = {
        "schema": 1,
        "source": source,
        "credit": "RTE",
        "day_starts": "06:00 Europe/Paris",
        "fetched_at": iso(now_utc()),
        "days": merge_tempo(old.get("days", {}), new, today),
    }
    changed = write_json(path, data)
    print(f"tempo: {len(data['days'])} days, last {max(data['days'])}, changed={changed}")


# ---------------------------------------------------------------- prices

def load_config():
    return read_json(os.path.join(ROOT, "config.json"), {})


def is_cc_by(licence):
    return isinstance(licence, str) and "CC BY" in licence.upper().replace("-", " ")


def parse_prices(doc):
    """Energy-Charts v2 answer -> ([[unix_s, eur_mwh], …], licence, timezone)."""
    points = []
    for row in doc.get("data", []):
        price = row.get("values", {}).get("day_ahead_price")
        if price is None:
            continue
        t = dt.datetime.fromisoformat(row["timestamp"])
        points.append([int(t.timestamp()), round(float(price), 2)])
    points.sort()
    return points, doc.get("license"), doc.get("timezone"), doc.get("interval_minutes")


def merge_points(old, new, keep_from_s):
    by_t = {p[0]: p for p in old}
    by_t.update({p[0]: p for p in new})
    return [by_t[t] for t in sorted(by_t) if t >= keep_from_s]


def has_full_day(points, day, tz):
    """True when [day] (local, in [tz]) holds at least 92 quarter-hours (a spring-forward day has 92)."""
    start = int(dt.datetime.combine(day, dt.time(), tz).timestamp())
    end = int(dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), tz).timestamp())
    return sum(1 for t, _ in points if start <= t < end) >= 92


def zone_disabled(cfg, zone):
    return zone not in cfg.get("price_zones", {}) or not cfg["price_zones"][zone]


def run_prices(only=None, today=None, hour=None):
    cfg = load_config()
    zones = [z for z in cfg.get("price_zones", {}) if not only or z in only]
    now = dt.datetime.now(PARIS)
    today = today or now.date()
    hour = now.hour if hour is None else hour
    # tomorrow's auction closes at 12:00 and is published around 12:45-13:00 (Paris): before that, only a
    # missing today is worth a call
    wanted = today + dt.timedelta(days=1) if hour >= 12 else today
    tomorrow = today + dt.timedelta(days=1)
    keep_from = int(dt.datetime.combine(today - dt.timedelta(days=PRICE_DAYS_KEPT), dt.time(),
                                        dt.timezone.utc).timestamp())
    calls = 0
    for zone in zones:
        path = os.path.join(OUT, "prices", f"{zone}.json")
        old = read_json(path, {"points": []})
        if zone_disabled(cfg, zone):
            write_json(path, {"schema": 1, "zone": zone, "enabled": False, "points": [], "fetched_at": iso(now_utc())})
            print(f"prices {zone}: switched off in config.json")
            continue
        if old.get("enabled") and has_full_day(old.get("points", []), wanted,
                                               ZoneInfo(old.get("timezone") or "Europe/Paris")):
            print(f"prices {zone}: {wanted} already complete")
            continue
        if calls:
            time.sleep(PRICE_SPACING_S)
        calls += 1
        try:
            doc = get_json(PRICE_URL.format(zone=zone, start=(today - dt.timedelta(days=1)).isoformat(),
                                            end=tomorrow.isoformat()))
        except Exception as e:
            print(f"prices {zone}: failed ({e}), previous file kept", file=sys.stderr)
            continue
        points, licence, tz, step = parse_prices(doc)
        if not is_cc_by(licence):
            # the source no longer grants CC BY for this zone: nothing is shown for it
            write_json(path, {"schema": 1, "zone": zone, "enabled": False, "points": [], "licence": licence,
                              "fetched_at": iso(now_utc())})
            print(f"prices {zone}: licence is not CC BY ({licence}), zone emptied")
            continue
        data = {
            "schema": 1,
            "zone": zone,
            "enabled": True,
            "unit": "EUR/MWh",
            "step_min": step or 15,
            "timezone": tz,
            "licence": licence,
            "credit": "Bundesnetzagentur | SMARD.de",
            "via": "Energy-Charts (Fraunhofer ISE)",
            "fetched_at": iso(now_utc()),
            "points": merge_points(old.get("points", []) if old.get("enabled") else [], points, keep_from),
        }
        changed = write_json(path, data)
        print(f"prices {zone}: {len(points)} new points, {len(data['points'])} kept, changed={changed}")
        # Europe's day-ahead auction is coupled: its results come out for every zone at once. A zone still without
        # tomorrow means none has it yet: the other zones would cost one spaced call each (31 s) for nothing.
        if wanted == tomorrow and not has_full_day(data["points"], wanted, ZoneInfo(tz or "Europe/Paris")):
            rest = zones[zones.index(zone) + 1:]
            if rest:
                print(f"prices: {wanted} not published yet, {len(rest)} zones left for the next run")
            break


def run_config():
    cfg = load_config()
    cfg["fetched_at"] = iso(now_utc())
    write_json(os.path.join(OUT, "config.json"), cfg)
    print("config: copied")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "tempo":
        run_tempo()
    elif cmd == "prices":
        run_prices(only=sys.argv[2:] or None)
    elif cmd == "config":
        run_config()
    else:
        sys.exit(__doc__)
