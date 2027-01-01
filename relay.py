#!/usr/bin/env python3
"""Copies public electricity signals into static JSON files under docs/v1/, served by GitHub Pages.

  python3 relay.py tempo     # Tempo colours (RTE public calendar), current and previous season
  python3 relay.py prices    # day-ahead prices per bidding zone (Energy-Charts, CC BY 4.0 zones only; SMARD.de
                             # directly for FR, PL, SE4 and HU when Energy-Charts fails)
  python3 relay.py config    # copies config.json (manual switches) to docs/v1/config.json
  python3 relay.py health    # fails (exit 1) once per outage: when a zone newly falls 24 h behind, or Tempo 36 h

Standard library only. No user data ever reaches this relay: phones only download the files it writes.
"""
import datetime as dt
import json
import os
import subprocess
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
# SMARD.de, the Bundesnetzagentur's platform Energy-Charts credits for these prices: same values, quarter-hours and
# unit (checked 01/01/2027 on 7 to 9 days per zone). Its data is « for free use » (§ 111d EnWG) under CC BY 4.0,
# credit « Bundesnetzagentur | SMARD.de » (smard.de/home/datennutzung). Used only when Energy-Charts fails.
SMARD_INDEX = "https://www.smard.de/app/chart_data/{f}/DE/index_quarterhour.json"
SMARD_SERIES = "https://www.smard.de/app/chart_data/{f}/DE/{f}_DE_quarterhour_{ts}.json"
SMARD_FILTERS = {"FR": 254, "PL": 257, "SE4": 258, "HU": 262}
SMARD_LICENCE = "CC BY 4.0 (creativecommons.org/licenses/by/4.0) from Bundesnetzagentur | SMARD.de"

COLOURS = {"BLUE", "WHITE", "RED"}
# api-couleur-tempo.fr codes: 1 blue, 2 white, 3 red (0 = not known yet)
FALLBACK_CODES = {1: "BLUE", 2: "WHITE", 3: "RED"}
# Energy-Charts allows 2 calls a minute per address: one call every 31 s.
PRICE_SPACING_S = 31
# Price history kept per zone, in days before today.
PRICE_DAYS_KEPT = 8
PARIS = ZoneInfo("Europe/Paris")
# 29/12-31/12/2026: Energy-Charts answered 504 after 30 s for most zones; 5 min lost per zone made every run hit the
# job's 30 min limit before publishing, so nothing (Tempo included) went out for 3 days. Each zone now gets at most
# 2 calls of 25 s, the prices step stops starting zones after PRICE_BUDGET_S, and each zone is published once read.
PRICE_TIMEOUT_S = 25
PRICE_TRIES = 2
PRICE_BUDGET_S = 15 * 60
# Hungary gets a longer wait and 2 more tries on Energy-Charts, while the price budget allows (at most 3 x 60 s
# plus 2 waits of 31 s), before SMARD.de.
PRICE_SLOW_ZONES = {"HU": (3, 60)}
# A zone (or Tempo) whose data is older than this is late. The health step fails the run once per outage: the late
# keys already reported are kept in docs/v1/health.json, a key leaves it when its data is back, and a run fails again
# only when a new key falls behind (the relay runs every 10 min at times: one mail per outage, not dozens a day).
# 24 h for a zone: one missing day is an outage (29/12/2026: three zones were 3 days late before the first mail).
# 36 h for Tempo: its fetched_at moves only when a colour changes, once a day at a time that varies.
STALE_HOURS = 24
TEMPO_STALE_HOURS = 36


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_json(url, tries=3, timeout=40, max_wait=120):
    """GET a JSON document; waits on 429/5xx (Retry-After honoured, at most max_wait s) and retries."""
    last = None
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 429 or e.code >= 500:
                if attempt + 1 < tries:
                    wait = e.headers.get("Retry-After")
                    time.sleep(min(int(wait) if wait and wait.isdigit() else 30 * (attempt + 1), max_wait))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            if attempt + 1 < tries:
                time.sleep(min(10 * (attempt + 1), max_wait))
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


def smard_points(zone, start_s, end_s):
    """SMARD quarter-hour day-ahead prices of [zone] in [start_s, end_s) -> [[unix_s, eur_mwh], …] (EUR/MWh).
    Its series are weekly files named by their first millisecond: only those that can overlap the window are read."""
    f = SMARD_FILTERS[zone]
    stamps = get_json(SMARD_INDEX.format(f=f), tries=2, timeout=PRICE_TIMEOUT_S)["timestamps"]
    wanted = [ts for ts in stamps if (start_s - 8 * 86400) * 1000 < ts < end_s * 1000]
    points = []
    for ts in wanted:
        for t_ms, price in get_json(SMARD_SERIES.format(f=f, ts=ts), tries=2, timeout=PRICE_TIMEOUT_S)["series"]:
            if price is not None and start_s <= t_ms // 1000 < end_s:
                points.append([t_ms // 1000, round(float(price), 2)])
    points.sort()
    return points


def zone_disabled(cfg, zone):
    return zone not in cfg.get("price_zones", {}) or not cfg["price_zones"][zone]


def publish():
    """Pushes docs/ now (RELAY_PUBLISH=1, set by the workflow), so a slow zone after this one cannot hold it back."""
    if os.environ.get("RELAY_PUBLISH") == "1":
        subprocess.run([os.path.join(ROOT, "publish.sh")], cwd=ROOT, check=False)


def run_prices(only=None, today=None, hour=None, budget_s=None):
    cfg = load_config()
    started = time.monotonic()
    budget_s = PRICE_BUDGET_S if budget_s is None else budget_s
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
    not_out = False   # tomorrow is not published yet (seen on an earlier zone this run)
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
        # a zone that only lacks tomorrow waits with the others; one that also lacks today is still read
        # (01/01/2027: PL and SE4, 3 days late, were never tried again once FR said tomorrow was not out)
        if not_out and old.get("enabled") and has_full_day(old.get("points", []), today,
                                                           ZoneInfo(old.get("timezone") or "Europe/Paris")):
            continue
        if time.monotonic() - started > budget_s:
            print(f"prices: time budget spent, {zone} and the zones after it wait for the next run", file=sys.stderr)
            break
        if calls:
            time.sleep(PRICE_SPACING_S)
        calls += 1
        tries, timeout = PRICE_TRIES, PRICE_TIMEOUT_S
        if zone in PRICE_SLOW_ZONES:
            slow_tries, slow_timeout = PRICE_SLOW_ZONES[zone]
            if budget_s - (time.monotonic() - started) >= slow_tries * (slow_timeout + PRICE_SPACING_S):
                tries, timeout = slow_tries, slow_timeout
        via = "Energy-Charts (Fraunhofer ISE)"
        try:
            doc = get_json(PRICE_URL.format(zone=zone, start=(today - dt.timedelta(days=1)).isoformat(),
                                            end=tomorrow.isoformat()),
                           tries=tries, timeout=timeout, max_wait=PRICE_SPACING_S)
            points, licence, tz, step = parse_prices(doc)
        except Exception as e:
            if zone not in SMARD_FILTERS:
                print(f"prices {zone}: failed ({e}), previous file kept", file=sys.stderr)
                continue
            print(f"prices {zone}: Energy-Charts failed ({e}), reading SMARD.de", file=sys.stderr)
            tz = old.get("timezone") or "Europe/Paris"
            zone_tz = ZoneInfo(tz)
            start_s = int(dt.datetime.combine(today - dt.timedelta(days=1), dt.time(), zone_tz).timestamp())
            end_s = int(dt.datetime.combine(tomorrow + dt.timedelta(days=1), dt.time(), zone_tz).timestamp())
            try:
                points = smard_points(zone, start_s, end_s)
            except Exception as e2:
                print(f"prices {zone}: SMARD.de failed too ({e2}), previous file kept", file=sys.stderr)
                continue
            licence, step, via = SMARD_LICENCE, 15, "SMARD.de (Bundesnetzagentur)"
        if not is_cc_by(licence):
            # the source no longer grants CC BY for this zone: nothing is shown for it
            write_json(path, {"schema": 1, "zone": zone, "enabled": False, "points": [], "licence": licence,
                              "fetched_at": iso(now_utc())})
            print(f"prices {zone}: licence is not CC BY ({licence}), zone emptied")
            publish()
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
            "via": via,
            "fetched_at": iso(now_utc()),
            "points": merge_points(old.get("points", []) if old.get("enabled") else [], points, keep_from),
        }
        changed = write_json(path, data)
        print(f"prices {zone}: {len(points)} new points, {len(data['points'])} kept, changed={changed}")
        if changed:
            publish()
        # Europe's day-ahead auction is coupled: its results come out for every zone at once. A zone still without
        # tomorrow means none has it yet: the other zones would cost one spaced call each (31 s) for nothing.
        # (SMARD.de publishes a few hours after Energy-Charts: only an Energy-Charts answer says tomorrow is not out)
        if wanted == tomorrow and not not_out and via.startswith("Energy-Charts") \
                and not has_full_day(data["points"], wanted, ZoneInfo(tz or "Europe/Paris")):
            not_out = True
            print(f"prices: {wanted} not published yet, only zones that also lack today are read in this run")


def stale(now=None):
    """Lines naming every enabled zone more than STALE_HOURS behind, and Tempo more than TEMPO_STALE_HOURS; empty when all is fresh.
    A zone is behind by the time between the end of its last price and the end of today (Paris); Tempo by the age
    of its last successful read."""
    now = now or now_utc()
    cfg = load_config()
    end_today = dt.datetime.combine(now.astimezone(PARIS).date() + dt.timedelta(days=1), dt.time(), PARIS)
    out = []
    for zone in cfg.get("price_zones", {}):
        if zone_disabled(cfg, zone):
            continue
        doc = read_json(os.path.join(OUT, "prices", f"{zone}.json"), {})
        if not doc.get("enabled", True):
            continue
        pts = doc.get("points") or []
        if not pts:
            out.append(f"prices {zone}: no price at all")
            continue
        last_end = dt.datetime.fromtimestamp(pts[-1][0] + 60 * (doc.get("step_min") or 15), dt.timezone.utc)
        late = (end_today - last_end).total_seconds() / 3600
        if late > STALE_HOURS:
            out.append(f"prices {zone}: {late:.0f} h behind (last price ends {iso(last_end)})")
    tempo = read_json(os.path.join(OUT, "tempo.json"), {})
    try:
        age = (now - dt.datetime.fromisoformat(tempo["fetched_at"].replace("Z", "+00:00"))).total_seconds() / 3600
    except (KeyError, ValueError):
        age = float("inf")
    if age > TEMPO_STALE_HOURS:
        out.append(f"tempo: last read {age:.0f} h ago")
    return out


def run_health(now=None):
    lines = stale(now)
    late = {line.split(":")[0]: line for line in lines}   # « prices FR » or « tempo »
    path = os.path.join(OUT, "health.json")
    reported = set(read_json(path, {}).get("reported", []))
    new = sorted(set(late) - reported)
    back = sorted(reported - set(late))
    # keys only (no hours), under fetched_at: the file changes, and is committed, only when a key comes or goes
    write_json(path, {"schema": 1, "fetched_at": iso(now or now_utc()), "reported": sorted(late)})
    summary = ["## Relay health", ""] + ([f"- {l}" for l in sorted(late.values())] or ["Every zone and Tempo are fresh."])
    if new:
        summary += ["", f"New since the last report: {', '.join(new)}"]
    if back:
        summary += ["", f"Back: {', '.join(back)}"]
    text = "\n".join(summary) + "\n"
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(text)
    return 1 if new else 0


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
    elif cmd == "health":
        sys.exit(run_health())
    else:
        sys.exit(__doc__)
