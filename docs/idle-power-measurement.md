# Measuring idle power of the rigs

`miner stop` stops hashing but leaves the rig running. What it still draws at the wall has not been
measured properly yet, but the first readings point to a large figure:

- With the miners stopped, Hive's GPU sensors read 40–48 W per GPU: **about 480 W for the 11 GPUs**,
  before motherboards, fans and power-supply losses. Older metric history shows 12–21 W per GPU when
  stopped, so the current overclock profile (locked core clocks) probably keeps the cards from idling down.
- The property load was about 2.0 kW at night with the miners running and about 0.7 kW the next
  morning with them stopped.
- History shows a load of 0.5–0.6 kW whenever the miners were not hashing. Most of that may be the
  idle rigs rather than the house.

So the idle draw is probably around 0.5 kW, but it has to be measured against a period with the rigs
powered off.

It matters in the dark months. At 500 W, idle rigs use 12 kWh a day, and in weeks without enough sun
to fill the battery all of it is bought. If the measured figure is above roughly 150 W, powering the
rigs off when no sun is expected is worth more than any tuning of the controller.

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
| Above about 150 W | First check whether a different overclock profile lets the GPUs idle down (compare `gpu_w` in the controller log before and after). Then test overnight power-off on one rig. Hive's `sreboot wakealarm <seconds>` shuts a rig down and wakes it by the motherboard clock, but only if the BIOS supports RTC wake. A rig that does not wake needs someone on site. |
