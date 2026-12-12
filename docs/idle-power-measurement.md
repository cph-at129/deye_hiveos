# Measuring idle power of the rigs

`miner stop` stops hashing but leaves the rig running. What it still draws at the wall is unknown:
history shows the load without mining at 0.5–0.6 kW whether the rigs were idle or absent, so the idle
share is somewhere between 0 and about 350 W. Hive's GPU sensors suggest about 190 W for 11 idle
GPUs, before motherboards, fans and power-supply losses.

It matters in the dark months. At 300 W, idle rigs use about 7 kWh a day, most of it bought. If the
measured figure is above roughly 150 W, powering the rigs off overnight is worth setting up.

**This procedure stops and powers off real rigs. Agree on a time first; nothing here runs by itself.**

## Method A: plug-in energy meter

If someone is on site: put a plug-in meter on each rig's supply, read it while mining and again two
minutes after `miner stop`. This is the most accurate method and needs no shutdown.

## Method B: three steps on the inverter's load reading

Works remotely for steps 1 and 2. Step 3 needs someone who can press the power buttons afterwards.

**When:** at night, at least an hour after sunset, with nothing else switching on and off (no
heating, boilers, guests). At night the inverter reports the load directly, without PV in the way.

**What to read:** the load power. The rigs are on one phase (L3), which carries almost nothing else,
so `Load L3` in the Deye app's device page is the cleanest reading. Total load works too. The
controller's own log has total load as `load_w` every 5 minutes, together with each rig's GPU power.

The inverter uploads one reading about every 5 minutes, so hold each step for **20 minutes** and use
the last three readings of the step.

| Step | Action | Hold | Record |
|------|--------|------|--------|
| 1 | Rigs mining | 20 min | Load `P1` |
| 2 | `miner stop` on every rig (Hive OS → worker → Miner actions → Stop) | 20 min | Load `P2` |
| 3 | Shut the rigs down (Hive OS → worker → Power actions → Shutdown) | 20 min | Load `P3` |
| 4 | Power the rigs on again by hand. Leave the miners stopped unless the controller starts them. | | |

Results:

- Mining adds `P1 − P2` (expected about 1.5 kW).
- **Idle power of the stopped rigs = `P2 − P3`.**
- `P3` is the base load of that phase.

During steps 2 and 3 also note what the controller log shows for each rig (`hashing`, `gpu_w`,
`started`, `mining`). That answers the open question of what Hive reports for a stopped miner.

If the three readings within a step differ by more than about 50 W, something else was switching:
repeat that step.

**While the controller is live:** set the variable `MINING_CONTROL` to anything other than `live` for
the duration, or the controller may correct the rigs in the middle of a step. At night it only ever
stops them, so in practice it matters only for step 1.

## Using the result

| Idle power | Suggestion |
|------------|------------|
| Below about 100 W | Leave as is |
| 100–150 W | Borderline; decide after a winter month of real data |
| Above about 150 W | Test overnight power-off on one rig. Hive's `sreboot wakealarm <seconds>` shuts a rig down and wakes it by the motherboard clock, but only if the BIOS supports RTC wake. A rig that does not wake needs someone on site. |
