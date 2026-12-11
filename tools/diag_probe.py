"""TEMPORARY Phase 1 read-only diagnostics. Remove when the investigation is complete.

Sends only read requests: Deye token + query endpoints, Hive OS GET endpoints.
Never calls Deye /order/* or any Hive command endpoint.
The repository is public: results go to files that the workflow encrypts.
Nothing but mode names and counts is printed to the log.

usage: python tools/diag_probe.py OUT_DIR MODE [MODE ...]
  deye      station list, measure points, latest, config (tou/battery/system), alerts
  liveread  ask the inverter to report its stored TOU / grid-charge settings (read order)
  hive      farm, workers, schedules, recent messages, metrics retention
  daily     daily energy per month for the last 12 months
  fresh     sample /device/latest every 30 s for 20 min (collectionTime lag)
  history   5-minute frames per day for DIAG_START..DIAG_END (YYYY-MM-DD)
"""
import json
import os
import sys
import time
import traceback
from datetime import date, datetime, timedelta, timezone

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import deye_monitor as dm  # noqa: E402  (reuse production auth helpers)

out_dir, *modes = sys.argv[1:]
os.makedirs(out_dir, exist_ok=True)
SN = dm.DEVICE_SN or ""
PII = {"name", "ownerName", "contactPhone", "locationAddress", "locationLat", "locationLng", "password",
       "ip_addresses", "remote_address", "lan_config", "mirror_url", "repo_urls", "email", "login"}
report = open(os.path.join(out_dir, "report.txt"), "a", encoding="utf-8")


def scrub(o):
    if isinstance(o, dict):
        return {k: ("<hidden>" if k in PII else scrub(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [scrub(x) for x in o]
    if isinstance(o, str) and SN and SN in o:
        return o.replace(SN, "<SN>")
    return o


def rep(*a):
    print(*a, file=report, flush=True)


def save(name, obj):
    with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
        json.dump(scrub(obj), f, ensure_ascii=False)


def show(title, obj):
    rep(f"\n== {title}\n{json.dumps(scrub(obj), ensure_ascii=False, indent=1)}")


def deye(token, path, body):
    r = requests.post(f"{dm.REGION_URL}{path}", json=body, timeout=60,
                      headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        d = r.json()
    except ValueError:
        d = {"http": r.status_code}
    if not d.get("success"):
        rep(f"!! {path}: http={r.status_code} code={d.get('code')} msg={d.get('msg')}")
    return d


def latest(token):
    d = deye(token, "/device/latest", {"deviceList": [SN]})
    dev = (d.get("deviceDataList") or [{}])[0]
    return dev, {x.get("key"): (x.get("value"), x.get("unit")) for x in dev.get("dataList", [])}


def age_seconds(ct):
    try:
        return round(time.time() - float(ct))
    except (TypeError, ValueError):
        return None


def stations(token):
    return deye(token, "/station/list", {"page": 1, "size": 20})


def mode_deye(token):
    st = stations(token)
    show("station/list", st)
    show("device/measurePoints", deye(token, "/device/measurePoints", {"deviceSn": SN}))
    dev, vals = latest(token)
    ct = dev.get("collectionTime")
    rep(f"\n== device/latest: deviceState={dev.get('deviceState')} collectionTime={ct!r} "
        f"age_s={age_seconds(ct)} now_utc={datetime.now(timezone.utc).isoformat()} keys={len(vals)}")
    for k in sorted(vals, key=str):
        rep(f"  {k} = {vals[k][0]} {vals[k][1] or ''}")
    for p in ("tou", "battery", "system"):
        show(f"config/{p}", deye(token, f"/config/{p}", {"deviceSn": SN}))
    now = int(time.time())
    alerts = []
    for i in range(3):  # 3 x 30 days
        a = deye(token, "/device/alertList", {"deviceSn": SN, "startTimestamp": now - (i + 1) * 30 * 86400,
                                              "endTimestamp": now - i * 30 * 86400, "page": 1, "size": 100})
        alerts += a.get("alertList") or []
    show(f"alerts last 90 days ({len(alerts)})", alerts)
    for s in st.get("stationList") or []:
        show("station/latest", deye(token, "/station/latest", {"stationId": s.get("id")}))


def mode_liveread(token):
    r = deye(token, "/strategy/dynamicControl/read", {"deviceSn": SN})
    show("dynamicControl/read", r)
    res = {}
    for _ in range(12):
        time.sleep(5)
        res = deye(token, "/strategy/dynamicControl/readResult", {"orderId": r.get("orderId")})
        if res.get("timeUseSettingItems") or res.get("workMode"):
            break
    show("dynamicControl/readResult", res)


def mode_daily(token):
    today = date.today()
    for s in stations(token).get("stationList") or []:
        sid = s.get("id")
        show("station monthly", deye(token, "/station/history", {
            "stationId": sid, "granularity": 3, "startAt": f"{today.year - 1}-{today.month % 12 + 1:02d}",
            "endAt": f"{today.year}-{today.month:02d}"}))
        end = today
        for _ in range(12):
            start = end - timedelta(days=30)
            d = deye(token, "/station/history", {"stationId": sid, "granularity": 2,
                                                 "startAt": str(start), "endAt": str(end)})
            save(f"daily_{start}_{end}.json", d.get("stationDataItems") or [])
            end = start - timedelta(days=1)
            time.sleep(1)


def mode_fresh(token):
    rows = []
    end = time.time() + 20 * 60
    while time.time() < end:
        dev, v = latest(token)
        ct = dev.get("collectionTime")
        rows.append([datetime.now(timezone.utc).strftime("%H:%M:%S"), ct, age_seconds(ct), dev.get("deviceState")]
                    + [(v.get(k) or [None])[0] for k in ("BMSSOC", "SOC", "TotalGridPower", "BatteryPower",
                                                         "TotalSolarPower", "TotalConsumptionPower")])
        time.sleep(30)
    save("freshness.json", rows)


def mode_history(token):
    mp = deye(token, "/device/measurePoints", {"deviceSn": SN}).get("measurePoints") or []
    base = {"SOC", "BMSSOC", "BatteryPower", "TotalGridPower", "TotalSolarPower", "TotalDCInputPower",
            "TotalConsumptionPower", "UPSLoadPower", "BatteryVoltage", "BatteryCurrent",
            "DCVoltagePV1", "DCVoltagePV2", "DCPowerPV1", "DCPowerPV2", "DailyActiveProduction",
            "DailyEnergyPurchased", "DailyChargingEnergy", "DailyDischargingEnergy", "DailyConsumption"}
    want = [k for k in mp if k in base or "BMS" in k or "Limit" in k]
    rep("history measure points:", want)
    hist = os.path.join(out_dir, "hist")
    os.makedirs(hist, exist_ok=True)
    d, last = date.fromisoformat(os.environ["DIAG_START"]), date.fromisoformat(os.environ["DIAG_END"])
    n = 0
    shift = 0  # API rejects an empty endAt; find out once whether it wants the same day or the next
    while d <= last:
        frames = []
        for shift in ([shift] if n else [0, 1]):
            r = deye(token, "/device/history", {"deviceSn": SN, "granularity": 1, "startAt": str(d),
                                                "endAt": str(d + timedelta(days=shift)), "measurePoints": want})
            frames = r.get("dataList") or []
            if frames:
                break
        n += bool(frames)
        with open(os.path.join(hist, f"{d}.json"), "w", encoding="utf-8") as f:
            json.dump(frames, f)
        time.sleep(1.5)
        d += timedelta(days=1)
    print(f"history: {n} days with data")


def mode_hive(_token=None):
    s = requests.Session()
    s.headers.update({"Accept": "application/json", **dm._hive_auth_headers()})

    def get(path, **params):
        r = s.get(f"{dm.HIVEOS_API_BASE}{path}", params=params, timeout=120)
        if r.status_code != 200:
            rep(f"!! GET {path.split('/')[-1]} http={r.status_code}")
            return {}
        return r.json()

    for n, fid in enumerate(dm._parse_farm_ids()):
        farm = get(f"/farms/{fid}")
        show(f"farm #{n}", {k: v for k, v in farm.items() if k not in ("owner", "payer", "user", "personal_settings")})
        ws = get(f"/farms/{fid}/workers").get("data") or []
        save(f"hive_workers_{n}.json", ws)
        print(f"hive farm #{n}: {len(ws)} workers")
        for w in ws:
            keep = {k: w.get(k) for k in ("id", "active", "units_count", "stats", "miners_summary", "miners_stats",
                                          "watchdog", "options", "hardware_power_draw", "psu_efficiency",
                                          "gpu_summary", "tag_ids", "versions")}
            keep["worker_name"] = w.get("name")
            keep["gpu_power_sum_w"] = sum((g.get("power") or 0) for g in (w.get("gpu_stats") or []))
            keep["gpu_power_each_w"] = [g.get("power") for g in (w.get("gpu_stats") or [])]
            keep["gpu_models"] = [g.get("model") or g.get("short_name") for g in (w.get("gpu_info") or [])]
            show("worker", keep)
            wid = w.get("id")
            msgs = get(f"/farms/{fid}/workers/{wid}/messages", per_page=15).get("data") or []
            show("last messages", [{k: m.get(k) for k in ("time", "type", "title", "cmd_id", "command",
                                                          "command_result")} for m in msgs])
            for d0 in (str(date.today() - timedelta(days=1)), "2026-11-05", "2026-09-20", "2026-06-15"):
                m = get(f"/farms/{fid}/workers/{wid}/metrics", date=d0, period="1d", interval="5m")
                save(f"hive_metrics_{n}_{wid}_{d0}.json", m)
        show("schedules", get(f"/farms/{fid}/schedules"))


MODES = {"deye": mode_deye, "liveread": mode_liveread, "hive": mode_hive, "daily": mode_daily,
         "fresh": mode_fresh, "history": mode_history}
token = None
failed = False
for m in modes:
    try:
        if m != "hive" and token is None:
            token = dm.get_deye_token()
            if not token:
                raise RuntimeError("no Deye token")
        MODES[m](token)
        print(f"{m}: done")
    except Exception as e:  # keep details out of the public log
        failed = True
        rep(f"!! mode {m} failed:\n{traceback.format_exc()}")
        print(f"{m}: FAILED ({type(e).__name__})")
sys.exit(1 if failed else 0)
