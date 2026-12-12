"""Tests for deye_monitor.py. No network: HTTP goes to a fake session. Run: python -m unittest -v"""
import json
import unittest
from unittest import mock

import deye_monitor as m

NOW = 1_800_000_000
SECRETS = {
    "APP_ID": "appid-SECRET",
    "APP_SECRET": "appsecret-SECRET",
    "DEYE_EMAIL": "owner-SECRET@example.com",
    "DEYE_PASSWORD": "password-SECRET",
    "DEVICE_SN": "SN-SECRET",
    "HIVEOS_API_TOKEN": "hivetoken-SECRET",
}
# Farm 11 holds allow-listed workers 101 and 102 plus a stranger (199). Farm 22 holds 201.
WORKERS = "11:101, 11:102, 22:201"


def cfg(**env):
    return m.load_config({**SECRETS, "HIVE_WORKERS": WORKERS, **env})


def telemetry(soc=100, grid=20, pv=3000, age=120, online=True):
    return {"soc": soc, "grid_w": grid, "pv_w": pv, "batt_w": 0, "load_w": pv + grid, "age_s": age, "online": online}


def deye_latest(soc=100, grid=20, pv=3000, age=120):
    values = {"BMSSOC": soc, "TotalGridPower": grid, "TotalSolarPower": pv, "BatteryPower": 0,
              "TotalConsumptionPower": pv + grid, "SomethingElse": "abc"}
    return {"success": True, "deviceDataList": [{
        "deviceState": 1, "collectionTime": NOW - age,
        "dataList": [{"key": k, "value": str(v), "unit": ""} for k, v in values.items()]}]}


def rig(worker_id, mining=True, online=True, gpus=6):
    """A Hive worker object, shaped like the real API response (values seen on the real rigs)."""
    w = {"id": worker_id, "name": f"rigname-SECRET-{worker_id}", "stats": {"online": online},
         "gpu_stats": [{"power": 130 if mining else 48} for _ in range(gpus)],  # 48 W: highest idle seen
         "miners_summary": {"hashrates": [{"miner": "srbminer", "hash": 4.5e11}]} if mining else None}
    if mining:
        w["stats"]["miner_start_time"] = NOW - 3600
    return w


class Response:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    """Deye + Hive stand-in. A commanded rig obeys unless its id is in `deaf`."""

    def __init__(self, latest=None, rigs=None, deye_status=200, hive_status=200, deaf=()):
        self.latest = deye_latest() if latest is None else latest
        self.rigs = rigs if rigs is not None else {11: [rig(101), rig(102), rig(199)], 22: [rig(201)]}
        self.deye_status, self.hive_status, self.deaf = deye_status, hive_status, set(deaf)
        self.commands, self.reads = [], []

    def request(self, method, url, timeout=None, headers=None, json=None):
        if "/account/token" in url:
            return Response(self.deye_status, {"success": True, "accessToken": "deyetoken-SECRET"})
        if url.endswith("/device/latest"):
            return Response(self.deye_status, self.latest)
        farm_id = int(url.split("/farms/")[1].split("/")[0])
        if url.endswith("/workers") and method == "GET":
            self.reads.append(farm_id)
            return Response(self.hive_status, {"data": self.rigs.get(farm_id, [])})
        if url.endswith("/command") and method == "POST":
            worker_id = int(url.split("/workers/")[1].split("/")[0])
            self.commands.append((farm_id, worker_id, json["data"]["cmd"]))
            if worker_id not in self.deaf:
                self.rigs[farm_id] = [rig(worker_id, mining=json["data"]["cmd"] == "miner start")
                                      if w["id"] == worker_id else w for w in self.rigs[farm_id]]
            return Response(200, {"commands": [{"id": 1}]})
        raise AssertionError(f"unexpected request {method} {url}")


def run(session, month=12, **env):
    with mock.patch.object(m.time, "sleep"):  # retry back-off
        return m.run(cfg(**env), session, NOW, month, sleep=lambda s: None)


class DecideTest(unittest.TestCase):
    def check(self, expected, stop=95, **kw):
        self.assertEqual(m.decide(telemetry(**kw), stop, cfg())[0], expected, kw)

    def test_rules(self):
        self.check("on")  # full, no import, daylight
        self.check("keep", soc=99)  # inside the band: never starts below 100
        self.check("keep", soc=95)  # stop is strict "<"
        self.check("off", soc=94)
        self.check("keep", soc=85, stop=80)
        self.check("off", soc=79, stop=80)
        self.check("off", grid=301)  # buying power, even with a full battery
        self.check("keep", grid=300)
        self.check("keep", grid=150)  # importing a little: do not start, do not stop
        self.check("keep", pv=200)  # no daylight: a grid-charged battery cannot start miners
        self.check("keep", pv=0, soc=100)
        self.check("off", soc=50, grid=1330, pv=0)  # night grid charge

    def test_blind_means_off(self):
        self.assertEqual(m.decide(None, 95, cfg()), ("off", "no_telemetry"))
        self.check("off", age=901)
        self.check("on", age=900)
        self.check("off", age=-301)  # timestamp from the future: not trustworthy
        self.check("off", online=False)

    def test_thresholds_are_configurable(self):
        c = cfg(MINING_START_SOC="98", GRID_IMPORT_STOP_W="500", PV_START_MIN_W="1000", MAX_TELEMETRY_AGE_S="400")
        self.assertEqual(m.decide(telemetry(soc=98, pv=1500), 95, c)[0], "on")
        self.assertEqual(m.decide(telemetry(soc=98, pv=900), 95, c)[0], "keep")
        self.assertEqual(m.decide(telemetry(grid=450), 95, c)[0], "keep")
        self.assertEqual(m.decide(telemetry(age=500), 95, c)[0], "off")


class ConfigTest(unittest.TestCase):
    def test_seasonal_stop_level(self):
        c = cfg()
        self.assertEqual([m.stop_soc(mo, c) for mo in range(1, 13)],
                         [95, 95, 95, 80, 80, 80, 80, 80, 80, 95, 95, 95])
        c = cfg(MINING_STOP_SOC_WINTER="97", MINING_STOP_SOC_SUMMER="70")
        self.assertEqual((m.stop_soc(1, c), m.stop_soc(7, c)), (97, 70))
        c = cfg(MINING_STOP_SOC="90")  # explicit override wins all year
        self.assertEqual((m.stop_soc(1, c), m.stop_soc(7, c)), (90, 90))

    def test_defaults_and_empty_github_variables(self):
        c = cfg(MINING_START_SOC="", MINING_STOP_SOC="", MINING_CONTROL="")
        self.assertEqual((c["start_soc"], c["stop_soc"], c["live"]), (100, None, False))
        self.assertFalse(cfg(MINING_CONTROL="yes")["live"])  # only the exact word enables commands
        self.assertTrue(cfg(MINING_CONTROL=" Live ")["live"])

    def test_worker_allow_list(self):
        self.assertEqual(m.parse_workers("11:101, 22:201\n33:301"), [(11, 101), (22, 201), (33, 301)])
        self.assertEqual(m.parse_workers(""), [])
        for bad in ("101", "11:101,x", "11:", "11:101:5"):
            with self.assertRaises(ValueError) as e:
                m.parse_workers(bad)
            self.assertNotIn(bad, str(e.exception))  # the secret value is never echoed

    def test_bad_number_names_the_variable_only(self):
        with self.assertRaises(ValueError) as e:
            cfg(GRID_IMPORT_STOP_W="lots")
        self.assertEqual(str(e.exception), "GRID_IMPORT_STOP_W is not a number")


class WorkerStateTest(unittest.TestCase):
    def state(self, w):
        return m.worker_state(w, 70)

    def test_running_and_stopped(self):
        self.assertTrue(self.state(rig(1))["mining"])
        self.assertFalse(self.state(rig(1, mining=False))["mining"])  # idle GPUs, no hashrate, not started

    def test_starting_up_or_pool_lost_still_counts_as_mining(self):
        w = rig(1)
        w["miners_summary"] = {"hashrates": [{"hash": 0}]}  # no shares yet
        w["gpu_stats"] = [{"power": 45}] * 6  # GPUs not loaded yet
        self.assertTrue(self.state(w)["mining"])  # miner_start_time alone is enough
        w["miners_summary"] = None
        self.assertTrue(self.state(w)["mining"])

    def test_loaded_gpus_without_any_hive_miner_signal_count_as_mining(self):
        w = rig(1)
        w["miners_summary"] = None
        del w["stats"]["miner_start_time"]
        self.assertTrue(self.state(w)["mining"])  # 130 W per GPU
        w["gpu_stats"] = [{"power": 70}] * 6  # threshold is strict ">"
        self.assertFalse(self.state(w)["mining"])

    def test_hashrate_without_power_sensors(self):
        w = rig(1)
        del w["stats"]["miner_start_time"]
        w["gpu_stats"] = [{"power": None}, {}]
        self.assertTrue(self.state(w)["mining"])
        w["gpu_stats"], w["miners_summary"] = None, None
        self.assertFalse(self.state(w)["mining"])

    def test_missing_or_sparse_worker(self):
        self.assertEqual(self.state(None), {"found": False, "online": False, "mining": False})
        self.assertEqual(self.state({"id": 1, "stats": None})["online"], False)


class TelemetryTest(unittest.TestCase):
    def test_parse(self):
        t = m.parse_telemetry(deye_latest(soc=97, grid=-15, pv=2500, age=306), NOW)
        self.assertEqual((t["soc"], t["grid_w"], t["pv_w"], t["age_s"], t["online"]), (97, -15, 2500, 306, True))

    def test_anything_unexpected_is_an_error_not_a_guess(self):
        missing_key = deye_latest()
        missing_key["deviceDataList"][0]["dataList"].pop(0)
        for bad in ({}, {"success": False, "code": "2101019"}, {"success": True, "deviceDataList": []},
                    missing_key, None, []):
            with self.assertRaises(m.ApiError):
                m.parse_telemetry(bad, NOW)


class RunTest(unittest.TestCase):
    def test_dry_run_is_the_default_and_sends_nothing(self):
        s = FakeSession(latest=deye_latest(soc=50, grid=2000, pv=0))
        rec = run(s)
        self.assertEqual((rec["mode"], rec["target"], rec["status"]), ("dry-run", "off", "ok"))
        self.assertEqual(s.commands, [])
        self.assertTrue(all("not sent" in w["action"] for w in rec["workers"]))

    def test_live_stop_touches_only_listed_online_mining_workers(self):
        rigs = {11: [rig(101), rig(102, mining=False), rig(199)], 22: [rig(201, online=False)]}
        s = FakeSession(latest=deye_latest(soc=90), rigs=rigs)
        rec = run(s, MINING_CONTROL="live")
        self.assertEqual(s.commands, [(11, 101, "miner stop")])  # not 102 (stopped), 199 (stranger), 201 (offline)
        self.assertEqual((rec["target"], rec["reason"], rec["status"]), ("off", "soc_below_stop", "ok"))
        self.assertTrue(rec["workers"][0]["confirmed"])

    def test_live_start(self):
        rigs = {11: [rig(101, mining=False), rig(102), rig(199, mining=False)], 22: [rig(201, mining=False)]}
        s = FakeSession(rigs=rigs)
        rec = run(s, MINING_CONTROL="live")
        self.assertEqual(s.commands, [(11, 101, "miner start"), (22, 201, "miner start")])
        self.assertEqual((rec["target"], rec["status"]), ("on", "ok"))

    def test_no_repeat_commands_when_state_already_matches(self):
        s = FakeSession()  # surplus, everything already mining
        self.assertEqual(run(s, MINING_CONTROL="live")["status"], "ok")
        s2 = FakeSession(latest=deye_latest(soc=97))  # inside the band: hold whatever is running
        rec = run(s2, MINING_CONTROL="live")
        self.assertEqual((rec["target"], s.commands, s2.commands), ("keep", [], []))

    def test_rebooted_rig_is_stopped_again(self):
        # After a reboot Hive starts the miner by itself. No stored state: the next run just corrects it.
        s = FakeSession(latest=deye_latest(soc=60, pv=0))
        run(s, MINING_CONTROL="live")
        s.rigs[11][0] = rig(101)
        s.commands.clear()
        run(s, MINING_CONTROL="live")
        self.assertEqual(s.commands, [(11, 101, "miner stop")])

    def test_summer_month_uses_lower_stop_level(self):
        s = FakeSession(latest=deye_latest(soc=90, pv=0))
        self.assertEqual(run(s, month=7)["target"], "keep")
        self.assertEqual(run(s, month=12)["target"], "off")

    def test_deye_down_stops_miners_and_is_degraded_not_failed(self):
        s = FakeSession(deye_status=503)
        rec = run(s, MINING_CONTROL="live")
        self.assertEqual(len(s.commands), 3)
        self.assertEqual((rec["target"], rec["status"], rec["problems"]), ("off", "degraded", ["deye_unavailable"]))

    def test_stale_telemetry_stops_miners(self):
        rec = run(FakeSession(latest=deye_latest(age=1200)), MINING_CONTROL="live")
        self.assertEqual((rec["target"], rec["status"], rec["problems"]), ("off", "degraded", ["deye_stale"]))

    def test_rig_that_ignores_stop_fails_the_run(self):
        s = FakeSession(latest=deye_latest(soc=50), deaf={102})
        rec = run(s, MINING_CONTROL="live")
        self.assertEqual((rec["status"], rec["problems"]), ("failed", ["stop_unverified"]))
        self.assertEqual([w.get("confirmed") for w in rec["workers"]], [True, False, True])

    def test_rig_that_does_not_start_is_only_degraded(self):
        rigs = {11: [rig(101, mining=False), rig(102)], 22: [rig(201)]}
        rec = run(FakeSession(rigs=rigs, deaf={101}), MINING_CONTROL="live")
        self.assertEqual((rec["status"], rec["problems"]), ("degraded", ["start_unverified"]))

    def test_hive_down_fails_the_run(self):
        s = FakeSession(hive_status=500)
        rec = run(s, MINING_CONTROL="live")
        self.assertEqual((rec["status"], rec["problems"], s.commands), ("failed", ["hive_error"], []))

    def test_listed_worker_not_found_fails_the_run(self):
        rec = run(FakeSession(rigs={11: [rig(101)], 22: [rig(201)]}))
        self.assertEqual((rec["status"], rec["problems"]), ("failed", ["worker_missing"]))

    def test_empty_allow_list_controls_nothing(self):
        s = FakeSession(latest=deye_latest(soc=50))
        rec = run(s, MINING_CONTROL="live", HIVE_WORKERS="")
        self.assertEqual((rec["status"], rec["problems"], s.commands, s.reads), ("failed", ["config"], [], []))

    def test_only_listed_farms_are_read(self):
        s = FakeSession()
        run(s, HIVE_WORKERS="22:201")
        self.assertEqual(s.reads, [22])

    def test_log_record_contains_no_secrets_or_ids(self):
        for s in (FakeSession(), FakeSession(deye_status=401), FakeSession(hive_status=403),
                  FakeSession(latest={"success": False, "msg": "token-SECRET"})):
            line = json.dumps(run(s, MINING_CONTROL="live"))
            for needle in ("SECRET", "101", "102", "201", "example.com", "http"):
                self.assertNotIn(needle, line)


if __name__ == "__main__":
    unittest.main()
