# Plan: bench test of the heartbeat run from the GUI (to-do item 4)

Task: Satellite video acquisition #3. To-do item 4: "Bench test on the acquisition laptop, in a report: the GUI
killed and restarted mid-recording leaves no gap in the heartbeat log, and the sensor-to-video offset found
through server.exe matches the one found through the LED and sleeve ADC."

Status: agreed 2026-12-01: D1 and D2 as recommended (Juan); D3 open until the bench run.

## What the two checks mean

1. **No gap.** The heartbeat runs on its own; killing the GUI must not touch it. Pass when, over the whole
   session including the kill and restart, the heartbeat log is one file of one run (one `instance`, one
   `segment`), pulse `seq` numbers are consecutive, there is no `timeline_break`, `reanchor` or `error`
   record, and every gap between consecutive pulses is within the configured max interval (plus a small
   tolerance, D1).
2. **Offset two ways.** The same physical heartbeat pulse is seen by the sleeve (ADC channel) and by the
   cameras (LED in view).
   - *Through server.exe*: the sleeve sample times as the pipeline will align them, i.e. phone clock
     bridged to the laptop clock with the clock records the phone receives from server.exe. Then
     `sensor-to-video offset = bridged sleeve time of pulse k - LED-fitted video time of pulse k`.
   - *Through the LED and ADC*: each pulse placed on the laptop timeline directly by matching its jitter
     fingerprint against the heartbeat log, once in the ADC samples and once in the LED brightness; the
     difference of those two is the true offset.
   - The video is placed by the LED fit in both (decided by Juan 2026-12-01, D4): that is how the pipeline
     puts video on the laptop timeline, so only the sleeve side differs and the check isolates server.exe.
     The GUI's own frame times (`system_time`) are reported separately, outside the verdict: on
     recording_20261119_161122 they sit a median 98 ms before the LED-fitted times (spread 2.9 ms).
     *Correction 2026-12-02:* that 98 ms came from a clock-pairing bug in the Sleeve fiducial tools (heartbeat
     `wall_ns` paired with `w0_mono_ns` instead of `l1_mono_ns`; fixed in cajigaslab/Sleeve PR 74). With the fixed
     tools the GUI frame times sit a median 6.4 ms (camera A) and 2.8 ms (camera B) AFTER the LED-fitted times on
     that recording, and +10.4 / +8.5 ms in the 2026-12-01 bench run.
   - Pulses in blocks the tools REJECT are left out (counted in the report).
   - Pass when the two agree per pulse within the threshold D2, in both video files (before and after the
     GUI kill) and for every camera.

## Existing tools (Sleeve/sync-service, no change expected)

- `video_fiducial_diagnose.py --video X.avi --metadata X_metadata.csv --log heartbeat_*.jsonl`:
  LED onsets in the video matched to heartbeat pulses; error of the GUI's `system_time` vs the heartbeat.
- `adc_fiducial_diagnose.py --tha REC.tha --log heartbeat_*.jsonl --channel ch0`:
  (A) ADC edges matched directly to the heartbeat ("true"), (B) the same edges as the app records them,
  bridged through the server.exe clock records; error = B - A per pulse.
- To combine them per pulse they must export per-pulse values (heartbeat `seq`, time). Checked 2026-12-01:
  both print summaries only. So a small `--per-pulse-csv PATH` option is added to each, no change to their
  printed output (a Sleeve side job, S2, its own branch + pull request).

## Phases

**Phase 4a: analysis script, tested before the bench run (cortex, about half a day).**
`scripts/bench_heartbeat_report.py` in video_recording_gui: takes the session folder, runs the no-gap check
on the heartbeat log, runs the two Sleeve tools for every video file and camera and for the .tha, joins
them on heartbeat `seq`, computes the offset both ways and their per-pulse difference, and writes
`results/` (CSV per check, summary.json) and `figures/` (offset per pulse over time, both ways; histogram of
the difference; pulse-interval plot with the kill marked). Tested on synthetic logs and on the 2026-10-05
rig recording (video + heartbeat, no ADC). Gate: Juan reviews the test output.

**Phase 4b: the bench run (Juan on the laptop, about 30 minutes).** Checklist written in Phase 4a:
1. Clock server chip green; phone with the Sleeve app connected to it; the heartbeat line wired to the LED
   (in view of both cameras) and to the sleeve ADC channel (D3).
2. GUI: start the heartbeat at 2-4 s (about 20 pulses a minute).
3. Phone: start the sleeve recording. GUI: start the video recording. Record 5 minutes.
4. Kill the GUI in Task Manager (End task). Note the time. Wait 30 s: LED keeps blinking.
5. Reopen the GUI: "found running". Start a new video recording. Record 5 minutes.
6. Stop the video recording, stop the sleeve recording, stop the heartbeat from the GUI.
7. Save `sleeve-clock.ps1 status -Json` before step 2 and after step 6.
8. Copy to cortex: heartbeat jsonl + console log, both video folders (avi + metadata csv), the .tha, the
   clock server log of the day, the two status JSONs.

**Phase 4c: analysis and report (cortex, about half a day).** Run the script on the session; report with the
validation-report skill as `docs/reports/2026-12-xx-heartbeat-gui-bench.html` in video_recording_gui.
Data and figures stay on cortex in
`/cdz/pesaranlab/agents/juan/satellite-video-acquisition/2026-12-xx-heartbeat-bench/` (README there), the
report links to them; nothing from the session goes into git. Gate: Juan reads the report, then
to-do item 4 is ticked with the report as evidence.

## Decisions for Juan

- **D1, gap tolerance. DECIDED (recommended):** every pulse-to-pulse gap <= max interval + 0.1 s, and none of the
  other records above. Alternative: + 1 s (only catches gross gaps).
- **D2, offset agreement. DECIDED (recommended).** Video times are quantized by the frame period (33 ms at 30 fps), so a single
  pulse can differ by up to about one frame. Recommended: median difference within +/- half a frame
  (16.7 ms at 30 fps) and 95 % of pulses within +/- one frame, per video file and camera. Alternative: a
  fixed +/- 5 ms on the median only (stricter; may fail on frame quantization alone).
- **D3, ADC wiring.** Which ADC channel carries the heartbeat on the bench, and is it the same rig as the
  phone-offsets calibration (LED + piezo + sleeve ADC)? Needed for `--channel` and the checklist.
