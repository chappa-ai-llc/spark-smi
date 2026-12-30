"""The live loop's keys and timing: a y/N prompt comes before every other key
(#38), and a key press redraws the held sample instead of taking one (#39)."""
import curses
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spark_smi import app, fabtest, knobs, tasks  # noqa: E402

PAGE_UI = {2: "knob_ui", 4: "fab_ui", 5: "task_ui"}


class Screen:
    """A curses window that hands out scripted keys, then 'q' until it ends."""

    def __init__(self, keys, size=(50, 120)):
        self.keys, self.size = list(keys), size

    def getch(self):
        return self.keys.pop(0) if self.keys else ord("q")

    def getmaxyx(self):
        return self.size

    def __getattr__(self, name):
        return lambda *a, **k: None


class FakeState:
    settings_note, sampled_at, rate = None, None, 1.0
    graphs, history, preset, view3 = "auto", None, "auto", "map+graphs"

    def __init__(self, page):
        self.page = page

    def drop_held(self):
        pass


def cluster_ctx():
    agg, ui = mock.Mock(), mock.Mock()
    agg.get_views.return_value, agg.members = [], []
    ui.drilldown = False
    return {"name": "c", "aggregator": agg, "ui": ui}


def run(page, keys, size=(50, 120), arm=True):
    """Runs main_loop with a prompt armed on `page` before the first key.
    Returns (state, was it confirmed, is it still armed)."""
    state, seen = FakeState(page), {}

    def draw(*_a, **kw):
        if "ui" not in seen:
            seen["ui"] = kw[PAGE_UI[page]]
            seen["ui"].confirming = arm

    confirmed = mock.Mock(return_value=None)
    quiet = mock.patch.multiple(curses, start_color=mock.DEFAULT, use_default_colors=mock.DEFAULT,
                                curs_set=mock.DEFAULT)
    with quiet, mock.patch.object(app, "_init_curses_colors", return_value={}), \
            mock.patch.object(app, "render_dashboard", draw), \
            mock.patch.object(app, "save_settings"), \
            mock.patch.object(knobs.KnobUI, "confirm_yes", confirmed), \
            mock.patch.object(fabtest.FabTestUI, "confirm_yes", confirmed), \
            mock.patch.object(tasks.TaskUI, "confirm_yes", confirmed):
        app.main_loop(Screen(keys, size), state, 1.0, cluster_ctx())
    return state, confirmed.called, seen["ui"].confirming


class PromptFirst(unittest.TestCase):
    def test_every_other_key_only_cancels(self):
        keys = [ord(c) for c in "nN12345qtucTgLsSvPCMRX?+- ekaof/m"]
        keys += [27, 9, 10, curses.KEY_UP, curses.KEY_LEFT, curses.KEY_RESIZE]
        for page in PAGE_UI:
            for key in keys:
                with self.subTest(page=page, key=key):
                    state, confirmed, armed = run(page, [key])
                    self.assertFalse(armed)
                    self.assertFalse(confirmed)
                    self.assertEqual(state.page, page)

    def test_y_after_a_cancel_does_nothing(self):
        for page in PAGE_UI:
            self.assertFalse(run(page, [ord("n"), ord("y")])[1], page)

    def test_y_confirms(self):
        for page in PAGE_UI:
            for key in "yY":
                self.assertTrue(run(page, [ord(key)])[1], (page, key))

    def test_keys_work_without_a_prompt(self):
        self.assertEqual(run(2, [ord("1")], arm=False)[0].page, 1)

    def test_too_small_to_draw(self):
        self.assertFalse(run(5, [ord("y")], size=(5, 20))[1])
        self.assertEqual(run(5, [ord("1")], size=(5, 20), arm=False)[0].page, 5)


class HeldSample(unittest.TestCase):
    def setUp(self):
        self.state = app.State.__new__(app.State)
        self.state.rate, self.state.hold_samples = 1.0, True
        self.state.sampled_at = self.state._held = None
        self.taken = 0
        self.now = 100.0

        def take():
            self.taken += 1
            return {"nics": [1, 2], "n": self.taken}
        self.state._take_sample = take
        patch = mock.patch.object(app.time, "monotonic", lambda: self.now)
        patch.start()
        self.addCleanup(patch.stop)

    def test_one_sample_per_interval(self):
        self.assertEqual(self.state.sample()["n"], 1)
        self.now += 0.4
        self.assertEqual(self.state.sample()["n"], 1)
        self.now += 0.6
        self.assertEqual(self.state.sample()["n"], 2)

    def test_the_page_cannot_change_the_held_sample(self):
        self.state.sample()["nics"] = []
        self.assertEqual(self.state.sample()["nics"], [1, 2])

    def test_dropped_after_a_write(self):
        self.state.sample()
        self.state.drop_held()
        self.assertEqual(self.state.sample()["n"], 2)

    def test_snapshot_mode_always_samples(self):
        self.state.hold_samples = False
        self.state.sample()
        self.assertEqual(self.state.sample()["n"], 2)

    def test_next_due(self):
        due = app._next_due
        self.assertEqual(due(10.0, 10.0, 1.0, 10.3), 11.0)      # sampling time is not added
        self.assertEqual(due(10.6, 10.0, 1.0, 10.6), 11.0)      # a key redraw keeps the tick
        self.assertEqual(due(10.0, None, 1.0, 10.1), 11.0)      # a page without samples
        self.assertEqual(due(10.0, 3.0, 1.0, 10.1), 11.0)       # an old one does not spin
        self.assertAlmostEqual(due(10.0, 10.0, 0.1, 10.3), 10.35)   # keys are still read


if __name__ == "__main__":
    unittest.main()
