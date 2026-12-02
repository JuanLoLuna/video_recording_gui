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
- [ ] No other heartbeat is running. (The GUI has no DAQ switch any more: `SLEEVE_VIDEO_GUI_NI` was removed in commit c45e8ff.)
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
Open the GUI. In **Settings… → Heartbeat** (tab) set: heartbeat.py (the Sleeve path), Python (the one with
nidaqmx), DAQ device `Dev1`, LED line `port0/line0`, lines available `1`, min `2 s`, max `4 s`,
log folder `D:\sync-logs`. Press **Start heartbeat** (top action bar, next to Start recording); then click the **Heartbeat** chip to read the status text.

- [ ] The **Heartbeat** chip turns green and its details read: "running since … (pid …) · line Dev1/port0/line0 · 2-4 s · heartbeat_….jsonl".
- [ ] The LED blinks every 2-4 s. No console window opened.
- [ ] The heartbeat settings fields are greyed out.
- [ ] Screenshot of the Heartbeat chip with its details open.

## 3. Close and kill the GUI (2 min)
- [ ] Close the GUI normally: the LED keeps blinking.
- [ ] Reopen the GUI, then end it in Task Manager (End task on the GUI's python.exe, not the heartbeat's):
      the LED keeps blinking.

## 4. Reopen and stop (2 min)
- [ ] Reopen the GUI: the **Heartbeat** chip is green and its details show "(found running, started by an earlier GUI session)", the
      fields show the same settings and are greyed out, the button says **Stop heartbeat**.
- [ ] Screenshot of the Heartbeat chip with its details open.
- [ ] Press **Stop heartbeat**: the chip goes grey, the status line says
      "the log ends with a stop record", the LED stops.
- [ ] The log's last record is `stop` with `"reason": "stop_event"`.
- [ ] `%USERPROFILE%\.sleeve\heartbeat_state.json` is gone.

## 5. Refusals (2 min)
- [ ] Start a heartbeat by hand in a terminal (step 1 command), then press **Start heartbeat** in the GUI:
      the chip turns red and its details show "exited with code 3 (another heartbeat is already running)". Stop the hand-started
      one with `python heartbeat.py --stop`.
- [ ] Set LED line to `port9/line9` and press Start: red, "exited with code 2 (the DAQ line could not be
      opened …)" with the console tail. Set it back to `port0/line0`.

## Send back
The two screenshots, the last two lines of the jsonl from step 4, and anything that did not match (with the
red text, if any). Logs stay on the laptop / cortex, not in git.

---

# Part 2: heartbeat and clock server status (about 10 minutes)

(Wording: the old "heartbeat strip" and "clock server strip" are now the details of the **Heartbeat** and **Clock server** chips: click a chip to see them.)

Task: Satellite video acquisition #3, to-do item 2 ("The GUI shows the heartbeat's status (pulses sent, last
pulse, errors) and the clock server's status (server.exe, via sleeve-clock.ps1 status -Json), and after a GUI
restart it reattaches to a running heartbeat instead of starting a second one"). Code: commit 921acdf and later.

Do it when no recording is running: step 2 stops the clock server, which disconnects the phones and the
camera computer for a minute.

## Before you start
- [ ] video_recording_gui: `git pull` on `workstream/satellite-video-acquisition`.
- [ ] Sleeve stays on `subtask/satellite-video-acquisition-3-s1` (it includes `zoom-scrape\sleeve-clock.ps1`).
- [ ] Find the `sleeve-clock.ps1` that sits next to the `build\server.exe` that actually runs (the one the
      desktop shortcuts "Sleeve clock - …" point to). The GUI must use that one.

## 1. Clock server details (3 min)
Open the GUI. In **Settings… → Heartbeat**, set **sleeve-clock.ps1** to that file. Click the **Clock server** chip and press **Refresh** in its details (it also refreshes by itself every 30 s).
- [ ] Green: "Clock server: up since … (pid …) · N clients (…) · task Running".
- [ ] In a terminal, `powershell -ExecutionPolicy Bypass -File <that path> status` shows the same pid and clients.
- [ ] Hovering the clock server text shows the server's log file and its last lines.
- [ ] No console window flashes at Refresh, and the window does not freeze.
- [ ] Screenshot of both chips with their details open.

## 2. Clock server down and up again (2 min)
- [ ] Desktop shortcut **Sleeve clock - Stop**, then **Refresh**: the chip turns red, "Clock server: NOT running".
- [ ] Desktop shortcut **Sleeve clock - Start**, wait 10 s, **Refresh**: green again.

## 3. Pulses in the Heartbeat details (3 min)
Start the heartbeat from the GUI (2 s / 4 s as in part 1) and wait about a minute.
- [ ] The Heartbeat details end with "· N pulses · last X s ago"; X goes back to 0 at each LED blink.
- [ ] N matches the log: `(Select-String '"rec":"pulse"' <newest heartbeat_*.jsonl>).Count`
      (it may be 1 ahead or behind if a pulse comes while you look).
- [ ] Close and reopen the GUI: the Heartbeat details say "found running" and N continues (not back to 0).

## 4. Errors shown in the Heartbeat details (2 min)
- [ ] With the GUI's heartbeat still running, start one by hand in a terminal: it exits with code 3 (nothing
      changes in the GUI). Stop the GUI's heartbeat, start one by hand, then press **Start heartbeat**: the
      Heartbeat chip turns red (its details open by themselves when no other chip is open) and show the error **with the last console lines inside the details**; the status line under the action bar has one line ending "(details in the heartbeat strip)" (that is the app's own wording; it means the Heartbeat details). Stop the hand-started one with
      `python heartbeat.py --stop`.
- [ ] Start from the GUI again, then end the heartbeat's python.exe in Task Manager: within a few seconds the
      Heartbeat chip turns red, "the heartbeat (pid …) is no longer running; it was not stopped from this window".

## Send back
The screenshot from step 1, N from the Heartbeat details and from the log in step 3, and anything that did not match.
