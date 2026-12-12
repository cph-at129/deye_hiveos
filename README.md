# Solar-surplus mining controller (Deye + Hive OS)

Runs GPU miners only on solar energy that would otherwise be thrown away.

A hybrid inverter in Zero Export mode stops producing once the battery is full and the house needs
nothing more. That unused sun is free. Grid electricity is not: mining on it loses money. This
controller starts the miners when the battery is full in daylight and stops them as soon as the
battery is being drained or power is being bought.

One Python file, run by GitHub Actions every 5 minutes. It reads the inverter from Deye Cloud, reads
the real miner state from Hive OS, and sends `miner start` / `miner stop` only where the two disagree.
It keeps no state between runs.

## Control logic

Each run, first matching rule wins:

| # | Condition | Result |
|---|-----------|--------|
| 1 | No telemetry, inverter offline, or data older than 15 minutes | **Stop** |
| 2 | Battery below the stop level (95% October–March, 80% April–September) | **Stop** |
| 3 | Importing more than 300 W from the grid | **Stop** |
| 4 | Battery at 100%, grid import below 100 W, PV above 200 W | **Start** |
| 5 | Anything else | Leave the miners as they are |

Why these rules:

- **Start only at 100%.** A full battery is the one reliable sign that PV is being curtailed. Curtailed
  production itself is not measurable: the inverter only reports what it actually produced.
- **Stop level by season.** Mining between 100% and the stop level uses battery energy. In the dark half
  of the year that energy is needed overnight, so the band is narrow. The month is taken in
  `Europe/Sofia` time. `MINING_STOP_SOC` overrides both seasonal values.
- **Grid-import stop.** Whatever the cause (empty battery, heavy house load, battery charging from the
  grid), buying power while mining is the thing to prevent.
- **PV needed to start.** A battery that was filled from the grid at night can never start the miners.
- **Blind means stop.** A wrong stop costs a few cents of mining. A wrong start costs euros per day.

The miner state comes from Hive OS on every run, not from memory. A rig that rebooted and started
mining by itself is stopped again on the next run. Hive has no running/stopped flag, so a rig counts
as mining when it reports hashrate, **or** has a miner start time, **or** its GPUs draw more than 70 W
each on average. A miner that is starting up or has lost its pool is therefore still seen as running. Offline rigs are skipped, and only workers named in `HIVE_WORKERS`
are ever read or commanded.

After a command the run waits and checks that the rig obeyed (up to 60 s for a stop, 120 s for a start).

## Dry run and live mode

Commands are sent only when the repository variable `MINING_CONTROL` is exactly `live`. With any other
value, or none, the controller does everything except send commands and logs what it would have done.

Every run prints one JSON line:

```json
{"time": "2026-12-12T10:05:31Z", "mode": "dry-run",
 "telemetry": {"soc": 100.0, "grid_w": 25.0, "pv_w": 2140.0, "batt_w": -3.0, "load_w": 2110.0, "age_s": 187, "online": true},
 "stop_soc": 95.0, "target": "on", "reason": "surplus",
 "workers": [{"w": 1, "online": true, "gpus": 6, "gpu_w": 240, "hashing": false, "started": false, "mining": false,
              "action": "miner start (dry run, not sent)"}],
 "status": "ok", "problems": [], "notes": []}
```

Workers appear as `w1`, `w2`, … in `HIVE_WORKERS` order. Logs of a public repository are readable by
anyone, so the script never prints ids, names, URLs, response bodies or exception text.

## When something goes wrong

| Status | Meaning | Run result |
|--------|---------|------------|
| `ok` | Nothing to report | green |
| `degraded` | A problem, but the miners are confirmed in a safe state | green |
| `failed` | The miners may be running and the controller could not confirm or correct it | **red** |

| Problem | Status | What happened |
|---------|--------|---------------|
| `deye_unavailable` | degraded | Deye Cloud did not answer after three tries. Miners are stopped. |
| `deye_stale` | degraded | Inverter offline or data older than 15 minutes. Miners are stopped. |
| `start_unverified` | degraded | A start was sent but the rig is not mining after 120 s. It is retried each run while the start condition holds. |
| `stop_unverified` | failed | A stop was sent but the rig is still mining after 60 s. |
| `command_failed` | failed | Hive OS rejected the command. |
| `hive_error` | failed | Hive OS did not answer or returned something unexpected. |
| `worker_missing` | failed | A worker in `HIVE_WORKERS` was not found in its farm. |
| `config` | failed | `HIVE_WORKERS` empty or malformed, a variable is not a number, or start level not above stop level. |

How you find out:

- **One GitHub issue per incident.** The first run with a problem opens an issue labelled
  `controller-alert` and mentions the repository owner. The first clean run closes it. No issue flood
  during a long outage.
- **Failed runs** are red in the Actions tab. GitHub emails the owner of the token that started them
  (runs started by the backup workflow belong to a bot and notify nobody, which is why the issue exists).
- **Trigger failures.** cron-job.org emails when GitHub rejects its request. The backup workflow fails
  when the primary trigger has produced no successful run for `WATCHDOG_MAX_GAP_MIN` minutes.

## Triggers

GitHub's own scheduler is unreliable for short intervals. Measured on this repository: a 15-minute
cron gave 3 to 25 runs a day instead of 96, with gaps of several hours. So:

- **Primary: cron-job.org**, calling GitHub's `workflow_dispatch` API every 5 minutes. The inverter
  uploads a new measurement about every 5 minutes, so a shorter interval gains nothing.
- **Secondary: `backup.yml`**, GitHub's scheduler twice an hour. It starts the controller, runs the
  watchdog and keeps itself alive.

`monitor.yml` has no schedule, so GitHub's rule that disables scheduled workflows in public
repositories after 60 days without activity does not apply to it. `backup.yml` is scheduled, so it
commits a date marker (`.github/keepalive`) whenever the newest commit is 30 days old. If that ever fails, only the
backup stops; the primary path keeps working.

Runs never overlap: a concurrency group lets one run execute and at most one wait.

## Setup

### 1. Secrets (Settings → Secrets and variables → Actions → Secrets)

| Name | Description |
|------|-------------|
| `APP_ID`, `APP_SECRET` | Deye developer application ([developer.deyecloud.com](https://developer.deyecloud.com/)) |
| `DEYE_EMAIL`, `DEYE_PASSWORD` | Deye Cloud account that owns the plant |
| `DEVICE_SN` | Inverter serial number |
| `HIVEOS_API_TOKEN` | Hive OS personal API token |
| `HIVE_WORKERS` | The rigs to control, as `farm_id:worker_id` pairs separated by commas, e.g. `12345:678901, 12345:678902`. Both numbers are in the Hive OS web address of a worker: `/farms/<farm_id>/workers/<worker_id>`. |

List only rigs that are on the same electrical supply as the inverter. Nothing else is touched.

### 2. Variables (same page → Variables). All optional.

| Name | Default | Meaning |
|------|---------|---------|
| `MINING_CONTROL` | *(dry run)* | Set to `live` to send commands |
| `MINING_START_SOC` | `100` | Start at or above this battery % |
| `MINING_STOP_SOC_WINTER` | `95` | Stop below this %, October–March |
| `MINING_STOP_SOC_SUMMER` | `80` | Stop below this %, April–September |
| `MINING_STOP_SOC` | *(unset)* | If set, replaces both seasonal values |
| `GRID_IMPORT_STOP_W` | `300` | Stop above this grid import |
| `GRID_IMPORT_START_MAX_W` | `100` | Do not start above this grid import |
| `PV_START_MIN_W` | `200` | Do not start below this PV power |
| `MAX_TELEMETRY_AGE_S` | `900` | Older data counts as blind |
| `GPU_MINING_W` | `70` | Average watts per GPU above which a rig counts as mining (seen: 40–48 W stopped, 97–174 W mining) |
| `WATCHDOG_MAX_GAP_MIN` | *(off)* | Backup workflow fails if cron-job.org produced no successful run for this many minutes. Set to `30` once cron-job.org is running. |

### 3. cron-job.org

1. On GitHub: Settings → Developer settings → Personal access tokens → **Fine-grained tokens** →
   Generate. Repository access: *only this repository*. Permissions: **Actions: Read and write**. Nothing else.
2. On [cron-job.org](https://cron-job.org): create a cron job.
   - URL: `https://api.github.com/repos/<owner>/<repo>/actions/workflows/monitor.yml/dispatches`
   - Schedule: every 5 minutes
   - Advanced → Request method: `POST`
   - Advanced → Headers:
     - `Authorization: Bearer <the token>`
     - `Accept: application/vnd.github+json`
     - `X-GitHub-Api-Version: 2022-11-28`
   - Advanced → Request body: `{"ref":"main"}`
   - Notifications: on failure, and when the job is disabled after repeated failures
3. Use "Test run". A success status from GitHub means the run was started; it appears in the Actions tab within seconds.
4. Set the variable `WATCHDOG_MAX_GAP_MIN` to `30`.

The token can start workflows in this repository and nothing more. If you give it an expiry date,
put that date in your calendar: when it expires, cron-job.org starts reporting failures and only the
backup trigger remains.

In GitHub → Settings → Notifications → Actions, tick "Only notify for failed workflows". Otherwise
every completed run started by your token produces a notification.

### 4. Go live

1. Leave `MINING_CONTROL` unset and let it run for a few days. Compare the logged decisions with the
   Deye app.
2. Set `MINING_CONTROL` to `live`.
3. To pause the automation at any time, delete that variable. To stop it completely, disable both workflows.

## Tests

```
pip install requests
python -m unittest -v
```

No network is used. The tests cover the decision table, the seasonal stop level, miner-state
detection, the allow list, dry-run and live reconciliation, failure handling, and that the log line
never contains a secret or an id. They also run on GitHub on every push that changes Python code.

On Windows, `pip install tzdata` is needed to run `deye_monitor.py` itself (not the tests).

## Files

| Path | Purpose |
|------|---------|
| `deye_monitor.py` | The controller |
| `test_deye_monitor.py` | Tests |
| `.github/workflows/monitor.yml` | Runs the controller; opens and closes the alert issue |
| `.github/workflows/backup.yml` | Secondary trigger, watchdog, keepalive |
| `.github/workflows/tests.yml` | Runs the tests on push |
| `docs/research-notes.md` | What was measured on the real inverter and rigs, and why the rules are what they are |
| `docs/idle-power-measurement.md` | How to measure what the rigs draw when stopped |

## Known limits

- Deye Cloud data is up to about 5 minutes old, and the controller runs every 5 minutes, so a reaction
  can take up to about 10 minutes. The battery absorbs the difference.
- An offline rig cannot be commanded. If a rig loses its internet connection while mining, it keeps
  mining until it is back online.
- Rigs stopped with `miner stop` still draw idle power. See `docs/idle-power-measurement.md`.
- If a miner process cannot start at all, the start command is repeated on each run while the start
  condition holds. A miner that started but is not hashing yet (pool down) counts as running and gets
  no further commands.

## Disclaimer

Not affiliated with Deye or Hiveon. Uses their public APIs. Keep safe limits configured on the
inverter and on the rigs themselves.
