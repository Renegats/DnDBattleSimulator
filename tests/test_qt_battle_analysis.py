"""Окно «Разбор боя»: сборка и переход по ходам. QT_QPA_PLATFORM=offscreen."""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication, QSlider

from battle_map_model import BattleMap
from entities import Attack, Enemy
from qt_app import MainWindow
from qt_battle_analysis import BattleAnalysisWindow


def _app():
    return QApplication.instance() or QApplication([])


def _fighter(name, side, hp=20, ac=14):
    enemy = Enemy(name, hp, ac, [Attack('Меч', 5, 1, 'd8', 3, 'рубящий')], side, speed=30)
    enemy.ability_scores = {'dex': 12, 'int': 10}
    enemy.ability_mods = {'dex': 1, 'int': 0}
    return enemy


class TestQtBattleAnalysis(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def _window_with_pair(self):
        win = MainWindow()
        left = _fighter('Альфа', 0)
        right = _fighter('Бета', 1, hp=12, ac=12)
        win.sides = [[left], [right]]
        win.side_names = ['Алые', 'Синие']
        win.ignore_sides = {}
        win.battle_map = BattleMap(16, 8)
        win.battle_map.place(left, 0, 0)
        win.battle_map.place(right, 3, 0)
        win.log_panel.set_roster(win.sides, win.side_names)
        win.map_view.rebuild(win.battle_map, win.sides, None)
        return win, left, right

    def test_window_builds_and_navigates_turns(self):
        win, _left, _right = self._window_with_pair()
        try:
            win.run_round()
            self.assertTrue(win.tracer.turns)
            dialog = BattleAnalysisWindow(win)
            dialog.reload()
            self.assertIsInstance(dialog.slider, QSlider)
            self.assertGreaterEqual(dialog.turn_count(), 1)
            dialog.goto_turn(0)
            first = dialog.turn_label.text()
            self.assertIn('Раунд', first)
            self.assertIn('Ход', first)
            if dialog.turn_count() > 1:
                dialog.btn_next.click()
                self.assertNotEqual(dialog.turn_label.text(), first)
                dialog.btn_prev.click()
                self.assertEqual(dialog._index, 0)
            dialog.btn_last.click()
            self.assertEqual(dialog._index, dialog.turn_count() - 1)
            dialog.btn_first.click()
            self.assertEqual(dialog._index, 0)
            dialog.tabs.setCurrentIndex(1)
            self.assertEqual(dialog.tabs.tabText(1), 'Сводка')
            self.assertTrue(dialog.summary_text.toPlainText())
            dialog.close()
        finally:
            win.close()

    def test_log_click_opens_analysis_on_that_turn(self):
        win, _left, _right = self._window_with_pair()
        try:
            win.run_round()
            attack = next(event for event in win.battle_events if event.kind == 'attack')
            win.on_log_entry(attack)
            window = win._analysis_window
            self.assertIsNotNone(window)
            self.assertTrue(window.isVisible())
            turn = window.turns()[window._index]
            self.assertEqual(turn.get('round'), attack.round)
            if attack.actor:
                self.assertEqual(turn.get('actor'), attack.actor)
        finally:
            if getattr(win, '_analysis_window', None) is not None:
                win._analysis_window.close()
            win.close()

    def test_open_analysis_from_main_window(self):
        win, _left, _right = self._window_with_pair()
        try:
            win.run_round()
            win.open_analysis()
            self.assertIsNotNone(win._analysis_window)
            self.assertTrue(win._analysis_window.isVisible())
            self.assertGreaterEqual(win._analysis_window.turn_count(), 1)
        finally:
            if getattr(win, '_analysis_window', None) is not None:
                win._analysis_window.close()
            win.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
