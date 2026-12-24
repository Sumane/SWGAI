# JedAI vision navigation: catch-up (end of 28 Nov 2026)

## Where things stand
- **Goal:** reliable vision-only navigation in Coronet (Corellia). No game geometry at runtime.
- **Current test:** `find_entrance` to the starport's known east entrance at (-47,-4718).
- **Bot position:** last seen around (-119,-4763), on foot, west/south-west of the starport. The Coronet starport is a donut: a big circular ring, with the shuttles docking in the middle.
- **Repo:** `~/dev/SWGAI`, branch `agent/vision-nav`. The local agent (DeepSeek harness + Qwen3.8-27B on llama-server) runs the commands and commits. Claude edits files through the device bridge: stage, commit with expectedMtimeMs, then re-stage and check the md5. Use a fresh outputs folder for each commit.
- **Not yet in git:** the agent's last known commit is 95bfcc2. Claude's later changes (the c2215, c2335 and c2350 batches) are on disk but probably not committed. The agent must run the full test suite and then commit them.

## The design we've settled on: look, then move (Marc)
1. Spin and scan 360°.
2. D* plans a route in what the scan saw.
3. The bot walks at most 8 m (`step_m`), or less if the route ahead (`edge_ahead_m` 4) runs into ground no scan has seen.
4. It stops and scans again. Every bump also means stop and rescan, unless it scanned within 1.5 m of that spot.
5. Only still scans write to the map (`map_while_moving: false`). The walking heading uses the noisy visual turn.

This is implemented as `_look_then_move()` in runner.py (c2350 batch). It **has not had a live run yet.**

## Scan mechanics (runner.py `_scan`, `_scan_once`, `_scan_spin`)
- **The spin:** hold RIGHT for one smooth turn of about 9 s, plus a 4° overshoot. A depth frame is kept every 18°.
- **Headings during the spin** come from the key clock, not the visual turn. The visual turn is noisy: it read 364–402° for a real ~374° turn.
- **Measured turn rate:** a long key hold turns at ~42.9°/s, not 42 (`spin_rate_scale: 1.022`, from 19 loop closures that were all +7° to +9°). Short taps keep 42.
- **Loop closure:** the last frame is matched to the first with `yaw_between`, and the correction is spread across the turn. If the two frames can't be matched, it falls back to key time. A scan is rejected if the fix is over 45°.
- **Fresh map, local** (`fresh_map: local`): a good scan replaces what was seen within its own view (`refresh_radius_m` 15, via `OccupancyGrid.forget_disc`). Walls further back are kept, so it builds up an outline of the ring.
- **Seen walls:** `blocked_mult: 150` makes a vision wall cost 450 a cell, the same as a 300 m detour through unexplored ground (Marc's call). It's still finite, and cells the bot has walked or bumped ignore vision.
- **Compass:** the scan needs a reading from the waypoint arrow first. About 10–40% of scans get skipped for compass reasons: "N sector not ~45°", "no waypoint row matches", "row has no arrow". **This is still open.**
- **Scan time** doesn't count against no-progress.
- **Progress along D*'s route** counts as progress (`no_progress_by_route`), but only for 180 s after the bot last got closer in a straight line (`no_progress_route_max_s`). Without that cap, run 6 wandered a single 35×55 m pocket for 26 minutes.
- **Review aids:** each mapped scan saves `scan_NN.png` in the run folder, and each scan event logs `key_turn_deg`, `visual_turn_deg`, `fix_deg` and `fixed_by`.

## Runs today (all goal (-47,-4718) unless noted)
| Run | Result | What it showed |
|---|---|---|
| 2 | Arrived, but started only 27 m away | Easier than it looked |
| 3 (to Shuttle B, -329.8,-4641.2) | Time limit, closest 220 m | Maps turned to "spokes" from 10–28° heading drift; led to loop closure |
| 4 | Closest 70 m | Spins came up ~25° short (stopped on the visual turn); led to key-clock timing |
| 5 | Closest 46 m | Leg 0 reached the north side of the ring wall; no-progress killed every detour. D* now avoids the walls |
| 6 (22:07) | Trapped after 26 min, closest 51 m | 114 bumps vs 28 scans (ping-pong); led to look-then-move |

## Next steps
1. **Get the agent back up.** See the drive catch-up: llama-server couldn't start because `/mnt/storage` didn't mount.
2. **Send the agent this catch-up**, since its own notes stop around run 5:

```
Catch-up: PC restarted ~22:35-23:15; your
model and the game went down. Run 6
(find_entrance, 22:07) finished before
that: 1 leg, trapped, closest 51 m.
Claude has since changed runner.py,
settings.yaml and test_vision_runner.py
(look-then-move, spin_rate_scale 1.022,
route-progress cap 180 s).
1) Run the full test suite, then commit.
2) python scripts/go.py boot
3) python scripts/find_entrance.py -47 -4718 --stop 4 --max-min 25
Report: legs, end reason, closest distance,
scans by why, stuck count, average scan
time. Stitch each leg's vision_map.png.
4) Read-only, why the PC restarted:
journalctl --list-boots | tail -3
journalctl -b -1 -n 60 --no-pager
last -x | head -8
```

3. **Review the first look-then-move run.** Check the bump count (should drop a lot), how often it scans and why, and the map quality. Also see how find_entrance's ring search interacts with the leash; the ring search might need simplifying or replacing.
4. **Open issues:**
   - Compass skips.
   - The visual heading while walking is noisy. It's no longer used for mapping, but it still steers the bot.
   - Fold the compass into the spin to save about 5 s a scan.
   - The cause of tonight's restart.

## Standing rules
- Never read `~/.config/jedai/` and never handle secrets.
- Never stop llama-server.
- One bot run at a time.
- No irreversible game actions without Marc's OK.
- Target coordinates only from waypoints, travel_ports or world_points.
- No navmesh, .pob or other game geometry at runtime.
- Claude doesn't git commit; the agent does.
- NumLock is autorun: don't touch it.
- Marc reads on his phone: keep reports short, with agent instructions in short code blocks.
