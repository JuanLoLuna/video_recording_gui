# Satellite streaming bench test: setup (new cameras, real setup, cable vs Wi-Fi)

Task: Satellite video acquisition #5 ("Bench test of satellite streaming with the new cameras in the real setup").
Bench only: no patient, no patient video. Draft 2026-12-11; the parts marked **[DECIDE]** wait for Juan's answer (question 1, the camera model, is answered:
two Logitech USB webcams).

What the test answers: with two new satellite cameras at 30 frames/s each, full size, does the stream reach the
acquisition laptop complete and synced over (a) the cable, (b) the router at 5 GHz, (c) the router at 2.4 GHz, and how
does distance from the router change that, while the laptop is busy with its own recording (Sleeve, heartbeat LED and
sound, FLIR cameras)? Result: a report with each configuration's limits and a recommendation, cable or wireless.

The setup has three parts. Part A must work before Parts B and C make sense.

**Decisions, 2026-12-14 (Juan):**
- Question 2, the runs: a quick setup test today on the **cable only** (5-10 min, full laptop rig); the long test
  tomorrow. Which Wi-Fi bands and distances depends on how the real place is set up (not settled yet).
- Question 3, laptop to router: the laptop stays on **Wi-Fi**, because the sensors (Sleeve phone) need it. So the runs
  measure the real case: satellite video and sensor data sharing the router.
- Question 4, load logging: yes, with `scripts\laptop_load_logger.ps1` (built-in Windows tools only, nothing to
  install). Before a run, in PowerShell from the repo folder:

      powershell -ExecutionPolicy Bypass -File scripts\laptop_load_logger.ps1 -Label cable_quick

  Press Ctrl+C in that window after the run. Files in `C:\thalamus_recordings\load_logs\`:
  `load_<date_time>_<Label>_counters.csv` (CPU total, per core and per process, memory, network, disk; every second),
  `_wifi.csv` (Wi-Fi name, access point, channel, link speed, signal; every 5 s) and `_processes.txt` (which process
  is which python / Thalamus). Upload them with the run's other files.
- Webcam limit accepted (to-do item 1): about 29.3-29.8 frames/s while people move, gaps up to ~170 ms, from the
  webcams themselves; the stream check separates them from network loss (gaps in the satellite clock = webcam, gaps
  only on the laptop side = network).

---

## Part A. New cameras on the satellite (to-do item 1, about 1 hour, Claude does most of it over the tunnel)

Background: the old satellite cameras (Thorlabs UI124xSE-M, USB 2.0) gave 15 frames/s alone and only about 11 frames/s
each when both ran, and the Thalamus THORCAM node ignores the frame-rate and size settings (results 2026-11-30:
`/cdz/pesaranlab/agents/juan/satellite-video-acquisition/2026-11-30-two-cameras/README.md`).

**Status 2026-12-11 (measured, see `/cdz/pesaranlab/agents/juan/satellite-video-acquisition/2026-12-11-webcams/README.md`):**
the webcams are two Logitech C920 (serial ACA0382F = webcam 1, 5D87D76F = webcam 2). The core FFMPEG node
refused them as predicted below; the thalamus-contrib **WEBCAM** node works and is what the kit now uses
(`satellite/configs/satellite_webcam.json`, `satellite/webcam_setup.py`). Both together run at 1280x720, 30 frames/s,
no gaps, on the same USB controller (separate controllers turned out not to be needed). 1920x1080 skips frames in the
webcam itself and is investigated in Satellite video acquisition #6. Steps 1-8 below are done; step 9 (the laptop
recording) is what remains. The text below is the plan as written before the measurements.

The new cameras are **two Logitech USB webcams** (Juan, 2026-12-11). The satellite runs Linux, so Thalamus opens them
with its FFMPEG node (`Input Format` = `v4l2`), not THORCAM. What that means, from the Thalamus 1.0.66 source
(`src/thalamus/image_node.cpp` at tag v1.0.66, read 2026-12-11; not yet run with these cameras):

- The node accepts only five picture formats: Gray, RGB, YUYV422, YUVJ420P, YUV420P. Anything else stops the node with
  "Unsupported pixel format".
- Full size at 30 frames/s on a Logitech webcam normally comes only as MJPEG (compressed). Many Logitech models decode
  MJPEG to YUVJ422P, which is **not** in that list. The uncompressed YUYV422 format is accepted, but over USB 2.0 it
  gives full size only at about 5 frames/s.
- So the first check below decides the route. If MJPEG is refused, there are three ways on, for Juan to choose then:
  ask Jarl to add YUVJ422P to the FFMPEG node (a small Thalamus change, out of scope for this Task); a small ffmpeg
  helper on the satellite that converts the picture before Thalamus (no Thalamus change, one more process); or a smaller
  size in YUYV422.
- Frames get their time when the node reads them (satellite steady clock), not from the camera: the LED in view of every
  camera (Part B) measures that delay.

What you do:
1. [ ] Unplug the two old Thorlabs cameras. Plug the two webcams into the satellite (Intel NUC, nsu-pesar-20) on
       **two different USB controllers**, without a hub:
       - webcam 1 in a USB-A port (controller 00:14.0),
       - webcam 2 in a USB-C Thunderbolt port (controller 00:0d.0), with a plain USB-C to USB-A adapter.
       Two webcams on one controller often fail to open together on Linux ("No space left on device"), because each
       reserves USB time even when it needs less; two controllers avoid that.
2. [ ] Write down which webcam is which (a sticky note "1" and "2" on each) and the model printed on each.
3. [ ] Start the tunnel so Claude can reach the satellite: with the satellite on the internet, run
       `satellite/remote_access.sh up` there and type your cortex password into ssh (as in Satellite video
       acquisition #2; the window stays open, Ctrl+C or `remote_access.sh down` closes it).
4. [ ] Point both webcams at the room with its session lighting and leave them; tell Claude.

What Claude does over the tunnel (about 1 hour; you can leave):
5. [ ] Check each webcam: model, serial, USB bus and speed (`lsusb -t`), and every size and frame rate it offers
       (`v4l2-ctl --list-formats-ext`). "Full size" = the largest size it offers at 30 frames/s.
6. [ ] Turn off the webcam's automatic frame-rate drop in dim light (Logitech webcams slow to 15 frames/s or less
       when auto-exposure wants longer exposures; setting `exposure_dynamic_framerate` or `exposure_auto_priority` to 0
       keeps 30), and fix exposure and white balance so both webcams look the same through a session.
7. [ ] Run each webcam in Thalamus (FFMPEG node, MJPEG at full size and 30 frames/s, then both together) on the
       satellite, 2 minutes each. Pass: each webcam 30.0 frames/s by the frame times, no gaps, full size.
       If MJPEG is refused: stop and ask Juan (the three ways above).
8. [ ] Adapt the code to webcams (uncommitted until Juan's OK): satellite config with FFMPEG nodes using the stable
       `/dev/v4l/by-id/...` paths (so webcam 1 stays webcam 1 after a restart), the satellite camera computer window
       (it looks only for THORCAM nodes today), and the laptop Settings "Camera serials" (it accepts only 6-12 digit
       serials; Logitech serials contain letters).
9. [ ] On the laptop (you): `git pull` on `workstream/satellite-video-acquisition`, laptop satellite window →
       **Settings…** → Camera serials = the two webcams (Claude gives you the text to paste). Record 2 minutes over the
       cable, walking in front of the webcams. Pass: 2 × 30.0 frames/s, no gaps, synced. This ticks to-do item 1.

---

## Part B. The room (real experiment setup, about 30 minutes)

Set up exactly as for an OCD session, in the room where the sessions happen:

- [ ] **Acquisition laptop** at its usual place, with its usual rig running:
      Sleeve phone + sleeve, heartbeat DAQ driving the LED **and** the piezo (sound), the FLIR cameras in
      video_recording_gui (main window), clock server (server.exe) green with the phone connected.
- [ ] **Satellite** (NUC + two Logitech webcams) where it will stand in a session. The heartbeat **LED in view of every
      camera**, satellite cameras included: then the same pulses time both video systems, at no extra cost.
- [ ] **Router** (the experiment router, address range 192.168.0.x) at its usual place, offering 2.4 GHz and 5 GHz as
      **two separate network names**, so each run can force one band. If it shows only one name, split them in its
      settings (or note the router model and Claude finds how).
- [ ] How the laptop reaches the router **[DECIDE question 3]**: recommended, a cable from the laptop to a router LAN
      port, so only the satellite's link is wireless and each result belongs to one hop.
- [ ] The direct **cable** between laptop and satellite stays plugged in for every run: the clock logger measures the
      clock over it too, as the reference for the Wi-Fi sync (as on 2026-11-25).
- [ ] Mark the distance positions on the floor with tape (measured from the router, straight line) **[DECIDE question 2]**.
      Note what is between router and satellite (open air, door, wall).
- [ ] A phone with a Wi-Fi analyser app (any free one) to read the signal strength (dBm) at each position, and which
      other networks share the channel.

Before the first run:
- [ ] Laptop: `git pull` (video_recording_gui on `workstream/satellite-video-acquisition`; Sleeve on `main`).
- [ ] Laptop: Windows Task Manager → Performance open on a second screen or noted at each run's end (CPU, Wi-Fi/Ethernet
      throughput). Claude can add a logger script if you prefer numbers over notes **[DECIDE question 4]**.
- [ ] Satellite camera computer window: both cameras green, laptop answering on cable and on router.
- [ ] Laptop satellite window: green, both pictures live, frames/s per camera about 30.

---

## Part C. The runs (about 2 hours with the recommended matrix)

Each run is the same; only the satellite's link and position change. **[DECIDE question 2]** sets the list; recommended:

| Run | Satellite link | Position (from router) | Length |
|---|---|---|---|
| 1 | cable | usual place | 10 min |
| 2 | router 5 GHz | 2 m | 10 min |
| 3 | router 5 GHz | usual place | 10 min |
| 4 | router 5 GHz | far end of the room / other side of the door | 10 min |
| 5 | router 2.4 GHz | 2 m | 10 min |
| 6 | router 2.4 GHz | usual place | 10 min |
| 7 | router 2.4 GHz | far end of the room / other side of the door | 10 min |

Each run:
1. [ ] Satellite: join the band for this run (or plug the cable for run 1). Laptop satellite window → **Settings…** →
       Cable or Router (Wi-Fi) with the satellite's address on that link (the satellite window lists its addresses).
       Wait for green.
2. [ ] Read the signal strength on the Wi-Fi analyser at the satellite's position; write it on the run sheet.
3. [ ] Laptop: **Start heartbeat** (if not running), start the Sleeve recording on the phone, start the FLIR recording
       in the main window, then **Start recording** in the satellite window. Note the start time.
4. [ ] Walk in front of the cameras once at the start and once at the end (movement makes the H264 stream as large as
       in a session; a still scene underestimates the load).
5. [ ] After 10 minutes stop all three: satellite window, FLIR recording, Sleeve recording. Note the satellite window's
       result line (frames, synced ±x ms) and anything odd (orange/red, picture freezes).

Run sheet, one line per run: run number, time, link, position and distance, what is in between, signal dBm,
satellite window result line, laptop CPU at the end, remarks.

---

## Collect (10 minutes)

One folder, for example `bench_sat_20261212`, uploaded to Box `SmartSleeve/RawData/temp/bench_sat_20261212/`
(Claude fetches it to cortex with box-rclone; data goes to
`/cdz/pesaranlab/agents/juan/satellite-video-acquisition/<date>-satellite-streaming-bench/`, never into git):
- [ ] the satellite recordings folder (every `recording_*` folder: mp4s, stream checks, sync CSVs, manifest)
- [ ] the FLIR recordings (`.avi` and `*_metadata.csv`) and the heartbeat log folder (`heartbeat_*.jsonl`)
- [ ] the Sleeve `.tha` files of the runs
- [ ] the clock server log of the day: `%USERPROFILE%\.sleeve\sleeve_<date>_*.log`
- [ ] the run sheet (a photo is fine)
The satellite's clock log (`~/clock_log/<date>`) Claude fetches over the tunnel.

## What Claude measures per run (for to-do items 2 and 3)

- Satellite video: frames received / expected per camera, gaps and the longest one, frame rate by camera timestamps,
  transfer delay (median, 95th percentile, max), sync uncertainty, Wi-Fi sync minus cable sync.
- Laptop's own recording under that load: FLIR dropped frames, heartbeat pulse gaps, Sleeve sample gaps.
- LED pulses seen by satellite and FLIR cameras: offset between the two video systems.
Pass/fail limits are proposed with the first results, for Juan to agree before the report.
