# Laptop check: heartbeat started and stopped from the GUI (about 10 minutes)

Task: Satellite video acquisition #3, to-do item 1 ("The GUI starts and stops heartbeat.py as a separate
process with the DAQ device, lines, LED line and pulse interval chosen in the GUI, and the chosen settings
appear in the heartbeat log's header").

What this checks on Windows, which cortex cannot: the heartbeat starts detached with no window, survives the
GUI being closed or killed, a reopened GUI finds it, and Stop ends it cleanly through the named event
`Local\SleeveHeartbeatStop` (the log's last record is `stop` with reason `stop_event`).

## Before you start
- [ ] video_recording_gui: `git pull` on `workstream/satellite-video-acquisition` (commit d621189 or later).
- [ ] Sleeve: `git fetch` then `git switch subtask/satellite-video-acquisition-3-s1`
      (pull request https://github.com/cajigaslab/Sleeve/pull/70, not merged yet).
- [ ] No other heartbeat is running, and the GUI is not started with `SLEEVE_VIDEO_GUI_NI=1`.
- [ ] The LED is wired to the DAQ line you will use (default `Dev1/port0/line0`).
- [ ] Know which Python has `nidaqmx` (it runs heartbeat.py).

## 1. The heartbeat on its own (2 min)
In terminal A (from `Sleeve\sync-service`):

    python heartbeat.py --line Dev1/port0/line0 --min-interval 2 --max-interval 4 --out D:\sync-logs

In terminal B:

    python heartbeat.py --line Dev1/port0/line0 --min-interval 2 --max-interval 4 --out D:\sync-logs
    echo $LASTEXITCODE

- [ ] B prints "another heartbeat is already running" and the exit code is **3**; no new log file in `D:\sync-logs`.

    python heartbeat.py --stop
    echo $LASTEXITCODE

- [ ] B prints "stop requested", exit code **0**; terminal A ends within about a second.
- [ ] The last line of A's `heartbeat_*.jsonl` is a `stop` record with `"reason": "stop_event"`.
- [ ] `python heartbeat.py --stop` again prints "no heartbeat is running", exit code **1**.

## 2. Start from the GUI (2 min)
Open the GUI. In **Setup & options → Heartbeat** set: heartbeat.py (the Sleeve path), Python (the one with
nidaqmx), DAQ device `Dev1`, LED line `port0/line0`, lines available `1`, min `2 s`, max `4 s`,
log folder `D:\sync-logs`. Press **Start heartbeat** (top strip, under the power status).

- [ ] The strip turns green: "running since … (pid …) · line Dev1/port0/line0 · 2-4 s · heartbeat_….jsonl".
- [ ] The LED blinks every 2-4 s. No console window opened.
- [ ] The heartbeat settings fields are greyed out.
- [ ] Screenshot of the strip.

## 3. Close and kill the GUI (2 min)
- [ ] Close the GUI normally: the LED keeps blinking.
- [ ] Reopen the GUI, then end it in Task Manager (End task on the GUI's python.exe, not the heartbeat's):
      the LED keeps blinking.

## 4. Reopen and stop (2 min)
- [ ] Reopen the GUI: the strip is green with "(found running, started by an earlier GUI session)", the
      fields show the same settings and are greyed out, the button says **Stop heartbeat**.
- [ ] Screenshot of the strip.
- [ ] Press **Stop heartbeat**: the strip goes grey, the status line says
      "the log ends with a stop record", the LED stops.
- [ ] The log's last record is `stop` with `"reason": "stop_event"`.
- [ ] `%USERPROFILE%\.sleeve\heartbeat_state.json` is gone.

## 5. Refusals (2 min)
- [ ] Start a heartbeat by hand in a terminal (step 1 command), then press **Start heartbeat** in the GUI:
      the strip turns red, "exited with code 3 (another heartbeat is already running)". Stop the hand-started
      one with `python heartbeat.py --stop`.
- [ ] Set LED line to `port9/line9` and press Start: red, "exited with code 2 (the DAQ line could not be
      opened …)" with the console tail. Set it back to `port0/line0`.

## Send back
The two screenshots, the last two lines of the jsonl from step 4, and anything that did not match (with the
red text, if any). Logs stay on the laptop / cortex, not in git.
