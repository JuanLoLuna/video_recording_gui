"""satellite/webcam_frame_gaps.py: parsing of v4l2-ctl capture lines and the frame-loss summary."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "satellite"))
import webcam_frame_gaps as wfg  # noqa: E402

P = 1 / 30


def frames(seqs_and_slots, size=100):
    """(seq, slot) pairs -> frames at ts = slot * period."""
    return [(s, size, 1000.0 + k * P) for s, k in seqs_and_slots]


def test_parse_dqbuf_reads_real_v4l2_ctl_lines():
    lines = [
        "cap dqbuf: 2 seq:      2 bytesused: 201344 ts: 336803.125640 field: None (ts-monotonic, ts-src-soe)",
        "cap dqbuf: 3 seq:      3 bytesused: 200480 ts: 336803.157591 delta: 31.951 ms field: None",
        "<<<<<<<<<< 30.00 fps",
        "cap dqbuf: 0 seq:     92 bytesused: 377952 ts:",          # cut line: skipped
    ]
    assert wfg.parse_dqbuf(lines) == [(2, 201344, 336803.125640), (3, 200480, 336803.157591)]


def test_no_gaps():
    s = wfg.summarize(frames([(i, i) for i in range(301)]), 30)
    assert s["gaps"] == 0 and s["lost_frames"] == 0 and s["dropped_by_driver"] == 0
    assert abs(s["fps"] - 30) < 1e-6


def test_gap_with_sequence_jump_counts_as_dropped_by_driver():
    f = frames([(0, 0), (1, 1), (3, 3), (4, 4)])           # seq 2 started, then dropped
    s = wfg.summarize(f, 30)
    assert (s["gaps"], s["dropped_by_driver"], s["missing_from_webcam"], s["lost_frames"]) == (1, 1, 0, 1)
    assert s["seq_jumps"] == 1


def test_gap_without_sequence_jump_counts_as_missing_from_webcam():
    f = frames([(0, 0), (1, 1), (2, 4), (3, 5)])           # two frame times empty, sequence continuous
    s = wfg.summarize(f, 30)
    assert (s["gaps"], s["dropped_by_driver"], s["missing_from_webcam"], s["lost_frames"]) == (1, 0, 2, 2)
    assert round(s["longest_gap_ms"]) == 100


def test_warmup_frames_are_left_out():
    f = frames([(0, 0), (2, 2)] + [(i, i) for i in range(3, 200)])   # drop inside the first 0.1 s only
    assert wfg.summarize(f, 30, warmup_s=0.0)["gaps"] == 1
    assert wfg.summarize(f, 30, warmup_s=0.5)["gaps"] == 0


def test_too_few_frames():
    assert "error" in wfg.summarize(frames([(0, 0)]), 30)
