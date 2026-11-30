"""satellite/status_panel_logic.py: overall line, REC badge, Details lines (no Qt)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "satellite"))
import status_panel_logic as sp  # noqa: E402


class OverallTests(unittest.TestCase):
    def test_green_when_no_problem_and_grey_never_decides(self):
        rows = [("A", "green", "x"), ("B", "grey", "not known")]
        self.assertEqual(sp.overall_line(rows, "fine"), ("green", "fine"))

    def test_red_beats_orange_and_first_of_a_level_wins(self):
        rows = [("A", "orange", "slow"), ("B", "red", "dead"), ("C", "red", "also dead")]
        self.assertEqual(sp.overall_line(rows, "fine"), ("red", "B: dead"))
        self.assertEqual(sp.overall_line(rows[:1], "fine"), ("orange", "A: slow"))


class BadgeAndTitleTests(unittest.TestCase):
    def test_badge_and_elapsed(self):
        self.assertEqual(sp.rec_badge(83), "● REC 00:01:23")
        self.assertEqual(sp.rec_badge(3725.9), "● REC 01:02:05")
        self.assertEqual(sp.fmt_elapsed(-4), "00:00:00")

    def test_title(self):
        self.assertEqual(sp.window_title("Satellite cameras", True), "● REC Satellite cameras")
        self.assertEqual(sp.window_title("Satellite cameras", False), "Satellite cameras")

    def test_details_title(self):
        self.assertEqual(sp.details_title(False, 0), "Details ▸")
        self.assertEqual(sp.details_title(True, 3), "Details ▾ (3)")


class DetailLinesTests(unittest.TestCase):
    ROWS = [("Receiver", "red", "not reachable"), ("Camera 2", "orange", "sat1 · no frames from sat_cam2 (x)")]

    def test_label_message_one_line_each(self):
        out = sp.detail_lines([("Receiver", "ConnectionError: refused\nsecond line")], self.ROWS)
        self.assertEqual(out, ["Receiver: ConnectionError: refused | second line"])

    def test_empty_duplicate_and_row_repeats_are_dropped(self):
        items = [("Settings", None), ("Settings", ""), ("Clock log", "unreachable"), ("Clock log", "unreachable"),
                 ("Camera 2", "no frames from sat_cam2 (x)"), ("Receiver", "not reachable")]
        self.assertEqual(sp.detail_lines(items, self.ROWS), ["Clock log: unreachable"])

    def test_long_message_cut_and_line_limit(self):
        out = sp.detail_lines([("A", "x" * 1000)], [])
        self.assertEqual(len(out[0]), len("A: ") + sp.DETAIL_LINE_CHARS)
        self.assertTrue(out[0].endswith("…"))
        many = [("L%d" % i, "m") for i in range(30)]
        self.assertEqual(len(sp.detail_lines(many, [])), sp.DETAIL_MAX_LINES)
        self.assertEqual(sp.detail_lines(many, [])[0], "L0: m")


if __name__ == "__main__":
    unittest.main()



class IndicatorBoxTest(unittest.TestCase):
    def test_title_counts(self):
        rows = [("a", "green", ""), ("b", "green", ""), ("c", "orange", ""), ("d", "grey", "")]
        self.assertEqual(sp.indicators_title(False, rows), "Indicators ▸ · 2 ok · 1 needs attention")
        self.assertEqual(sp.indicators_title(True, rows[:2]), "Indicators ▾ · 2 ok")
        self.assertEqual(sp.indicators_title(False, [("a", "red", ""), ("b", "orange", "")]),
                         "Indicators ▸ · 2 need attention")
        self.assertEqual(sp.indicators_title(False, []), "Indicators ▸")

    def test_two_columns_fill_left_first(self):
        self.assertEqual(sp.two_column_cells(7), [(0, 0), (1, 0), (2, 0), (3, 0), (0, 1), (1, 1), (2, 1)])
        self.assertEqual(sp.two_column_cells(2), [(0, 0), (0, 1)])
        self.assertEqual(sp.two_column_cells(0), [])
