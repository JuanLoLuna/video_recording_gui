# Laptop test: one full recording from the new main window (about 45 minutes)

Task: Satellite video acquisition #4, to-do item 4 ("Hardware test on the acquisition laptop, in a report: a full
recording with both cameras, the satellite stream and the heartbeat, run from the new interface").
Code: `workstream/satellite-video-acquisition`, commit 61dc91e or later (new main window: commits 7eede0c, 22661c8,
61dc91e). Bench test only: no patient, no subject data.

What this checks that cortex cannot: the new window on the real Windows screen and fonts, with the real FLIR cameras,
microphone, DAQ heartbeat, clock server and the satellite stream, in one recording long enough to roll video segments.
The satellite keeps its own window ("Satellite cameras"); it is started and stopped there, as before.

## Before you start (5 min)
- [ ] video_recording_gui: `git pull` on `workstream/satellite-video-acquisition`; `git log -1` shows 61dc91e or later.
- [ ] Both FLIR cameras plugged in (Firefly #23227865, Blackfly S #26134271), the microphone, the DAQ with the LED
      wired to the heartbeat line, the IR light on and charged.
- [ ] The satellite computer is on and cabled; its "Satellite camera computer" window shows both cameras green
      (satellite/README.md, section on the camera computer window).
- [ ] The clock server (server.exe) is running (desktop shortcut "Sleeve clock - Start" if not).
- [ ] Note the free space on the output drive (Explorer) to compare with the Disk chip.

## 1. First look (3 min)
Start the recorder the usual way.
- [ ] The window title reads **SmartSleeve Recorder**. The whole window fits the screen with no scroll bar:
      status chips at the top, the button row under them, the activity labels at the bottom.
- [ ] Chips present: Cameras, Microphone, Heartbeat, Clock server, Disk, Power, 3D pose. Power is green on AC.
- [ ] The **Disk** chip's free space matches Explorer (within a few GB).
- [ ] Nothing is cut off or overlapping (text in the chips, the buttons, the bottom bar).
- [ ] **Screenshot 1**: the idle window, whole screen.

## 2. Settings window (5 min)
Press **Settings…** (top right).
- [ ] Four tabs: Recording, Audio, Heartbeat, Power. The Heartbeat tab still holds the settings you used in Task #3.
- [ ] Recording tab: set **Segment length** to **300 s** (so this test rolls segments every 5 minutes), **Planned
      hours** to **1**, leave **Cameras** empty. Choose the usual output folder with **Browse…**.
- [ ] Close the recorder and open it again: the four values are still there (saved in
      `%USERPROFILE%\.sleeve\video_gui_settings.json`).
- [ ] Audio tab: choose the microphone, tick "Hear live mic in headphones" as usual.
- [ ] If any of these fields is greyed with "set by environment variable …", write down which: an environment variable
      on this laptop overrides it.
- [ ] **Screenshot 2**: the Recording tab.

## 3. Cameras, image and calibration (7 min)
- [ ] **Detect cameras**: the Cameras chip shows 2 cameras, one picture per camera, each caption names the camera once.
- [ ] **Start preview**: both pictures live; the Cameras chip green with the frame rate.
- [ ] **Adjust image**: the panel opens on the right, next to the pictures. Pick each camera in turn; the sliders
      change that camera's picture. **Auto setup cameras** works as before (board A at its spot if a camera has no
      stored reference). Close the panel with ✕.
- [ ] **Calibrate…** (top right) opens the Calibration window; close it. Click the **3D pose** chip: its details show
      the same status as before the redesign ("ready" if the setup is valid).
- [ ] **Screenshot 3**: previewing with the Adjust image panel open.

## 4. Heartbeat (3 min)
- [ ] **Start heartbeat** (button row): the Heartbeat chip turns green; the LED blinks every 8-12 s (default interval).
- [ ] Click the Heartbeat chip: "running since … · N pulses · last X s ago". Click the **Clock server** chip: green, the
      phones / camera computer listed as clients.
- [ ] The Clock server chip itself reads "Clock server: ok · N devices", and N is the number of clients in its details
      (count the phones and the camera computer you expect). Disconnect one phone's Sleeve app, wait up to 30 s (or press
      **Refresh** in the details): N goes down by one. Reconnect it.
- [ ] With **no** device connected (all phones' Sleeve apps closed and the camera computer's clock logger stopped, if
      practical), after Refresh the chip turns **orange**, "· 0 devices", and its details end "no device connected (at
      least one expected)". Reconnect everything: green again.

## 5. Satellite (3 min)
- [ ] Open the satellite window on the laptop (`python satellite\satellite_window.py`, as in satellite/README.md).
      Its indicators are green: Sync (± ms over the cable), Network, Receiver, Clock server, Camera 1, Camera 2.

## 6. The recording (about 20 minutes)
- [ ] In the satellite window press **Start recording**; within a few seconds press **● Start recording** in the main
      window.
- [ ] Main window: red **● REC** timer at the top right, **■ Stop recording** red, the recording name and its size
      next to the buttons (the size updates every 10 s), the title shows "● REC hh:mm:ss".
- [ ] **Settings…** opens read-only ("Read-only while recording"); the Adjust image panel says "locked while recording".
- [ ] Labels: choose an activity, then do 5 start/end pairs, alternating the **S**/**E** keys and the **Start label
      (S)**/**End label (E)** buttons. "Completed pairs" counts 5. Click an activity list first once, then press S:
      the key must still log a label.
- [ ] Click the **Disk** chip: free space and "~N h left" are shown.
- [ ] At about 10 minutes, **Screenshot 4**: the recording window with the Disk chip details open.
- [ ] Watch for the orange/red banner under the button row (dropped frames, writer backlog, microphone dropout) and
      for any chip turning orange or red; note the time and the text.
- [ ] After 20 minutes: **■ Stop recording** in the main window, then **■ Stop recording** in the satellite window.
- [ ] **Stop heartbeat**.

## 7. After the recording (5 min)
- [ ] The output folder has, per camera, 4 or 5 video segments of 5 minutes (the Firefly with the plain name, the
      Blackfly with `_cam26134271`), the metadata CSVs and the WAV; nothing of this recording is left in the `.incomplete` folder.
- [ ] The satellite window's "Last recording" row: frames, mp4 and sync as usual.
- [ ] Put back **Segment length 900 s** and **Planned hours** as you normally use them (Settings › Recording).

## Send back
Screenshots 1-4, anything that did not match (with the time and the red/orange text), and copy to cortex, in
`/cdz/pesaranlab/agents/juan/satellite-video-acquisition/2026-12-0X-item4-new-interface-laptop-test/`
(X = the day): the main recording's files (videos may stay on the laptop if too large: then just the CSV, JSONL and
JSON sidecars and the WAV), the satellite recording's folder, and the heartbeat `heartbeat_*.jsonl` of this run. On
cortex I check the sidecars of each camera (`backend/session_verify.py`: frame counts, segments, gaps), the heartbeat
log (`scripts/bench_heartbeat_report.py --log …`: one run, no gap) and the satellite recording, and write the report.
