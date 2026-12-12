"""Solar-surplus mining controller: Deye Cloud telemetry -> Hive OS `miner start` / `miner stop`.

Stateless: every run reads the inverter and the real miner state, decides, and corrects
only the workers that differ. Nothing is sent unless MINING_CONTROL=live. See README.md.

Log rule (public repository): never print response bodies, URLs, ids or exception text.
"""
import hashlib
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timezone

import requests

DEYE_BASE = "https://eu1-developer.deyecloud.com/v1.0"
HIVE_BASE = "https://api2.hiveos.farm/api/v2"
LOCAL_TZ = "Europe/Sofia"

# Deye /device/latest keys, verified on this inverter. Grid: positive = import. Battery: negative = charging.
TELEMETRY_KEYS = {
    "soc": "BMSSOC",
    "grid_w": "TotalGridPower",
    "pv_w": "TotalSolarPower",
    "batt_w": "BatteryPower",
    "load_w": "TotalConsumptionPower",
}

# Problems that mean "miners may be drawing power and the controller cannot confirm otherwise".
# These fail the run. Every other problem leaves the run green but flagged "degraded".
UNSAFE = {"config", "hive_error", "worker_missing", "command_failed", "stop_unverified"}


class ApiError(Exception):
    """Carries a short, log-safe reason (no URL, no body)."""


def parse_workers(raw):
    """'farm_id:worker_id, farm_id:worker_id' -> [(farm_id, worker_id), ...]. Only these are ever touched."""
    pairs = []
    for part in re.split(r"[\s,;]+", (raw or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+):(\d+)", part)
        if not m:
            raise ValueError("HIVE_WORKERS must be farm_id:worker_id pairs")
        pairs.append((int(m.group(1)), int(m.group(2))))
    return pairs


def load_config(env=None):
    env = os.environ if env is None else env

    def text(name, default=""):
        return (env.get(name) or "").strip() or default

    def num(name, default):
        raw = text(name)
        if not raw:
            return default
        try:
            return float(raw)
        except ValueError:
            raise ValueError(f"{name} is not a number") from None

    return {
        "live": text("MINING_CONTROL").lower() == "live",
        "workers": parse_workers(text("HIVE_WORKERS")),
        "start_soc": num("MINING_START_SOC", 100),
        "stop_soc": num("MINING_STOP_SOC", None),  # set to override the seasonal pair below
        "stop_soc_winter": num("MINING_STOP_SOC_WINTER", 95),  # October-March
        "stop_soc_summer": num("MINING_STOP_SOC_SUMMER", 80),  # April-September
        "grid_stop_w": num("GRID_IMPORT_STOP_W", 300),
        "grid_start_max_w": num("GRID_IMPORT_START_MAX_W", 100),
        "pv_start_min_w": num("PV_START_MIN_W", 200),
        "max_age_s": num("MAX_TELEMETRY_AGE_S", 900),
        "gpu_mining_w": num("GPU_MINING_W", 70),  # average watts per GPU above which a rig counts as mining
        "hive_token": text("HIVEOS_API_TOKEN"),
        "app_id": text("APP_ID"),
        "app_secret": text("APP_SECRET"),
        "deye_email": text("DEYE_EMAIL"),
        "deye_password": text("DEYE_PASSWORD"),
        "device_sn": text("DEVICE_SN"),
    }


def stop_soc(month, cfg):
    """Stop level for a calendar month (1-12) in local time."""
    if cfg["stop_soc"] is not None:
        return cfg["stop_soc"]
    return cfg["stop_soc_summer"] if 4 <= month <= 9 else cfg["stop_soc_winter"]


def decide(t, stop, cfg):
    """Telemetry (or None) -> ('on' | 'off' | 'keep', reason). Pure; first matching rule wins."""
    if t is None:
        return "off", "no_telemetry"  # blind: a wrong OFF costs cents, a wrong ON costs euros
    if not t["online"] or not -300 <= t["age_s"] <= cfg["max_age_s"]:
        return "off", "stale_telemetry"
    if t["soc"] < stop:
        return "off", "soc_below_stop"
    if t["grid_w"] > cfg["grid_stop_w"]:
        return "off", "grid_import"
    if t["soc"] >= cfg["start_soc"] and t["grid_w"] < cfg["grid_start_max_w"] and t["pv_w"] > cfg["pv_start_min_w"]:
        return "on", "surplus"  # full battery, not importing, daylight: PV is being curtailed
    return "keep", "hold"


def worker_state(w, gpu_mining_w):
    """Hive worker object (or None if not found) -> what the controller needs to know.

    Hive has no running/stopped flag. Seen on the real rigs: a running miner has hashrate entries and
    stats.miner_start_time, at 97-174 W per GPU; a stopped one has neither, at 40-48 W per GPU.
    Any one signal counts as mining, so a miner that is initialising or has lost its pool (no hashrate,
    little power, but started) is still seen as running, and so are loaded GPUs Hive reports nothing for.
    """
    if w is None:
        return {"found": False, "online": False, "mining": False}
    stats = w.get("stats") or {}
    gpus = w.get("gpu_stats") or []
    gpu_w = sum((g.get("power") or 0) for g in gpus)
    rates = (w.get("miners_summary") or {}).get("hashrates") or []
    hashing = any((h.get("hash") or 0) > 0 for h in rates)
    started = stats.get("miner_start_time") is not None
    return {
        "found": True,
        "online": bool(stats.get("online")),
        "gpus": len(gpus),
        "gpu_w": gpu_w,
        "hashing": hashing,
        "started": started,
        "mining": hashing or started or (bool(gpus) and gpu_w > gpu_mining_w * len(gpus)),
    }


def _call(session, method, url, what, tries=3, **kw):
    """HTTP with retries on network errors and 5xx/429. Returns parsed JSON or raises a log-safe ApiError."""
    err = "no attempt"
    for attempt in range(tries):
        if attempt:
            time.sleep(3)
        try:
            r = session.request(method, url, timeout=30, **kw)
            if r.status_code < 300:
                return r.json()
            err = f"HTTP {r.status_code}"
            if r.status_code < 500 and r.status_code != 429:
                break
        except (requests.RequestException, ValueError) as e:
            err = type(e).__name__
    raise ApiError(f"{what}: {err}")


def parse_telemetry(data, now):
    try:
        if not data.get("success"):
            raise ApiError(f"deye latest: refused (code {data.get('code')})")
        dev = data["deviceDataList"][0]
        values = {d["key"]: d["value"] for d in dev["dataList"]}
        t = {name: float(values[key]) for name, key in TELEMETRY_KEYS.items()}
        t["age_s"] = round(now - float(dev["collectionTime"]))
        t["online"] = dev.get("deviceState") == 1
        return t
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise ApiError("deye latest: unexpected data") from None


def deye_telemetry(cfg, session, now):
    token = _call(
        session, "POST", f"{DEYE_BASE}/account/token?appId={cfg['app_id']}", "deye token",
        json={
            "appSecret": cfg["app_secret"],
            "email": cfg["deye_email"],
            "password": hashlib.sha256(cfg["deye_password"].encode("utf-8")).hexdigest(),
        },
    )
    if not isinstance(token, dict) or not token.get("success") or not token.get("accessToken"):
        raise ApiError("deye token: refused")
    data = _call(
        session, "POST", f"{DEYE_BASE}/device/latest", "deye latest",
        headers={"Authorization": f"Bearer {token['accessToken']}"},
        json={"deviceList": [cfg["device_sn"]]},
    )
    return parse_telemetry(data, now)


def _hive_headers(cfg):
    """Hive accepts either a raw personal API token or a full Bearer value."""
    token = cfg["hive_token"]
    auth = token if token.lower().startswith("bearer ") else f"Bearer {token}"
    return {"Accept": "application/json", "Authorization": auth}


def hive_states(cfg, session):
    """State of each allow-listed worker, in HIVE_WORKERS order."""
    farms = {}
    for farm_id in dict.fromkeys(f for f, _ in cfg["workers"]):
        payload = _call(session, "GET", f"{HIVE_BASE}/farms/{farm_id}/workers", "hive workers",
                        headers=_hive_headers(cfg))
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ApiError("hive workers: unexpected data")
        farms[farm_id] = {w.get("id"): w for w in rows}
    return [worker_state(farms[f].get(w), cfg["gpu_mining_w"]) for f, w in cfg["workers"]]


def hive_command(cfg, session, farm_id, worker_id, cmd):
    """Same shell command as on the rig. No retry: the next run reconciles again."""
    _call(session, "POST", f"{HIVE_BASE}/farms/{farm_id}/workers/{worker_id}/command", "hive command",
          tries=1, headers=_hive_headers(cfg), json={"command": "exec", "data": {"cmd": cmd}})


def run(cfg, session, now, month, sleep=time.sleep):
    """One control cycle. Returns the log record; record['status'] is ok | degraded | failed."""
    problems, notes = [], []

    try:
        t = deye_telemetry(cfg, session, now)
    except ApiError as e:
        t = None
        problems.append("deye_unavailable")
        notes.append(str(e))

    stop = stop_soc(month, cfg)
    target, reason = decide(t, stop, cfg)
    if reason == "stale_telemetry":
        problems.append("deye_stale")
    if cfg["start_soc"] <= stop:
        problems.append("config")
        notes.append("MINING_START_SOC must be above the stop level")
    if not cfg["workers"]:
        problems.append("config")
        notes.append("HIVE_WORKERS is empty: no worker is controlled")

    states = []
    try:
        states = hive_states(cfg, session)
    except ApiError as e:
        problems.append("hive_error")
        notes.append(str(e))
    if any(not s["found"] for s in states):
        problems.append("worker_missing")

    # Reconcile: act only on online workers whose real state differs from the target.
    want = {"on": True, "off": False}.get(target)
    todo = [i for i, s in enumerate(states) if want is not None and s["online"] and s["mining"] != want]
    cmd = "miner start" if want else "miner stop"
    for i in todo:
        states[i]["action"] = cmd if cfg["live"] else f"{cmd} (dry run, not sent)"

    if todo and cfg["live"]:
        sent = []
        for i in todo:
            try:
                hive_command(cfg, session, *cfg["workers"][i], cmd)
                sent.append(i)
            except ApiError as e:
                problems.append("command_failed")
                notes.append(str(e))
        # Confirm the rigs obeyed: stats arrive every ~10 s. Stop: up to 60 s. Start: up to 120 s.
        pending = sent
        try:
            for _ in range(8 if want else 4):
                if not pending:
                    break
                sleep(15)
                fresh = hive_states(cfg, session)
                pending = [i for i in pending if fresh[i]["mining"] != want]
        except ApiError as e:
            problems.append("hive_error")
            notes.append(str(e))
        for i in sent:
            states[i]["confirmed"] = i not in pending
        if pending:
            problems.append("start_unverified" if want else "stop_unverified")

    problems = list(dict.fromkeys(problems))
    status = "failed" if UNSAFE & set(problems) else "degraded" if problems else "ok"
    return {
        "time": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": "live" if cfg["live"] else "dry-run",
        "telemetry": t,
        "stop_soc": stop,
        "target": target,
        "reason": reason,
        "workers": [{"w": n, **{k: v for k, v in s.items() if k != "found" or not v}}
                    for n, s in enumerate(states, 1)],
        "status": status,
        "problems": problems,
        "notes": notes,
    }


def main():
    try:
        cfg = load_config()
    except ValueError as e:  # messages from load_config name the variable only, never its value
        rec = {"status": "failed", "problems": ["config"], "notes": [str(e)]}
    else:
        from zoneinfo import ZoneInfo

        month = datetime.now(ZoneInfo(LOCAL_TZ)).month
        rec = run(cfg, requests.Session(), time.time(), month)
    print(json.dumps(rec))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"status={rec['status']}\nproblems={' '.join(rec['problems'])}\n")
    return 1 if rec["status"] == "failed" else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # exception text can contain request URLs: print the type and code locations only
        print(f"ERROR: unexpected {type(e).__name__}")
        traceback.print_tb(e.__traceback__)
        sys.exit(1)
