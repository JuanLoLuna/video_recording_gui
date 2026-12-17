# Satellite camera streaming with Thalamus: runbook

Goal: a camera on a second computer (the "satellite") streams over a cable or
switch with no internet to the receiving laptop, and the laptop saves the video
with timestamps from both computers. This folder adds files only; it does not
touch the existing recording app.

Thalamus = acquisition software from the Cajigas lab (GitHub cajigaslab/Thalamus,
pip package `thalamus_neuro`, Python module `thalamus`). Everything below was
read from upstream commit a0b4c991 (source copy at /home/airflow/proc/Thalamus).

## What runs where

| Computer | Address | Config | Thalamus ports (gRPC / user interface / dotnet) |
|---|---|---|---|
| Satellite (camera, Linux, nsu-pesar-20) | 192.168.50.10 | `configs/satellite_thorcam.json` | 50050 / 50051 / 50052, opened to the network (`--open`), TLS |
| Receiving laptop | 192.168.50.20 | `configs/receiver.json` | 50070 / 50071 / 50072, local only |

The receiving laptop already runs the Sleeve laptop clock service on port 50050,
so its Thalamus must not use the default 50050-50052; that is why it uses 50070-50072.
(gRPC = the network protocol Thalamus uses between computers.)

## Current satellite: Thorlabs camera, Jarl's route (verified 2026-11-24)

The satellite (nsu-pesar-20, Ubuntu 24.04, user bijanadmin) has a Thorlabs DCC1240M camera, sold by IDS as
UI-124xSE-M. It is not a webcam (no /dev/video*) and has no GenTL driver, so the FFMPEG and GENICAM nodes cannot
open it. Jarl set it up on 2026-10-09 with:

- IDS uEye driver 4.96.1 (packages `ueye-*`, services `ueyeusbdrc`, `ueyeethdrc`).
- Python environment `~/venv-thalamus`: thalamus-neuro 1.0.53 + **thalamus-contrib 0.0.12** (pip). Contrib adds the
  **THORCAM** node (reads the camera through the uEye driver) and **MEDIA_CONVERTER** (H264 encoder), loaded with `-C`.
- TLS: `~/certs/` holds `ca.pem`, `thalamus.internal.pem`, `thalamus.internal-key.pem` (server name `thalamus.internal`,
  client certificates required). The receiver must use certificates from the same authority.

`launch_satellite.sh` now starts exactly that: Jarl's environment, `-C`, `--open`, the certificates and
`configs/satellite_thorcam.json` (copy of Jarl's `~/sink.json`; nodes renamed `thorcam1` and `thorcam1_h264`,
1280x1024, 15 frames per second, exposure 66.6 ms, H264 quality 5, quantization 23). `DRY_RUN=1` prints the command.
After the window opens, tick **Running** on `thorcam1` (Thalamus starts every node switched off).
Verified 2026-11-24 with Jarl's own command: live image in the node's view window. Verified 2026-11-24 16:00 with
this launcher and the renamed config: live image on `thorcam1`. Not yet verified: the H264 node producing output
(it showed no output bytes while no receiver was connected), and any receiver connecting.

Receiver: `configs/receiver.json` pulls `thorcam1_h264` from `192.168.50.10:50050`. `launch_receiver.*` add `-C` and the
certificates from `satellite/certs/` (copy the three .pem files from the satellite's `~/certs`; git ignores that
folder). The receiver needs `pip install thalamus-contrib` as well. Use the same Thalamus and contrib versions on both
computers (1.0.53 / 0.0.12 is the known-working pair).

Viewing on the receiver: Thalamus 1.0.53's image viewer cannot show H264 frames (ticking View on `sat_cam1`
crashes the preview with `UnboundLocalError: ... 'format'` in image_viewer.py; the stream itself keeps flowing and
STORAGE2 still records). For a picture, run `sat_cam1_preview`, a second REMOTE node that pulls the uncompressed
`thorcam1` (about 20 MB/s at 1280x1024, 15 frames per second, 8-bit), and tick View on it.

The webcam (FFMPEG) instructions below remain for other cameras (`configs/satellite.json`, `configs/satellite_linux.json`;
start with `THALAMUS_CONFIG=... launch_satellite.sh`). On the satellite, the firewall rule is for port 50050, not 50060.

## Where each config key came from

Thalamus source paths are relative to the repo root (upstream a0b4c991).

- Config shape `{"nodes": [{"name":..., "type":..., <properties>}]}`:
  `thalamus/pipeline/main_impl.py` (reads `config['nodes']`) and the example
  `SimpleUseCase/Heart Rate Variability/SimpleUseCase.json`.
- FFMPEG properties `Input Format`, `Input Name`, `Options`, `Time Source`, `Running`:
  `src/thalamus/image_node.cpp` (`start()` and `on_change`) and `docs/source/nodes/ffmpeg.rst`.
  `Options` is a dictionary of text values passed to FFmpeg (values must be text, hence `"30"`).
  `View` is from the node's widget list in `thalamus/pipeline/thalamus_window.py`.
- REMOTE properties `Address`, `Node`, `Probe Frequency`, `Probe Size`, `Running`:
  `src/thalamus/remote_node.cpp` (`on_change`), defaults in `thalamus_window.py`, `docs/source/nodes/remote.rst`.
- STORAGE2 properties `Output File`, `Compress Analog`, `Compress Video`, `Simple Copy`, `Running`,
  and the `Sources` list entries (`Node`, `Time Series`, `Image`, `Motion`, `Text`):
  `src/thalamus/storage2_node.cpp` (around lines 1456-1490), `thalamus/pipeline/storage2_widget.py`
  (`on_add`), `docs/source/nodes/storage2.rst`.
- Recording file layout and `time` / `remote_time` fields: `proto/thalamus.proto`
  (`StorageRecord`, `Image` fields 8 and 9), `thalamus/record_reader2.py`.
- Command-line flags `-c --open -p -u -d`: `thalamus/pipeline/main_impl.py`.

Important: on startup Thalamus sets every node's `Running` to false
(`main_impl.py`, loop over `config['nodes']`). So after launching you must tick
Running yourself in each window, even though the configs say false anyway.

`Compress Video` is false in `receiver.json` for the first test (the widget default is true) to keep
the first test simple; turn it on later to save disk space (it uses the OpenH264 library, see below).

## Offline preparation (do this while both computers still have internet)

1. Python 3.10 on both computers (matches the existing app). Create the virtual environment
   (folder where Thalamus lives): `python -m venv C:\thalamus_venv`.
2. On any online computer download the Thalamus wheel (the installable file, `thalamus_neuro-*.whl`)
   from the GitHub releases page of cajigaslab/Thalamus, plus the wheels it depends on:
   `pip download thalamus_neuro -d wheels` (or `pip download` the .whl file into the same folder).
   Copy the `wheels` folder by USB stick and install offline:
   `C:\thalamus_venv\Scripts\pip install --no-index --find-links wheels thalamus_neuro`.
   Use the same operating system and Python version for the download as for the install.
3. OpenH264 (Cisco's video encoder, only needed for `Compress Video`): Thalamus downloads it
   into `%USERPROFILE%\.thalamus` at startup (`thalamus/openh264.py`). With no internet it
   cannot. Either:
   - Download it while online and place it there. File names (version 2.6.0):
     Windows `openh264-2.6.0-win64.dll`; Linux `libopenh264-2.6.0-linux64.8.so`.
     Download address: `http://ciscobinary.openh264.org/<file name>.bz2`, then unpack the
     .bz2 (7-Zip) and put the unpacked file in the `.thalamus` folder, or
   - Opt out: create an empty file `%USERPROFILE%\.thalamus\.no_openh264`
     (Linux `~/.thalamus/.no_openh264`). Thalamus then skips the download; keep `Compress Video` off.
4. Copy this `satellite` folder to both computers (for example `C:\satellite`).
5. Edit `configs/satellite.json`: replace `video=EDIT_ME_CAMERA_NAME` with the real name.
   Find it on Windows with: `ffmpeg -list_devices true -f dshow -i dummy` (needs FFmpeg on the
   satellite; if it is not installed, the camera name is also shown in Windows Device Manager
   under Cameras). On Linux use `"Input Format": "v4l2"` and `"Input Name": "/dev/video0"`.
6. Edit `configs/receiver.json`: set `Output File` (folder must exist) and, if your addresses differ,
   `Address`.

## Static addresses (no router, no internet)

Windows: Settings > Network > Ethernet > IP assignment > Edit > Manual > IPv4 on.
Satellite: IP 192.168.50.10, subnet mask 255.255.255.0, no gateway. Receiving laptop:
192.168.50.20, same mask, no gateway. Check from the laptop: `ping 192.168.50.10`.
Windows may label this network "Public"; set it to "Private" so the firewall rule below applies.

## Windows firewall on the satellite (administrator command prompt)

    netsh advfirewall firewall add rule name="Thalamus satellite 50060" dir=in action=allow protocol=TCP localport=50060 profile=private,public

Remove later with: `netsh advfirewall firewall delete rule name="Thalamus satellite 50060"`.
Only port 50060 is needed (the receiving laptop connects out to it). Ports 50061 and 50062
stay closed.

## Unattended start on the satellite

Set Windows to sign in automatically (run `netplwiz`, untick "Users must enter a user name and
password"), put a shortcut to `launch_satellite.bat` in `shell:startup`, and set power settings to
never sleep. Thalamus is a desktop (Qt) program, so it needs a signed-in desktop session: it will not
start from a service or before login. Then tick Running on `cam1` by hand (see "Open items").

## 10-minute test (no patient)

1. Cable the two computers, set the addresses, run the firewall command, ping works.
2. Satellite: double-click `launch_satellite.bat`. A Thalamus window opens with node `cam1`.
   Tick `View` to see the picture, then tick `Running`. Expect live video.
3. Laptop: double-click `launch_receiver.bat`. Nodes `sat_cam1` and `storage` appear. Tick `Running`
   on `sat_cam1`; its status should say Connected and show Bytes Per Second and ping. Tick `View` to watch.
4. Tick `Running` on `storage`. Record 10 minutes (wave a hand in front of the camera at the start and end).
5. Untick `Running` on `storage`. The file is `<Output File>.YYYYMMDD.R`
   (YYYYMMDD = date, R = recording number) plus a `.json` with the config.
6. Optional stress: during a second recording unplug the cable for 5 seconds, then plug it back in.
7. Run the check (below). Share `report.txt` and `report.json`, not screenshots.

## Checking a recording

    python satellite\stream_check.py C:\thalamus_recordings\session.20260101.1 --expected-fps 30

Optional: `--node sat_cam1` (default), `--out DIR` (default: next to the recording). It needs only
Python 3.8 or newer, no Thalamus install, and writes `report.txt` and `report.json`. It reports frame count,
duration, frame interval (mean, median, 99th percentile) on both clocks, gaps longer than twice the
median interval on the receiver clock (count and first 20; gaps longer than 1.5 times the median on the
satellite clock, because one lost frame is a gap of 2.0 times), and drift and jitter of
`time - remote_time`. **Lost versus late frames:** when every frame has a satellite time (`remote_time`) the
report's `lost_frames` (`lost_frames_source` "satellite") counts the gaps in those times, which is what really
went missing; `late_arrivals` counts the frames that came late over the network but were not lost,
and never make the verdict "problems". Without satellite times in every frame, `lost_frames` falls back to the
arrival times (`lost_frames_source` "receiver", `late_arrivals` null; the text says "from arrival times"). The
manifest's `stream_check` blocks carry `dropped_frames` (= `lost_frames`), `late_arrivals` and `lost_frames_source`. The two clocks (receiving laptop and satellite) are unrelated, so that difference is
not a true latency; only its drift and scatter are meaningful. Tests: `python -m unittest tests.test_satellite_stream_check`.

## Desktop shortcuts on the Windows laptop
Run once from the repo folder (no admin rights needed):

    powershell -ExecutionPolicy Bypass -File scripts\laptop_shortcuts.ps1

It puts "Video recording" (`scripts\launch_gui.bat`, conda env `video_recording_gui`) and "Satellite cameras"
(`satellite\launch_satellite_window.bat`, conda env `thalamus`) on the Desktop; double-click to start. A minimized
console runs next to the program and stays open with the message when the program fails. Options: `-DryRun` (only
print), `-Force` (overwrite another shortcut of the same name), `-Remove`, `-Desktop <folder>`. Each .bat finds its
environment itself (override: `VIDEO_GUI_PYTHON` / `THALAMUS_PYTHON`); `--check` tests it without opening a window.

## Storing the incoming video: receiver_service.py

Run inside the laptop's `thalamus` conda env while `launch_receiver.bat` is running and `sat_cam1` is Running:

    python satellite\receiver_service.py --serial 4103305000 start --output-dir D:\recordings
    python satellite\receiver_service.py stop   --output-dir D:\recordings
    python satellite\receiver_service.py status --output-dir D:\recordings

Options: `--address localhost:50070`, `--certs satellite\certs`, `--expected-fps 15`, `--bytes-per-hour 7.2e9`.
`start` checks free disk (backend/disk_guard; refuses when critical, `--force` overrides), points `storage` at
`D\.incomplete\sat<serial>\recording_YYYYMMDD_HHMMSS_sat<serial>` and sets `Running`. `stop` sets `Running`
false, waits for the file to stop growing, runs the stream check, converts the H264 to mp4 without re-encoding (`satellite/h264_to_mp4.py`, in a child process; needs `pip install av` in the Thalamus env), and
only then moves finished files into `D`: `<stem>-0000.mp4`, `<stem>.thalamus`, `<stem>.thalamus.json`,
`<stem>_stream_check.txt/.json`, and last `<stem>_satellite_manifest.json`. If the mp4 step fails the raw
recording is kept and the error is in the manifest. `start` and `stop` write their result to
`D\<stem>_receiver_result.json` (one per recording; `status`, or a `stop` without a recording: `D\receiver_service_last.json`).
Tests (fake Thalamus): `python -m unittest tests.test_receiver_service`.

UNVERIFIED (never run against a real Thalamus): the `ThalamusControl` connection (ThalamusThread over TLS, setting
properties by `setitem` and waiting for the acknowledgement); that setting `Output File` then `Running` makes STORAGE2
open the new file; the name of the `.json` sidecar STORAGE2 writes (both `<file>.json` and `<stem>.json` are tried);
which keys a REMOTE
node exposes for Connected status; clean exit of the process (it ends with `os._exit`).

## Clock sync (plan step 3)

Maps each frame's satellite time (`remote_time`, the satellite's steady clock) to the laptop's steady and wall clocks.
The clock service is Jarl's `server.exe` on the laptop (port 50050, the one the phones use); `clock_server.py` is only a test tool.

On the satellite (its Thalamus 1.0.66 venv has grpc and numpy; `satellite_lan.sh up` opens TCP 50061):

    ~/venv-thalamus-new/bin/python satellite/clock_logger.py --server laptop=192.168.50.20:50050 --out ~/clock_log --duration-s 0 --serve-port 50061

It logs forever (one subfolder `~/clock_log/YYYYMMDD` per day) and serves the CSVs read-only on port 50061.
On the laptop, add the URL to the receiver service (global option, before `stop`):

    python satellite\receiver_service.py --clock-log-url http://192.168.50.10:50061/ stop --output-dir D:\recordings

`--clock-label LABEL` is needed only if the logger measures several servers. server.exe needs Windows Firewall to allow
inbound TCP 50050 from the satellite's network. Works with or without the `CLK1` ping trailer: with it the pings give the
mapping ("pings"), without it the analog stream plus half the ping round trip does ("analog+half-rtt", about 0.1 to 0.8 ms
off against a cable reference).

At stop, `<stem>_satellite_sync.csv` has one row per mp4 frame: `frame_index`, `satellite_steady_ns` (remote_time),
`laptop_steady_ns` (mapped), `laptop_wall_ns` (mapped plus the median Wall minus steady of the server; blank without clock
service), `arrival_laptop_steady_ns` (`time`, when the frame reached the laptop) and `mp4_frame` (0-based frame number in the mp4). The mp4 starts at the first decodable keyframe, so the rows for earlier records (not in the mp4) are left out of the CSV and counted in the manifest's per-camera `sync_csv_rows_dropped`; row i of the CSV is mp4 frame `mp4_frame`, not `frame_index` (empty if the mp4 conversion failed). The manifest `sync` block holds `synced`,
`method`, `drift_ppm` (satellite clock against laptop clock), `offset_at_start_ns` (laptop steady minus satellite steady at the
first frame), `uncertainty_ms`, `samples`, `span_s`, `clock_instance_ids`, `transfer_delay_min_ms` and `warnings`.
`transfer_delay_min_ms` = smallest (arrival time minus mapped time) over the frames: it should be small and not negative
(warning if below minus the uncertainty or above 200 ms). If the clock log cannot be fetched or used, stop still succeeds, `synced`
is false with a `reason`, and the CSV holds the fallback "arrival-min (no clock service)" (min-filtered `time - remote_time`
line: includes the smallest transfer delay, no wall time).
Offline: `python3 satellite/clock_logger.py analyze DIR` writes `report.txt/json` comparing CURRENT, CURRENT-STEADY, NEW and SERVER-EXE.
A recording that spans midnight still works (the server joins the last 3 day folders).

## Satellite window

One window, one click: open it and nothing else needs starting by hand.

    python satellite\satellite_window.py

On opening, a worker (the status line names each step) (1) starts the receiver Thalamus exactly like `launch_receiver.bat`, unless
something already answers on `receiver_address` (then it is reused); its config is generated from `receiver_config_template` with
`satellite_address` as the Address of every REMOTE node and written to `satellite/configs/receiver.window.local.json` (so cable or
router is just the setting; `receiver.local.json` is not read); (2) switches the camera node `sat_cam1` on (the preview node stays
off); (3) starts `clock_server.py` on `clock_server_port` unless something already answers there (for example Sleeve server.exe).
Children run with their working folder and logs in `satellite/logs/` (git-ignored). A child that dies turns the line red with the
last log lines; a later poll restarts it, at most once per 30 s. On close (after the "Stop recording?" question) only the children
this window started are stopped; anything it found running is left alone. Set `start_receiver` / `start_clock_server` to false to
turn the auto-start off.
The receiver Thalamus runs with no window of its own (Qt offscreen platform); its messages go to `satellite/logs/receiver.log`.
Set `show_thalamus_window` to true to see its window again for troubleshooting.
The **Preview: on/off** button stops the preview stream completely (no cost) and is remembered (`preview_enabled`).

The status line has a coloured dot: **green** = synced (clock fit with its uncertainty and the clock-log label), receiver connected,
camera on, and while recording the file is growing; **orange** = a setup step running, starting/stopping, camera off, the clock log's
newest sample over 10 s old, or the recording file not growing for 3 s; **red** = not synced, clock log unreachable, receiver not
reachable, or a child process stopped (details in grey under it). One button starts or stops a recording (stop takes seconds: it
converts the video and syncs the clock); a line below shows the result (frames, `synced +-x ms` or `NOT synced: reason`, output
folder). The box shows a slow live picture of the satellite camera: the window subscribes to the image stream of node `sat_cam1`
(the H264 one the receiver already pulls) over its existing Thalamus connection, looks only for keyframes (about one per second),
decodes at most `preview_max_fps` of them (default 1; 0 = preview off; needs PyAV, `pip install av`) and shows them 640 px wide in grey.
Under the box: "picture 0.8 s old"; older than 5 s it greys out and says "no picture (reason)"; a dropped stream is resubscribed
every 5 s. The status line shows `frames N/s` (frames arriving over the last 5 s); orange if the camera is on but no frames came for 5 s.
It does not touch recording (a separate stream subscription).

**Settings…** (button next to Record; greyed out while recording): choose **Cable** or **Router (Wi-Fi)**, each with its own
satellite address (the satellite camera computer window shows the satellite's addresses), and the **recordings folder**
(Browse…; created if missing, checked writable) and the **certificates folder** (Browse…; shows `satellite\certs` when
the setting is empty; saving that default stores nothing). Missing files of `ca.pem`, `thalamus.internal.pem`,
`thalamus.internal-key.pem` show as an orange warning and do not block OK; a relative path does. While files are
missing the window does not start the receiver: the Receiver row and the status line name the missing files (or the
missing folder) in red, and it starts by itself once they are there. A changed certificates folder restarts a receiver
started by this window, like a new address. OK applies at once: the next recording goes to the new folder; a new
address switches the clock log and restarts the receiver Thalamus if this window started it (if it was already running,
an orange line says to restart it). The status line shows "network: cable" or "network: router".
Everything is saved in `satellite/configs/window.local.json` (git-ignored); other keys (serial, fps…) stay file-only and
are described at the top of `satellite_window.py`. Logic without Qt is in `window_logic.py` and `window_processes.py`;
tests: `python -m unittest tests.test_window_logic tests.test_window_processes tests.test_window_settings`.
Headless check: `QT_QPA_PLATFORM=offscreen python satellite/satellite_window.py --screenshot out.png --quit-after 12`
(`--screenshot-settings out.png` for the dialog).

## Satellite camera computer window (on the satellite)

One window on the satellite replaces starting things there by hand:

    satellite/camera_pc_window.sh        (or the desktop launcher satellite/camera_pc_window.desktop)

On opening it (a) starts the camera Thalamus off screen with `launch_satellite.sh` (using the python that runs the
window, ~/venv-thalamus-new) unless something answers on port 50050, (b) switches the camera nodes on (`webcam1`, `webcam2`; `thorcam1`, `thorcam2` with the Thorlabs config)
(button Camera: on/off), (c) starts `clock_logger.py` with one `--server` per laptop address (labels `cable`, `router`,
`--serve-port 50061`) unless something answers on 50061. It shows: Thalamus found/started, camera on/off, for every
label the logger serves whether the laptop's clock answers and the round trip, and this computer's addresses (type the
right one into the laptop window's Settings). Green = Thalamus up, camera on, a laptop answering. **Settings…** switches
the cable and router connections on/off and edits the laptop's cable and router addresses (`satellite/configs/camera_pc.local.json`, git-ignored) and restarts the clock
logger if the window started it. Closing the window stops only what it started. Logs: `satellite/logs/`.
Desktop launcher: copy `camera_pc_window.desktop` to ~/Desktop, replace the /home/USER placeholders with the real
home folder, and allow launching. Icon: `icons/satellite_camera.png`, drawn from `icons/satellite_camera.svg`. Tests: `python -m unittest tests.test_camera_pc_logic`; headless:
`QT_QPA_PLATFORM=offscreen python satellite/camera_pc_window.py --fake --screenshot out.png --quit-after 5`.
Checked 2026-11-30 on the satellite (offscreen, Thalamus and a hand-started clock logger already running): found both,
camera on, laptop answering (label `laptop`, round trip 3.4 ms), green. Starting the children itself: NOT yet checked.

## Open items (UNVERIFIED unless stated)

- UNVERIFIED: which Thalamus version Jarl's computer runs. Both ends should use the same version; the
  configs follow upstream commit a0b4c991, not necessarily the released wheel.
- UNVERIFIED: satellite operating system (Windows assumed; Linux scripts provided).
- UNVERIFIED: whether Windows `dshow` camera names and `Options` (`framerate`, `video_size`) suit the
  chosen webcam; list the camera's supported modes with `ffmpeg -f dshow -list_options true -i video="<name>"`.
- UNVERIFIED: time units in the recording are assumed nanoseconds (the check script has `--time-unit-seconds`).
  Not run against a real Thalamus recording yet; the parser was tested only on synthetic files built from `proto/thalamus.proto`.
- UNVERIFIED: the exact pip wheel name and the full list of offline dependencies; confirm on the releases page.
- Not tested: launching Thalamus itself (needs the Windows machines and a camera).

## Two satellite cameras (2026-11-30)

Camera 1 = UI124xSE-M serial 4103305000 (satellite node thorcam1), camera 2 = serial 4103513944 (thorcam2), both on
the same satellite. Satellite: `configs/satellite_thorcam.json` has both; the satellite camera computer window
switches every camera on, shows a line and a live picture per camera (Preview: on/off), and turns orange when a
running camera sends no frames for 3 s. Laptop: Settings > "Camera serials (in order)" (e.g. `4103305000,
4103513944`); camera i is received as `sat_cam<i>`. One Record/Stop records all cameras into one file
`recording_<time>_satellite.thalamus`; at Stop each camera gets `<stem>_sat<serial>-0000.mp4`, its stream check
and its sync CSV (one clock fit for all cameras), and the manifest lists the cameras. With one camera every file
name is as before. The laptop window shows one picture and frames/s per camera.
NOT yet tested with two cameras end to end. Bandwidth: both cameras are USB 2.0 (about 157 Mbit/s raw each); if
they drop frames on the same USB controller, move one to the satellite's Thunderbolt/USB4 port (a separate controller).

## Two Logitech C920 webcams (2026-12-11)

The two Thorlabs cameras are replaced by two Logitech C920 USB webcams on the satellite. What changed:

- **Satellite config.** `configs/satellite_webcam.json` has `webcam1`, `webcam1_h264`, `webcam2`, `webcam2_h264`. The
  `_h264` nodes are the same MEDIA_CONVERTER nodes as in `satellite_thorcam.json`. The webcam nodes are thalamus-contrib
  **WEBCAM** nodes (the core FFMPEG node does not work: the MJPEG stream decodes to an unsupported pixel format),
  1280x720, 30 frames/s, MJPEG. Measured on the satellite: both webcams together gave 30.0 frames/s with 0 gaps.
  1920x1080 drops frames; that is investigated in Task "Satellite video acquisition #6". Use 1280x720 @ 30 until then.
- **Serial instead of /dev/videoN.** The WEBCAM node picks a camera by the number N of `/dev/videoN`, which can change
  after a reboot or replug. The template therefore names each webcam by a template-only key `"Serial"` (`ACA0382F` for
  webcam 1, `5D87D76F` for webcam 2). `satellite/webcam_setup.py` finds `/dev/v4l/by-id/usb-046d_HD_Pro_Webcam_C920_<SERIAL>-video-index0`
  (a link to `../../videoN`; the `video-index1` link of the same webcam is not a capture device and is never used),
  and writes a copy of the config with `"Camera": {"index": N, "name": ..., "description": "Video4Linux Device @ /dev/videoN"}`.
  By hand: `python3 satellite/webcam_setup.py satellite/configs/satellite_webcam.json satellite/configs/satellite_webcam.local.json`
  (prints the problems, exit code 1 when a webcam is missing).
- **Controls before capture.** Webcam controls are lost when a webcam is unplugged, so before the camera Thalamus starts
  the window runs `v4l2-ctl -d /dev/videoN -c exposure_dynamic_framerate=0 -c auto_exposure=1 -c exposure_time_absolute=312 -c gain=128 -c sharpness=128`
  on each webcam found (without `exposure_dynamic_framerate=0` the webcam drops to 15 frames/s in dim light). A missing or
  failing `v4l2-ctl` does not stop the start; the text appears in Details.
- **Webcam exposure and sharpness (Settings dialog).** Fixed exposure is the default (`auto_exposure=1`, `exposure_time_absolute=312` =
  31.2 ms, `gain=128`): measured on both C920, fixed runs at a true 30.0 frames/s and automatic at 29.93. Setting
  `webcam_exposure` = `{"mode": "fixed"|"auto", "exposure_time_absolute": 312, "gain": 128, "sharpness": 128}` is shared by both webcams;
  `webcam_controls` keeps only the other controls (default `{"exposure_dynamic_framerate": 0}`) and any
  `auto_exposure` / `exposure_time_absolute` / `gain` / `sharpness` in it is ignored, so old settings files (which had `auto_exposure` 3)
  come out fixed. "Settings..." has a group "Webcam exposure and sharpness" (only when the config has WEBCAM nodes): an Exposure
  drop-down with the steps the C920 accepts (31.2, 15.6, 7.8, 3.9, 1.9, 0.9, 0.5, 0.3 ms; `exposure_time_absolute` is in
  0.1 ms and the camera silently rounds other values down), a Gain slider 0-255, a Sharpness slider 0-255
  (also used with automatic exposure), "Use automatic exposure" (`auto_exposure=3`; Exposure and Gain greyed out) and "Back
  to defaults" (fixed 31.2 ms, gain 128, sharpness 128). **Keep sharpness at 128 or above:** at 0, 64 and 96 the webcams lost
  2 frames every 2.73 s (measured 2026-12-15; not at 128 and 160), so the dialog shows a warning below 128. Changes are applied to the webcams live 300 ms after the
  last one, in a worker thread, also while Thalamus streams, so the preview shows the effect; OK saves, Cancel applies
  the old values again. OK with only exposure changes does not restart the clock logger (it restarts only when a laptop
  address or switch changed). A `v4l2-ctl` failure appears in Details ("Webcams"). `--fake` executes nothing.
- **Satellite camera computer window** (`camera_pc_window.py`). New settings in `configs/camera_pc.local.json`:
  `satellite_config` (default `configs/satellite_webcam.json`, relative to `satellite/`; `configs/satellite_thorcam.json`
  selects the old Thorlabs cameras, which behave as before) and `webcam_controls` and `webcam_exposure` (defaults
  `{"exposure_dynamic_framerate": 0}` and fixed 31.2 ms / gain 128 / sharpness 128, see above). Only when the window itself starts the camera Thalamus and
  the config has WEBCAM nodes, it resolves the config to `configs/satellite_webcam.local.json` (git-ignored) and starts
  `launch_satellite.sh` with `THALAMUS_CONFIG` set to that file. A webcam that is not plugged in shows as a red
  "Webcam" row ("webcam ACA0382F is not plugged in"); its node is not switched on and the other webcam still starts.
  A Thalamus that is already running is used as it is (nothing is resolved or set).
  Camera nodes are all nodes of type THORCAM, WEBCAM or FFMPEG in the chosen config.
  **Pictures:** every frame of both cameras, in colour, 960 px wide each when the window opens; a larger (or maximized) window
  shows them larger, up to 1280 px. Settings (restart the window after a change): `preview_mode` `"smooth"` (default) or
  `"keyframes"` (about one grey picture per second, much less processor), `preview_fps` (smooth: 30 or more = every frame, less =
  fewer pictures), `preview_max_fps` (keyframes per second; 0 = no pictures in both modes). Only the picture on this screen is
  concerned: nothing here changes what is streamed or recorded. The laptop window keeps the grey picture on purpose (2026-12-17):
  its processor is needed for recording.
- **Laptop window** (`satellite_window.py`). New setting `satellite_node_prefix` (default `webcam`; `thorcam` for the
  old cameras) names the satellite nodes `<prefix>1`, `<prefix>2` (received as `sat_cam<i>`). Defaults: `serial`
  `ACA0382F`, `expected_fps` 30. "Camera serials (in order)" takes 1 to 4 serials of 6 to 12 letters or digits, no
  duplicates (upper and lower case count as the same), case kept as typed (e.g. `ACA0382F, 5D87D76F`).
  A `cameras` list already saved in `configs/window.local.json` keeps its `satellite_node` names (e.g. `thorcam1`):
  delete the `cameras` key or edit the names when moving to the webcams.
- Tests: `tests/test_webcam_setup.py` (fake /dev folder and fake `v4l2-ctl`), `tests/test_camera_pc_logic.py`,
  `tests/test_window_logic.py`, `tests/test_window_settings.py`. NOT yet run on the real satellite with this window.
