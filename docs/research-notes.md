# Research notes

What was checked before the controller was rewritten in December 2026, and what the control rules
rest on. Identifiers, names, location and billing details are left out on purpose: this repository is
public.

The installation: a 16 kW three-phase Deye hybrid inverter in **Zero Export To CT** mode (Solar Sell
off, Load First), about 17 kWp of PV, a 280 Ah lithium battery (about 14 kWh, about 11 kWh usable
between the 22% floor and 100%), and GPU rigs adding about 1.5 kW when mining.

"Verified" below means observed on this installation through live read-only API calls or its own
recorded data. Everything else is marked.

## 1. Why the old controller failed

- It stopped miners only when the battery fell below a stop level that had been set *below* the
  inverter's own discharge floor. The inverter never lets the battery go that low, so the stop
  condition could not occur. The miners ran around the clock on grid power for over two months.
- It remembered the miner state in a file and acted only when its own intention changed. A rig that
  rebooted and resumed mining was never corrected.
- It exited successfully on every error, so nothing ever looked wrong.
- GitHub's scheduler ran a 15-minute cron 22–25 times a day in summer and 3–5 times a day in autumn
  (96 expected), with a median gap of 4.7 hours. After 60 days without a commit GitHub disabled the
  workflow altogether.

Each rule in the new controller answers one of these: stop on grid import, read the real miner state
every run, fail visibly, and use an external trigger.

## 2. Deye Cloud developer API (verified)

Base URL `https://eu1-developer.deyecloud.com/v1.0`. Token from `POST /account/token?appId=…`.

`POST /device/latest` returns 107 measure points for this inverter. The controller uses:

| Meaning | Key | Sign / unit |
|---------|-----|-------------|
| Battery state of charge | `BMSSOC` | % |
| Grid power | `TotalGridPower` | W, **positive = import** |
| PV power | `TotalSolarPower` | W |
| Battery power | `BatteryPower` | W, **negative = charging** |
| Load | `TotalConsumptionPower` | W |
| Measurement time | `collectionTime` on the device entry | epoch seconds |
| Device state | `deviceState` on the device entry | 1 = online |

Other useful keys: per-phase load `LoadPhasePowerA/B/C`, CT readings `ExternalCT1..3Power`, per-string
`DCPowerPV1..4`, daily counters `DailyActiveProduction`, `DailyConsumption`, `DailyEnergyPurchased`,
`DailyGridFeedIn`, `DailyChargingEnergy`, `DailyDischargingEnergy`.

**Freshness.** Sampled every 30 s for 20 minutes: a new frame every 306–307 s, visible about 30 s
after it was collected. Data age therefore cycles between about 30 s and 310 s. The controller treats
data older than 900 s as blind: that is two uploads missed in a row.

**History.**

- `POST /device/history` with `granularity: 1` returns the 5-minute frames of one day. Retention is
  about 90 days.
- `POST /station/history` with `granularity: 2` returns daily values. At least 12 months are kept.
- Contrary to the published spec, `endAt` is required (`2101006 endAt can't be empty`) and a request
  with more than about 5 measure points is rejected (`2101007 list too long`). Four points per call worked.

**Configuration (read only).** `/config/tou`, `/config/battery` and `/config/system` return the Time of
Use table, battery limits and work mode. `POST /strategy/dynamicControl/read` asks the inverter itself
for its stored settings; the answer is fetched from `…/readResult`. The cloud view and the inverter's
own answer agreed.

**Cannot be measured: curtailed PV.** In Zero Export with a full battery the reported PV power equals
load plus losses. No field reports what the panels could have produced. A full battery with near-zero
battery and grid power is the only sign of curtailment, which is why the controller starts at 100%.

Not verified: rate limits (documentation mentions about 60 requests a minute and 100,000 calls a
month; the controller uses about 17,000 a month at a 5-minute interval, including one token request
per run).

## 3. Hive OS API v2 (verified)

Base URL `https://api2.hiveos.farm/api/v2`. The API is available on paid farms.

`GET /farms/{farm}/workers` returns, per worker:

| Field | Mining | Stopped |
|-------|--------|---------|
| `stats.online` | true | true |
| `miners_summary.hashrates[].hash` | above zero | no hashrate reported |
| `stats.miner_start_time` | set | absent |
| `gpu_stats[].power` | 97–174 W per GPU | 40–48 W per GPU with the current overclock (locked core clocks); 12–21 W per GPU in older hourly metric history |

- There is **no explicit running/stopped field**. The controller treats any one of these as mining:
  hashrate above zero, a miner start time, or average GPU power above 70 W. `gpu_stats[].power` is a
  software sensor reading of the GPU alone, not wall power.
- The first dry run found the rigs stopped and corrected the original 40 W threshold: one rig idled at
  48 W per GPU and would have been taken for mining.
- `POST /farms/{farm}/workers/{worker}/command` with `{"command":"exec","data":{"cmd":"miner stop"}}`
  is the command path the previous controller used for 263 real transitions.
- **`miner stop` does not survive a reboot.** Seen live: both rigs rebooted and resumed mining on their
  own about 10 minutes later. From the Hive client source: boot always runs `miner start` unless the
  rig is in maintenance mode.
- From the client source, not observed here: `miner start` on a running miner does nothing and
  succeeds; `miner stop` on a stopped miner reports a failure message in Hive; a rig that loses the API
  for 25 hours stops its miner and starts it again when it reconnects; the hashrate watchdog does not
  reboot a rig whose miner was stopped on purpose.
- `GET /farms/{farm}/workers/{worker}/metrics` keeps hourly history for months.
- Farm schedules exist (`/farms/{farm}/schedules`) but target tags, may require a flight sheet, and
  their reliability was not tested. They are not used.

Still to observe on the real rigs: the same fields during miner start-up and during a pool outage,
and how quickly they change after a command. The dry-run log prints `hashing`, `started` and `gpu_w`
separately for that reason.

## 4. The nightly grid charge

Recorded data showed the battery charging from the grid every night at 01:00 to exactly 50%, then
releasing to 40% at 05:00 and to 22% at 07:00, for at least 90 nights, while the settings showed grid
charging disabled. The inverter's stored Time of Use boundaries are 01:00, 05:00, 07:00, 13:00, 17:00
and 23:00, matching the steps exactly. The charge stopped the night after the table was changed. It
was the Time of Use table, not the battery management system.

The controller does not depend on this being off. Starting needs a full battery, no import **and**
daylight PV, so a battery charged from the grid cannot start the miners, and any import above 300 W
stops them.

## 5. Backtest

Ninety days of 5-minute frames (mid-September to mid-December) replayed against candidate rules, with
a simple battery model (14.3 kWh, 22% floor, 95% efficiency, 1,525 W mining load).

| Policy | Mining hours | Grid import |
|--------|-------------:|------------:|
| What actually happened (mining around the clock for most of the period) | about 1,900 | 3,658 kWh |
| Never mine | 0 | 1,762 kWh |
| Start 100% / stop 95% | 186 | 1,783 kWh |
| Start 100% / stop 80% | 237 | 1,852 kWh |

- Stopping at 95% costs 21 kWh more than never mining; stopping at 80% costs 90 kWh more for 51 extra
  mining hours. In autumn that trade loses, hence 95% for October–March.
- First 11 days of December: no mining hours under any policy. PV never filled the battery.

**Limits of this backtest.** Recorded PV is treated as all the PV there was. Because curtailed
production is invisible, real mining hours will be higher and real imports lower than shown: with the
miners running all day, the battery still sat at 100% for 5–7 hours on sunny October days. The
comparison is therefore biased against the 80% level, and it contains no summer data at all. The
summer stop level of 80% is a starting value to be reviewed against logged data.

## 6. Design choices and what was rejected

| Option | Decision |
|--------|----------|
| Start at 100% / stop at a fixed level, battery state only | Not enough: none of the failures in section 1 would have been caught |
| The same plus import, daylight and stale-data guards, reconciled against Hive | **Implemented** |
| Estimating surplus from PV power | Not possible: curtailed PV is not reported |
| Staged start of single rigs | The battery band already matches load to surplus |
| Weather-forecast stop level | A few kWh a month at best |
| Local Modbus polling | Faster data, but new hardware and software on site |
| Hive farm schedule as a nightly stop | Unverified delivery, tag-only targeting, undone by any reboot |
| Powering rigs off at night instead of `miner stop` | Open: depends on measured idle power (see `idle-power-measurement.md`) |
| Private repository | No keepalive or log-privacy concerns, but 288 runs a day would exceed the free Actions minutes |

**Keepalive.** GitHub disables scheduled workflows in public repositories after 60 days without
repository activity, per workflow. GitHub does not define "activity". This repository's history is
the evidence that commits pushed by the workflow itself count: daily bot commits that changed a file
kept the schedule alive for five months, and it was disabled 60.6 days after the last one. So the
backup workflow commits a small file change once a month, not an empty commit. Calling the "enable
workflow" API instead is reported both to work and not to work, and the best-known keepalive action
has been taken down by GitHub. The controller workflow has no schedule and is outside the rule
altogether, so a failed keepalive costs only the backup trigger.

**GitHub facts checked against the official documentation.** `workflow_dispatch` started with the
built-in token does create a run (needs `actions: write`). With `cancel-in-progress: false` a running
run is never cancelled; a newer queued run replaces an older queued one. Configuration variables are
printed unmasked in logs, and logs of a public repository are readable by any signed-in user, so only
thresholds live in variables. Fine-grained tokens need *Actions: write* for the dispatch endpoint and
may be created without expiry. The dispatch endpoint answers 204 under API version `2022-11-28`.

## 7. Mining revenue

The unMineable API has no per-worker reward history and at most 24 hours of hashrate history, so the
revenue of one group of rigs inside a shared account cannot be read out. The exact way is a separate
payout address for those rigs. Until then the decision does not need the figure: mining on purchased
power pays only if it earns more than the electricity price per kWh, and mining on curtailed solar
power is profit at any positive revenue.
