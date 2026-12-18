# Bench run: GUI killed mid-recording, and the sensor-to-video offset two ways (about 30 minutes)

Task: Satellite video acquisition #3, to-do item 4. Plan: `docs/plans/2026-12-01-heartbeat-bench-test.md`
(what is checked, and the pass thresholds D1 and D2). Not a patient recording: bench only.

What it produces: one heartbeat log that spans a GUI kill and restart, two video recordings (before and after
the kill) with the LED in view, and one sleeve recording whose ADC channel carries the same heartbeat pulses.

## Before you start (5 min)
- [ ] video_recording_gui on `workstream/satellite-video-acquisition`, `git pull`.
- [ ] Sleeve on `main`, `git pull` (has the heartbeat stop event since pull request 70 was merged on 2026-12-01).
- [ ] Wiring: the heartbeat DAQ line (default `Dev1/port0/line0`) drives the LED **and** the sleeve ADC
      channel, as on the phone-offset rig. Write down the ADC channel: `ch____` (decision D3). Either polarity works: the analysis detects whether the pulse goes up or down on the ADC (`--polarity auto`); note it if you know it.
- [ ] The LED is in view of every camera you record with, not covered by a hand or the sleeve.
- [ ] The **Clock server** chip in the GUI is green, and the phone (Sleeve app) is connected to it
      (click the chip: the details list its address among the clients).
- [ ] Save the clock server status:
      `powershell -ExecutionPolicy Bypass -File <sleeve-clock.ps1> status -Json > D:\bench\clock_status_before.json`

## Run (20 min)
1. [ ] GUI → **Settings…** → **Heartbeat** tab: min `2 s`, max `4 s`, log folder `D:\bench\heartbeat`.
       Press **Start heartbeat** (top action bar); the LED blinks every 2-4 s.
2. [ ] Phone: start the sleeve recording. Note the time: `____`
3. [ ] GUI: detect the cameras, **Start preview**, **● Start recording** (output folder `D:\bench\video_before`, set in **Settings…** → **Recording**).
       Record **5 minutes**.
4. [ ] Kill the GUI: Task Manager → End task on the **GUI's** python.exe (not the heartbeat's).
       Note the time to the second: `____` (this is `--kill-time`).
5. [ ] Wait 30 s: the LED keeps blinking.
6. [ ] Reopen the GUI: click the **Heartbeat** chip; its details say "found running" and the pulse count continues.
       Set the output folder to `D:\bench\video_after` (**Settings…** → **Recording**), **Start preview**, **● Start recording**. Record **5 minutes**.
7. [ ] **■ Stop recording** in the GUI. Phone: stop the sleeve recording.
8. [ ] GUI: **Stop heartbeat**; the status line says "the log ends with a stop record".
9. [ ] `powershell -ExecutionPolicy Bypass -File <sleeve-clock.ps1> status -Json > D:\bench\clock_status_after.json`

## Collect (5 min)
Put everything in one folder, for example `bench_20261202`, and upload it to Box
`SmartSleeve/RawData/temp/bench_20261202/` (Claude fetches it to cortex with box-rclone):
- [ ] `D:\bench\heartbeat\` (the `heartbeat_*.jsonl` and `heartbeat_console_*.txt`)
- [ ] `D:\bench\video_before\` and `D:\bench\video_after\` (every `.avi` and `*_metadata.csv`)
- [ ] the sleeve recording's `.tha` (from the phone, as for the phone offsets)
- [ ] the clock server log of the day: `%USERPROFILE%\.sleeve\sleeve_<date>_*.log`
- [ ] `clock_status_before.json`, `clock_status_after.json`
- [ ] a text file with the ADC channel, the two noted times, which camera is which serial, and anything odd.

## What happens next (Claude, on cortex)
Data goes to `/cdz/pesaranlab/agents/juan/satellite-video-acquisition/<date>-heartbeat-bench/`, never into git.
`scripts/bench_heartbeat_report.py --run-tools` runs the gap check (D1) and the offset comparison (D2) for
both recordings and every camera, then the report is written with the validation-report skill.
