"""Unit tests of the relay's parsing and merging rules (no network): python3 -m unittest -v"""
import datetime as dt
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import relay

PARIS = ZoneInfo("Europe/Paris")


class Tempo(unittest.TestCase):
    def test_season(self):
        self.assertEqual(relay.season_of(dt.date(2026, 12, 5)), "2026-2027")
        self.assertEqual(relay.season_of(dt.date(2027, 8, 31)), "2026-2027")
        self.assertEqual(relay.season_of(dt.date(2027, 9, 1)), "2027-2028")

    def test_parse_rte(self):
        doc = {"values": {"2026-12-06-fallback": "false", "2026-12-05": "WHITE", "2026-12-06": "BLUE",
                          "2026-12-05-fallback": "true", "2026-12-07": "UNKNOWN"}}
        self.assertEqual(relay.parse_rte_values(doc), {
            "2026-12-05": {"c": "WHITE", "fallback": True},
            "2026-12-06": {"c": "BLUE", "fallback": False},
        })

    def test_parse_fallback(self):
        self.assertEqual(relay.parse_fallback({"dateJour": "2026-12-06", "codeJour": 3}),
                         {"2026-12-06": {"c": "RED", "fallback": False, "src": "api-couleur-tempo.fr"}})
        self.assertEqual(relay.parse_fallback({"dateJour": "2026-12-07", "codeJour": 0}), {})

    def test_merge_keeps_two_seasons(self):
        old = {"2025-08-31": {"c": "BLUE"}, "2025-09-01": {"c": "RED"}, "2026-12-05": {"c": "BLUE"}}
        new = {"2026-12-05": {"c": "WHITE"}}
        merged = relay.merge_tempo(old, new, dt.date(2026, 12, 5))
        self.assertEqual(list(merged), ["2025-09-01", "2026-12-05"])
        self.assertEqual(merged["2026-12-05"]["c"], "WHITE")


class Prices(unittest.TestCase):
    def doc(self, licence="CC BY 4.0 (creativecommons.org/licenses/by/4.0) from Bundesnetzagentur | SMARD.de"):
        return {"license": licence, "timezone": "Europe/Paris", "interval_minutes": 15, "data": [
            {"timestamp": "2026-12-05T00:15:00+01:00", "values": {"day_ahead_price": 249.834}},
            {"timestamp": "2026-12-05T00:00:00+01:00", "values": {"day_ahead_price": -1.5}},
            {"timestamp": "2026-12-05T00:30:00+01:00", "values": {"day_ahead_price": None}},
        ]}

    def test_parse_sorted_rounded_skips_null(self):
        points, licence, tz, step = relay.parse_prices(self.doc())
        self.assertEqual(points, [[1796425200, -1.5], [1796426100, 249.83]])
        self.assertEqual((tz, step), ("Europe/Paris", 15))
        self.assertTrue(relay.is_cc_by(licence))

    def test_licence_check(self):
        self.assertFalse(relay.is_cc_by("Private use only"))
        self.assertFalse(relay.is_cc_by(None))
        self.assertTrue(relay.is_cc_by("CC-BY 4.0"))

    def test_merge_drops_old_and_overwrites(self):
        merged = relay.merge_points([[100, 1.0], [200, 2.0]], [[200, 3.0], [300, 4.0]], 150)
        self.assertEqual(merged, [[200, 3.0], [300, 4.0]])

    def test_full_day_counts_quarter_hours_with_clock_changes(self):
        def day(d):
            start = dt.datetime.combine(d, dt.time(), PARIS)
            end = dt.datetime.combine(d + dt.timedelta(days=1), dt.time(), PARIS)
            n = int((end.timestamp() - start.timestamp()) // 900)  # aware datetimes in one zone subtract as wall time
            return [[int(start.timestamp()) + 900 * i, 1.0] for i in range(n)], n
        spring, n = day(dt.date(2027, 3, 28))
        self.assertEqual(n, 92)
        self.assertTrue(relay.has_full_day(spring, dt.date(2027, 3, 28), PARIS))
        autumn, n = day(dt.date(2027, 10, 31))
        self.assertEqual(n, 100)
        self.assertFalse(relay.has_full_day(autumn[:50], dt.date(2027, 10, 31), PARIS))

    def test_switched_off_and_non_cc_by_zones_are_emptied(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"FR": True, "ES": False}}), \
                mock.patch.object(relay, "get_json", return_value=self.doc("Private use only")), \
                mock.patch.object(relay.time, "sleep"):
            relay.run_prices(today=dt.date(2026, 12, 5))
            fr = relay.read_json(os.path.join(d, "prices", "FR.json"), None)
            es = relay.read_json(os.path.join(d, "prices", "ES.json"), None)
        self.assertEqual((fr["enabled"], fr["points"]), (False, []))
        self.assertEqual((es["enabled"], es["points"]), (False, []))

    def test_cc_by_zone_written_with_credit(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"FR": True}}), \
                mock.patch.object(relay, "get_json", return_value=self.doc()), \
                mock.patch.object(relay.time, "sleep"):
            relay.run_prices(today=dt.date(2026, 12, 5))
            fr = relay.read_json(os.path.join(d, "prices", "FR.json"), None)
        self.assertTrue(fr["enabled"])
        self.assertEqual(fr["credit"], "Bundesnetzagentur | SMARD.de")
        self.assertEqual(len(fr["points"]), 2)


    def test_no_call_before_noon_when_today_is_complete(self):
        day = dt.date(2026, 12, 5)
        start = int(dt.datetime.combine(day, dt.time(), PARIS).timestamp())
        full = {"enabled": True, "timezone": "Europe/Paris", "points": [[start + 900 * i, 1.0] for i in range(96)]}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"FR": True}}), \
                mock.patch.object(relay, "get_json") as get:
            relay.write_json(os.path.join(d, "prices", "FR.json"), full)
            relay.run_prices(today=day, hour=9)
            get.assert_not_called()
            get.return_value = self.doc()
            relay.run_prices(today=day, hour=13)
            get.assert_called_once()

    def test_one_call_while_tomorrow_is_not_published(self):
        """06/12/2026: every afternoon run before the auction results made 14 spaced calls (7 min) for nothing."""
        zones = {"FR": True, "BE": True, "NL": True}
        day = dt.date(2026, 12, 5)
        start = int(dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), PARIS).timestamp())
        published = dict(self.doc(), data=[{"timestamp": dt.datetime.fromtimestamp(start + 900 * i, PARIS).isoformat(),
                                             "values": {"day_ahead_price": 50.0}} for i in range(96)])
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": zones}), \
                mock.patch.object(relay.time, "sleep") as sleep, \
                mock.patch.object(relay, "get_json", return_value=self.doc()) as get:
            today = int(dt.datetime.combine(day, dt.time(), PARIS).timestamp())
            for z in zones:   # today complete everywhere: only tomorrow is awaited
                relay.write_json(os.path.join(d, "prices", f"{z}.json"),
                                 {"enabled": True, "timezone": "Europe/Paris",
                                  "points": [[today + 900 * i, 1.0] for i in range(96)]})
            relay.run_prices(today=day, hour=13)
            self.assertEqual(get.call_count, 1)
            sleep.assert_not_called()
            get.return_value = published
            relay.run_prices(today=day, hour=13)
            self.assertEqual(get.call_count, 1 + 3)
            relay.run_prices(today=day, hour=14)
            self.assertEqual(get.call_count, 1 + 3)


class SlowSource(unittest.TestCase):
    """29/12-31/12/2026: Energy-Charts answered 504 after 30 s for most zones and no run published for 3 days."""

    def test_a_failing_zone_costs_two_short_calls(self):
        err = relay.urllib.error.HTTPError("https://example.invalid/p", 504, "Gateway Time-out", {}, None)
        with mock.patch.object(relay.urllib.request, "urlopen", side_effect=err) as op, \
                mock.patch.object(relay.time, "sleep") as sleep:
            with self.assertRaises(RuntimeError):
                relay.get_json("https://example.invalid/p", tries=relay.PRICE_TRIES, timeout=relay.PRICE_TIMEOUT_S, max_wait=relay.PRICE_SPACING_S)
        self.assertEqual(op.call_count, 2)
        self.assertEqual(op.call_args.kwargs["timeout"], 25)
        self.assertEqual(sleep.call_count, 1)  # no wait after the last try
        self.assertLessEqual(sleep.call_args.args[0], relay.PRICE_SPACING_S)

    def test_budget_stops_new_zones_and_each_read_zone_is_published(self):
        doc = Prices().doc()
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"CZ": True, "BE": True, "NL": True}}), \
                mock.patch.object(relay.time, "sleep"), \
                mock.patch.object(relay, "publish") as pub, \
                mock.patch.object(relay, "get_json", side_effect=[RuntimeError("504"), doc, doc]) as get:
            relay.run_prices(today=dt.date(2026, 12, 5), hour=9)
            self.assertEqual(get.call_count, 3)  # the failing CZ does not stop BE and NL
            self.assertEqual(pub.call_count, 2)  # BE and NL pushed as soon as read
            get.reset_mock(side_effect=True)
            relay.run_prices(today=dt.date(2026, 12, 5), hour=9, budget_s=-1)
            get.assert_not_called()

    def test_publish_runs_only_in_the_workflow(self):
        with mock.patch.object(relay.subprocess, "run") as run, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RELAY_PUBLISH", None)
            relay.publish()
            run.assert_not_called()
            os.environ["RELAY_PUBLISH"] = "1"
            relay.publish()
            run.assert_called_once()

    def test_health_names_zones_24_h_and_tempo_36_h_behind(self):
        now = dt.datetime(2027, 1, 1, 1, 30, tzinfo=dt.timezone.utc)
        def zone(last_paris):
            t = int(dt.datetime.fromisoformat(last_paris).replace(tzinfo=PARIS).timestamp())
            return {"enabled": True, "step_min": 15, "points": [[t, 50.0]]}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config",
                                  return_value={"price_zones": {"FR": True, "DE-LU": True, "ES": False}}):
            relay.write_json(os.path.join(d, "prices", "FR.json"), zone("2026-12-29T23:45"))     # the real outage
            relay.write_json(os.path.join(d, "prices", "DE-LU.json"), zone("2026-12-31T23:45"))  # fresh
            relay.write_json(os.path.join(d, "tempo.json"), {"fetched_at": "2026-12-31T11:03:19Z", "days": {}})
            lines = relay.stale(now)
            self.assertEqual(len(lines), 1)
            self.assertIn("prices FR: 72 h behind", lines[0])  # 30/12, 31/12 and 01/01 missing
            self.assertFalse(any(l.startswith("tempo:") for l in relay.stale(now + dt.timedelta(hours=12))))  # 26 h: not late
            lines = relay.stale(now + dt.timedelta(days=1))
            self.assertTrue(any(l.startswith("tempo:") for l in lines))
            self.assertIn("prices DE-LU: 48 h behind", [l[:len("prices DE-LU: 48 h behind")] for l in lines])  # one missing day is enough
            self.assertTrue(any("DE-LU" in l for l in lines))


class LateZones(unittest.TestCase):
    def test_a_zone_without_today_is_read_even_when_tomorrow_is_not_out(self):
        """01/01/2027: FR had no 02/01 yet, so PL and SE4, 3 days late, were never tried again."""
        day = dt.date(2027, 1, 1)
        start = int(dt.datetime.combine(day, dt.time(), PARIS).timestamp())
        full = {"enabled": True, "timezone": "Europe/Paris", "points": [[start + 900 * i, 1.0] for i in range(96)]}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"FR": True, "BE": True, "PL": True}}), \
                mock.patch.object(relay.time, "sleep"), \
                mock.patch.object(relay, "get_json", return_value=Prices().doc()) as get:
            relay.write_json(os.path.join(d, "prices", "FR.json"), full)
            relay.write_json(os.path.join(d, "prices", "BE.json"), full)
            relay.run_prices(today=day, hour=21)
            self.assertEqual([c.args[0].split("bzn=")[1][:2] for c in get.call_args_list], ["FR", "PL"])


class SmardFallback(unittest.TestCase):
    """01/01/2027: Energy-Charts timed out for hours; SMARD.de serves the same prices for FR, PL and SE4."""

    def setUp(self):
        self.day = dt.date(2027, 1, 1)
        week = int(dt.datetime(2026, 12, 28, tzinfo=ZoneInfo("Europe/Berlin")).timestamp()) * 1000
        self.week = week
        self.start = int(dt.datetime.combine(self.day - dt.timedelta(days=1), dt.time(), PARIS).timestamp())
        series = [[week + 900_000 * i, 80.123] for i in range(7 * 96)] + [[week + 7 * 96 * 900_000, None]]
        self.answers = {relay.SMARD_INDEX.format(f=254): {"timestamps": [week - 7 * 86400_000 * 2, week - 7 * 86400_000, week]},
                        relay.SMARD_SERIES.format(f=254, ts=week): {"series": series},
                        relay.SMARD_SERIES.format(f=254, ts=week - 7 * 86400_000): {"series": []}}

    def fake(self, url, **kw):
        if "energy-charts" in url:
            raise RuntimeError("504")
        return self.answers[url]

    def test_fr_is_read_from_smard_when_energy_charts_fails(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"FR": True}}), \
                mock.patch.object(relay, "get_json", side_effect=self.fake) as get:
            relay.run_prices(today=self.day, hour=9)
            fr = relay.read_json(os.path.join(d, "prices", "FR.json"), {})
        urls = [c.args[0] for c in get.call_args_list]
        self.assertEqual(len(urls), 3)   # Energy-Charts, the index, the only week that overlaps 31/12-02/01
        self.assertEqual(fr["via"], "SMARD.de (Bundesnetzagentur)")
        self.assertEqual(fr["credit"], "Bundesnetzagentur | SMARD.de")
        self.assertTrue(relay.is_cc_by(fr["licence"]))
        self.assertEqual((fr["unit"], fr["step_min"]), ("EUR/MWh", 15))
        self.assertEqual(fr["points"][0], [self.start, 80.12])
        # 31/12, 01/01 and the 02/01 quarter-hours the week file holds (it ends 03/01 24:00 Berlin)
        self.assertEqual(len(fr["points"]), 3 * 96)

    def test_smard_without_tomorrow_does_not_hold_back_the_other_zones(self):
        """01/01/2027 21:50: SMARD had no 02/01 for PL yet while Energy-Charts had it for the other zones."""
        start = int(dt.datetime.combine(self.day, dt.time(), PARIS).timestamp())
        full = {"enabled": True, "timezone": "Europe/Paris", "points": [[start + 900 * i, 1.0] for i in range(96)]}
        week = relay.SMARD_SERIES.format(f=254, ts=self.week)
        self.answers[week] = {"series": [p for p in self.answers[week]["series"] if p[0] < (start + 86400) * 1000]}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"FR": True, "BE": True}}), \
                mock.patch.object(relay.time, "sleep"), \
                mock.patch.object(relay, "get_json", side_effect=lambda url, **kw: Prices().doc() if "BE" in url else self.fake(url)) as get:
            for z in ("FR", "BE"):
                relay.write_json(os.path.join(d, "prices", f"{z}.json"), full)
            relay.run_prices(today=self.day, hour=21)
            self.assertTrue(any("bzn=BE" in c.args[0] for c in get.call_args_list))

    def test_a_zone_without_smard_keeps_its_file(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"CZ": True}}), \
                mock.patch.object(relay, "get_json", side_effect=self.fake) as get:
            relay.run_prices(today=self.day, hour=9)
            self.assertEqual(get.call_count, 1)
            self.assertFalse(os.path.exists(os.path.join(d, "prices", "CZ.json")))

    def test_every_fallback_zone_has_its_smard_filter(self):
        # filters matched on 01/01/2027 against the relay's Energy-Charts copy: 0 gap over 7 to 9 days
        self.assertEqual(relay.SMARD_FILTERS, {"FR": 254, "PL": 257, "SE4": 258, "HU": 262})

    def test_hungary_falls_back_to_smard(self):
        self.answers = {k.replace("/254/", "/262/").replace("254_DE", "262_DE"): v for k, v in self.answers.items()}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"HU": True}}), \
                mock.patch.object(relay, "get_json", side_effect=self.fake):
            relay.run_prices(today=self.day, hour=9)
            hu = relay.read_json(os.path.join(d, "prices", "HU.json"), {})
        self.assertEqual((hu["via"], len(hu["points"])), ("SMARD.de (Bundesnetzagentur)", 3 * 96))

    def test_hungary_gets_three_tries_of_60_s_within_the_budget(self):
        for budget, expected in ((relay.PRICE_BUDGET_S, (3, 60)), (200, (relay.PRICE_TRIES, relay.PRICE_TIMEOUT_S))):
            with tempfile.TemporaryDirectory() as d, \
                    mock.patch.object(relay, "OUT", d), \
                    mock.patch.object(relay, "load_config", return_value={"price_zones": {"HU": True}}), \
                    mock.patch.object(relay, "get_json", side_effect=RuntimeError("504")) as get:
                relay.run_prices(today=self.day, hour=9, budget_s=budget)
                first = get.call_args_list[0].kwargs
                self.assertEqual((first["tries"], first["timeout"]), expected)


class HealthOncePerOutage(unittest.TestCase):
    def test_fails_once_per_outage_and_forgets_a_zone_that_is_back(self):
        now = dt.datetime(2027, 1, 1, 1, 30, tzinfo=dt.timezone.utc)
        def zone(last_paris):
            t = int(dt.datetime.fromisoformat(last_paris).replace(tzinfo=PARIS).timestamp())
            return {"enabled": True, "step_min": 15, "points": [[t, 50.0]]}
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(relay, "OUT", d), \
                mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": os.path.join(d, "summary.md")}), \
                mock.patch.object(relay, "load_config", return_value={"price_zones": {"FR": True, "BE": True}}):
            w = lambda z, last: relay.write_json(os.path.join(d, "prices", f"{z}.json"), zone(last))
            relay.write_json(os.path.join(d, "tempo.json"), {"fetched_at": "2027-01-01T01:00:00Z", "days": {}})
            w("FR", "2026-12-29T23:45"); w("BE", "2026-12-31T23:45")
            self.assertEqual(relay.run_health(now), 1)      # FR falls behind: one failure
            self.assertEqual(relay.run_health(now), 0)      # still behind: green, no second mail
            w("BE", "2026-12-29T23:45")
            self.assertEqual(relay.run_health(now), 1)      # a new zone falls: one more
            self.assertEqual(relay.run_health(now), 0)
            w("FR", "2027-01-01T23:45")
            self.assertEqual(relay.run_health(now), 0)      # FR back: forgotten
            self.assertEqual(relay.read_json(os.path.join(d, "health.json"), {})["reported"], ["prices BE"])
            w("FR", "2026-12-29T23:45")
            self.assertEqual(relay.run_health(now), 1)      # FR falls again: a new outage, reported again
            self.assertIn("prices FR", open(os.path.join(d, "summary.md")).read())


class Publish(unittest.TestCase):
    """06/12/2026: a run's push was rejected (« fetch first ») because main had moved during the run."""

    def git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout

    def test_rebases_on_a_moved_main_and_keeps_its_own_data(self):
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "publish.sh")
        with tempfile.TemporaryDirectory() as d:
            origin, a, b = (os.path.join(d, n) for n in ("origin.git", "a", "b"))
            self.git(d, "init", "-q", "--bare", "-b", "main", origin)
            self.git(d, "clone", "-q", origin, a)
            os.makedirs(os.path.join(a, "docs"))
            for name, text in (("docs/tempo.json", "old\n"), ("README.md", "r\n")):
                Path(a, name).write_text(text)
            self.git(a, "add", ".")
            self.git(a, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
            self.git(a, "push", "-q", "origin", "main")
            self.git(d, "clone", "-q", origin, b)
            # run A starts, then run B and a code push land on main before A publishes
            Path(b, "docs/tempo.json").write_text("from B\n")
            Path(b, "README.md").write_text("code change\n")
            subprocess.run([script], cwd=b, check=True, capture_output=True)
            Path(a, "docs/tempo.json").write_text("from A, newer\n")
            out = subprocess.run([script], cwd=a, check=True, capture_output=True, text=True).stdout
            self.assertIn("push rejected", out)
            self.assertIn("published (attempt 2)", out)
            self.git(b, "pull", "-q")
            self.assertEqual(Path(b, "docs/tempo.json").read_text(), "from A, newer\n")
            self.assertEqual(Path(b, "README.md").read_text(), "code change\n")


class Files(unittest.TestCase):
    def test_write_only_on_change(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.json")
            self.assertTrue(relay.write_json(p, {"a": 1, "fetched_at": "1"}))
            self.assertFalse(relay.write_json(p, {"a": 1, "fetched_at": "2"}))
            self.assertTrue(relay.write_json(p, {"a": 2, "fetched_at": "3"}))


if __name__ == "__main__":
    unittest.main()
