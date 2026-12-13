"""TEMPORARY read-only probe of the Tuya smart socket. Remove when the investigation is complete.

Sends GET requests only: it cannot switch the socket or change its countdown.
The repository is public: results go to files that the workflow encrypts. The log gets
endpoint names, success flags and Tuya error codes, nothing else.

usage: python tools/tuya_probe.py OUT_DIR [power]
"""
import hashlib
import hmac
import json
import os
import sys
import time

import requests

HOSTS = {"central-eu": "https://openapi.tuyaeu.com", "western-eu": "https://openapi-weaz.tuyaeu.com"}
AID, SECRET, DEV = (os.environ.get(k, "").strip() for k in ("TUYA_ACCESS_ID", "TUYA_ACCESS_SECRET", "TUYA_DEVICE_ID"))
HIDE = {"local_key", "ip", "uid", "owner_id", "lat", "lon", "uuid", "sn", "name", "access_token", "refresh_token"}
EMPTY = hashlib.sha256(b"").hexdigest()

out_dir = sys.argv[1]
os.makedirs(out_dir, exist_ok=True)
report = open(os.path.join(out_dir, "report.txt"), "w", encoding="utf-8")


def scrub(o):
    if isinstance(o, dict):
        return {k: ("<hidden>" if k in HIDE else scrub(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [scrub(x) for x in o]
    if isinstance(o, str) and DEV and DEV in o:
        return o.replace(DEV, "<DEV>")
    return o


def rep(*a):
    print(*a, file=report, flush=True)


def get(host, path, token="", **query):
    """Signed GET. Returns the parsed body (dict) or {'success': False, 'code': 'http/exception'}."""
    url = path + ("?" + "&".join(f"{k}={query[k]}" for k in sorted(query)) if query else "")
    t = str(int(time.time() * 1000))
    sign = hmac.new(SECRET.encode(), f"{AID}{token}{t}GET\n{EMPTY}\n\n{url}".encode(), hashlib.sha256).hexdigest().upper()
    headers = {"client_id": AID, "t": t, "sign_method": "HMAC-SHA256", "sign": sign}
    if token:
        headers["access_token"] = token
    try:
        r = requests.get(host + url, headers=headers, timeout=30)
        d = r.json()
        return d if isinstance(d, dict) else {"success": False, "code": f"http{r.status_code}"}
    except Exception as e:  # message may contain the URL (device id): keep the type only
        return {"success": False, "code": type(e).__name__}


def call(label, host, path, token, **query):
    d = get(host, path, token, **query)
    ok = bool(d.get("success"))
    print(f"{label}: {'ok' if ok else 'fail code=' + str(d.get('code'))}", flush=True)
    rep(f"\n== {label}  GET {path.replace(DEV, '<DEV>')} {json.dumps(query)}\n"
        f"{json.dumps(scrub(d), ensure_ascii=False, indent=1)[:20000]}")
    return d


def logs(label, host, token, start, end, max_pages, **query):
    rows, key = [], ""
    for page in range(max_pages):
        q = dict(query, start_time=start, end_time=end, size=100)
        if key:
            q["start_row_key"] = key
        d = get(host, f"/v1.0/devices/{DEV}/logs", token, **q)
        res = d.get("result") or {}
        if not d.get("success"):
            print(f"{label}: fail code={d.get('code')}", flush=True)
            rep(f"\n== {label}: {json.dumps(scrub(d))}")
            break
        rows += res.get("logs") or []
        key = res.get("next_row_key") or ""
        if not res.get("has_next") or not key:
            break
    print(f"{label}: {len(rows)} rows", flush=True)
    with open(os.path.join(out_dir, f"logs_{label}.json"), "w", encoding="utf-8") as f:
        json.dump(scrub(rows), f)
    return rows


def main():
    if not (AID and SECRET and DEV):
        print("config: missing TUYA secret", flush=True)
        return 1
    host = token = None
    for name, h in HOSTS.items():
        d = get(h, "/v1.0/token", grant_type=1)
        res = d.get("result") or {}
        print(f"token {name}: {'ok' if d.get('success') else 'fail code=' + str(d.get('code'))}", flush=True)
        rep(f"token {name}: success={d.get('success')} code={d.get('code')} msg={d.get('msg')} expire_time={res.get('expire_time')}")
        if d.get("success"):
            dev = call(f"device {name}", h, f"/v1.0/devices/{DEV}", res["access_token"])
            if dev.get("success") and not host:
                host, token = h, res["access_token"]
    if not host:
        return 1

    base = f"/v1.0/devices/{DEV}"
    if sys.argv[2:] == ["power"]:  # older cur_power rows only: 7 days back up to PROBE_END_MS
        end = int(os.environ.get("PROBE_END_MS") or time.time() * 1000)
        logs("power", host, token, int((time.time() - 7 * 86400) * 1000), end, 90, type=7, codes="cur_power")
        return 0
    status = call("status", host, base + "/status", token)
    codes = [s.get("code", "") for s in status.get("result") or []]
    call("specifications", host, base + "/specifications", token)
    call("functions", host, base + "/functions", token)
    call("shadow", host, f"/v2.0/cloud/thing/{DEV}/shadow/properties", token)
    call("model", host, f"/v2.0/cloud/thing/{DEV}/model", token)
    call("timers", host, base + "/timers", token)
    call("stat-types", host, base + "/all-statistic-type", token)

    now = time.time()
    day = lambda back: time.strftime("%Y%m%d", time.gmtime(now - back * 86400))
    for code in [c for c in codes if "ele" in c] or ["add_ele"]:
        call(f"stat-total {code}", host, base + "/statistics/total", token, code=code)
        call(f"stat-days {code}", host, base + "/statistics/days", token, code=code, start_day=day(40), end_day=day(0))
        call(f"stat-months {code}", host, base + "/statistics/months", token, code=code,
             start_month=day(365)[:6], end_month=day(0)[:6])

    end, start = int(now * 1000), int((now - 7 * 86400) * 1000)
    control = [c for c in codes if c.startswith(("switch", "countdown", "relay"))]
    meter = [c for c in codes if c.startswith("cur_") or "ele" in c]
    if control:
        logs("control", host, token, start, end, 30, type=7, codes=",".join(control))
    if meter:
        logs("meter", host, token, start, end, 20, type=7, codes=",".join(meter))
    logs("events", host, token, start, end, 10, type="1,2,3,4,5,6,8,9,10")
    call("report-logs-v2", host, f"/v2.0/cloud/thing/{DEV}/report-logs", token,
         codes=",".join(control + meter) or "switch_1", start_time=start, end_time=end, size=20)

    # Freshness: 20 samples, 30 s apart. Server time `t` against each property's own report time.
    samples = []
    for _ in range(20):
        d = get(host, f"/v2.0/cloud/thing/{DEV}/shadow/properties", token)
        s = get(host, base + "/status", token)
        samples.append({"local": time.time(), "shadow_t": d.get("t"),
                        "props": [{k: p.get(k) for k in ("code", "value", "time")}
                                  for p in (d.get("result") or {}).get("properties", [])],
                        "status": s.get("result"), "ok": [d.get("success"), s.get("success")],
                        "codes": [d.get("code"), s.get("code")]})
        time.sleep(30)
    with open(os.path.join(out_dir, "samples.json"), "w", encoding="utf-8") as f:
        json.dump(scrub(samples), f)
    print(f"samples: {len(samples)}", flush=True)
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as e:
        print(f"probe crashed: {type(e).__name__}", flush=True)
        rep(f"crash: {type(e).__name__}")
        code = 1
    sys.exit(code)
