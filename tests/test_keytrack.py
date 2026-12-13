"""On-timeline keyframe track: hit testing, drag clamps and signals."""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from fa.ui.keytrack import BAND_HEIGHT, BAND_TOP, KeyframeTrack


def press(x, y=BAND_TOP + BAND_HEIGHT / 2):
    point = QPointF(x, y)
    return QMouseEvent(QEvent.Type.MouseButtonPress, point, point,
                       Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)


def move(x, y=BAND_TOP + BAND_HEIGHT / 2):
    point = QPointF(x, y)
    return QMouseEvent(QEvent.Type.MouseMove, point, point,
                       Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)


def release(x, y=BAND_TOP + BAND_HEIGHT / 2):
    point = QPointF(x, y)
    return QMouseEvent(QEvent.Type.MouseButtonRelease, point, point,
                       Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                       Qt.KeyboardModifier.NoModifier)


def double_click(x, y=BAND_TOP + BAND_HEIGHT / 2):
    point = QPointF(x, y)
    return QMouseEvent(QEvent.Type.MouseButtonDblClick, point, point,
                       Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)


class KeyframeTrackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.widget = KeyframeTrack()
        self.widget.resize(600, 34)
        self.widget.set_track("x", [
            {"t": 1.0, "v": 0.2, "ease": "linear"},
            {"t": 3.0, "v": 0.8, "ease": "ease_in"},
        ], duration=4.0, fps=10, frame=0)
        self.selected, self.moved, self.seeks, self.adds = [], [], [], []
        self.finished = []
        self.widget.keySelected.connect(lambda prop, i: self.selected.append((prop, i)))
        self.widget.keyMoved.connect(
            lambda prop, i, t: self.moved.append((prop, i, t)))
        self.widget.dragFinished.connect(lambda: self.finished.append(True))
        self.widget.seekRequested.connect(self.seeks.append)
        self.widget.addRequested.connect(self.adds.append)
        self.addCleanup(self.widget.deleteLater)

    def key(self, index):
        return self.widget.keys()[index]

    def test_hit_testing_and_key_x_track_the_duration(self):
        self.assertAlmostEqual(self.widget.key_x(0), 110 + (600 - 128) * 0.25)
        self.assertAlmostEqual(self.widget.key_x(1), 110 + (600 - 128) * 0.75)
        self.assertIsNone(self.widget.key_x(5))
        self.assertEqual(self.widget.key_index_at(self.widget.key_x(1)), 1)
        self.assertEqual(self.widget.key_index_at(self.widget.key_x(0)), 0)
        self.assertEqual(self.widget.key_index_at(self.widget.key_x(0), 0), -1)

    def test_press_selects_a_key(self):
        self.widget.mousePressEvent(press(self.widget.key_x(1)))
        self.assertEqual(self.selected, [("x", 1)])
        self.assertEqual(self.widget.selected_index(), 1)

    def test_drag_retimes_a_key_and_stops_at_the_next_key(self):
        first = self.widget.key_x(0)
        self.widget.mousePressEvent(press(first))
        self.widget.mouseMoveEvent(move(first + 400))
        self.widget.mouseReleaseEvent(release(first + 400))
        self.assertTrue(self.finished)
        self.assertGreaterEqual(len(self.moved), 1)
        prop, index, seconds = self.moved[-1]
        self.assertEqual((prop, index), ("x", 0))
        self.assertLess(seconds, 3.0, "a key must not pass its right neighbour")
        self.assertGreater(seconds, 2.9)
        self.assertAlmostEqual(self.widget.keys()[0]["t"], seconds)

    def test_drag_clamps_at_zero_and_duration(self):
        self.widget.mousePressEvent(press(self.widget.key_x(0)))
        self.widget.mouseMoveEvent(move(-500))
        self.widget.mouseReleaseEvent(release(-500))
        self.assertAlmostEqual(self.moved[-1][2], 0.0)
        last = self.widget.key_x(1)
        self.widget.mousePressEvent(press(last))
        self.widget.mouseMoveEvent(move(5000))
        self.widget.mouseReleaseEvent(release(5000))
        self.assertAlmostEqual(self.moved[-1][2], 4.0)
        self.assertAlmostEqual(self.widget.keys()[1]["t"], 4.0)

    def test_click_on_empty_space_seeks(self):
        self.widget.mousePressEvent(press(self.widget.key_x(0) + 40))
        self.assertEqual(self.selected, [])
        self.assertEqual(len(self.seeks), 1)
        self.assertGreaterEqual(self.seeks[0], 0)

    def test_double_click_on_empty_space_adds_a_key(self):
        self.widget.mouseDoubleClickEvent(double_click(self.widget.key_x(0) + 40))
        self.assertEqual(len(self.adds), 1)
        self.assertGreater(self.adds[0], 1.0)
        self.assertLess(self.adds[0], 3.0)
        self.widget.mouseDoubleClickEvent(double_click(self.widget.key_x(1)))
        self.assertEqual(len(self.adds), 1, "double-clicking a key adds nothing")

    def test_empty_track_paints_and_negative_duration_is_safe(self):
        self.widget.set_track("", [], duration=4.0, fps=10)
        self.widget.set_track("", [], duration=-5)
        self.assertEqual(self.widget.keys(), [])
        self.widget.resize(320, 34)
        image = self.widget.grab()
        self.assertFalse(image.isNull())
        self.widget.mousePressEvent(press(200))
        self.assertEqual(len(self.seeks), 1)
        self.widget.set_track("y", [{"t": 99, "v": 1}], duration=4.0)
        self.assertAlmostEqual(self.widget.keys()[0]["t"], 4.0)


if __name__ == "__main__":
    unittest.main()
