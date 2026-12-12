"""Свободное перемещение: режим, флаг токена, стены, undo. Автобой по скорости.

Запускать с QT_QPA_PLATFORM=offscreen.
"""
import json
import os
import random
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtCore import QEvent, QPointF, Qt
from PyQt6.QtGui import QKeySequence, QMouseEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

from battle_history import capture_battle
from battle_map_model import BattleMap
from entities import Attack, Enemy
from factory import EnemyFactory
from qt_app import MainWindow


def _app():
    return QApplication.instance() or QApplication([])


def _fighter(name, side, hp=40, speed=30, ac=14):
    enemy = Enemy(name, hp, ac, [Attack('Секира', 0, 1, 'd6', 0, 'рубящий')], side,
                  speed=speed)
    enemy.ability_scores = {'dex': 10}
    enemy.ability_mods = {'dex': 0}
    enemy.size = 'Средний'
    return enemy


def _baseline(win):
    win.history.clear()
    win._current = capture_battle(win)
    win._sync_history_actions()


def _drag(view, start, end):
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress, QPointF(start),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    move = QMouseEvent(
        QEvent.Type.MouseMove, QPointF(end),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier)
    release = QMouseEvent(
        QEvent.Type.MouseButtonRelease, QPointF(end),
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier)
    view.mousePressEvent(press)
    view.mouseMoveEvent(move)
    view.mouseReleaseEvent(release)


def _scene_point(view, cell_x, cell_y, grip='center'):
    cell = view.opts['cell']
    if grip == 'center':
        point = QPointF((cell_x + 0.5) * cell, (cell_y + 0.5) * cell)
    else:
        point = QPointF(cell_x * cell + 2, cell_y * cell + 2)
    return view.mapFromScene(point)


class TestFreeMove(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def setUp(self):
        self._types = json.loads(json.dumps(EnemyFactory.CUSTOM_TYPES))

    def tearDown(self):
        EnemyFactory.CUSTOM_TYPES.clear()
        EnemyFactory.CUSTOM_TYPES.update(self._types)

    def _window(self, speed=30):
        win = MainWindow()
        left = _fighter('Орк', 0, speed=speed)
        right = _fighter('Эльф', 1, speed=0, ac=25)
        win.sides = [[left], [right]]
        win.side_names = ['Орки', 'Эльфы']
        win.ignore_sides = {}
        win.battle_map = BattleMap(16, 8)
        win.battle_map.place(left, 0, 0)
        win.battle_map.place(right, 12, 0)
        win.log_panel.set_roster(win.sides, win.side_names)
        win.rebuild_battle_lists()
        win.map_view.rebuild(win.battle_map, win.sides, left, [left])
        win.selected = left
        win.selection = [left]
        win.show()
        self._app.processEvents()
        _baseline(win)
        return win, left, right

    def _drag_token(self, win, cell_x, cell_y):
        view = win.map_view
        start = _scene_point(view, 0, 0, 'center')
        end = _scene_point(view, cell_x, cell_y, 'corner')
        _drag(view, start, end)

    def test_mode_starts_off_and_has_shortcut(self):
        win, _left, _right = self._window()
        try:
            self.assertFalse(win.free_move_mode)
            self.assertFalse(win.free_walls)
            self.assertFalse(win.free_btn.isChecked())
            self.assertFalse(win.act_free_move.isChecked())
            self.assertEqual(win.act_free_move.shortcut(), QKeySequence('Ctrl+M'))
            self.assertEqual(win.crit_mode.currentData(), 'double_all')
            self.assertEqual(win._free_label.text(), '')
            win.set_free_move_mode(True)
            self.assertTrue(win.free_btn.isChecked())
            self.assertTrue(win.act_free_move.isChecked())
            self.assertIn('Свободное перемещение', win._free_label.text())
            self.assertNotIn('сквозь стены', win._free_label.text())
            win.set_free_walls(True)
            self.assertIn('сквозь стены', win._free_label.text())
            menu = win.build_token_menu(win.selected)
            action = next(item for item in menu.actions()
                          if item.objectName() == 'token_free_move')
            self.assertTrue(action.isCheckable())
            self.assertFalse(action.isChecked())
            action.trigger()
            self._app.processEvents()
            self.assertTrue(win.selected.free_move)
            self.assertEqual(win.history.undo_label(),
                             f'свободное перемещение: {win.selected.name}')
        finally:
            win.close()

    def test_speed_limit_holds_until_mode_or_flag(self):
        win, left, _right = self._window(speed=30)
        try:
            with mock.patch.object(QMessageBox, 'information',
                                    return_value=QMessageBox.StandardButton.Ok) as box:
                self._drag_token(win, 8, 0)
            self.assertTrue(box.called)
            self.assertEqual(win.battle_map.get_pos(left), (0, 0))
            self.assertEqual(left.moved_ft, 0)

            win.set_free_move_mode(True)
            _baseline(win)
            self._drag_token(win, 8, 0)
            self.assertEqual(win.battle_map.get_pos(left), (8, 0))
            self.assertEqual(left.moved_ft, 0)
            self.assertEqual(win.history.undo_label(), 'свободное перемещение Орк')
            win.do_undo()
            self.assertEqual(win.battle_map.get_pos(left), (0, 0))
            self.assertEqual(left.moved_ft, 0)
            win.do_redo()
            self.assertEqual(win.battle_map.get_pos(left), (8, 0))

            win.do_undo()
            win.set_free_move_mode(False)
            left.free_move = True
            _baseline(win)
            self._drag_token(win, 8, 0)
            self.assertEqual(win.battle_map.get_pos(left), (8, 0))
            self.assertEqual(left.moved_ft, 0)
            self.assertFalse(win.free_move_mode)
        finally:
            win.close()

    def test_walls_block_free_move_until_allowed(self):
        win, left, right = self._window()
        try:
            battle_map = BattleMap(8, 2)
            battle_map.place(left, 0, 0)
            battle_map.place(right, 5, 0)
            for x in range(8):
                battle_map.set_terrain(x, 1, 'wall')
            battle_map.set_terrain(1, 0, 'wall')
            win.battle_map = battle_map
            win.map_view.rebuild(battle_map, win.sides, left, [left])
            win.set_free_move_mode(True)
            _baseline(win)
            self._drag_token(win, 4, 0)
            self.assertEqual(battle_map.get_pos(left), (0, 0))
            self.assertEqual(left.moved_ft, 0)
            self.assertIn('стена', win.status.currentMessage())

            win.set_free_walls(True)
            self._drag_token(win, 4, 0)
            self.assertEqual(battle_map.get_pos(left), (4, 0))
            self.assertEqual(left.moved_ft, 0)
            self.assertNotEqual(battle_map.terrain_at(1, 0), None)
        finally:
            win.close()

    def test_group_drag_respects_walls_and_undo(self):
        win, left, right = self._window()
        try:
            mid = _fighter('Страж', 0)
            win.sides[0].append(mid)
            win.battle_map.place(mid, 0, 1)
            win.rebuild_battle_lists()
            win.set_free_move_mode(True)
            win.set_selection([left, mid], primary=left)
            win.map_view.rebuild(win.battle_map, win.sides, left, [left, mid])
            _baseline(win)
            self._drag_token(win, 4, 2)
            self.assertEqual(win.battle_map.get_pos(left), (4, 2))
            self.assertEqual(win.battle_map.get_pos(mid), (4, 3))
            self.assertEqual(left.moved_ft, 0)
            self.assertEqual(mid.moved_ft, 0)
            self.assertEqual(win.history.undo_label(), 'свободное перемещение группы (2)')
            win.do_undo()
            self.assertEqual(win.battle_map.get_pos(left), (0, 0))
            self.assertEqual(win.battle_map.get_pos(mid), (0, 1))

            for x in range(8):
                win.battle_map.set_terrain(x, 1, 'wall')
            win.battle_map.set_terrain(1, 0, 'wall')
            win.set_selection([left, mid], primary=left)
            _baseline(win)
            self._drag_token(win, 4, 0)
            self.assertEqual(win.battle_map.get_pos(left), (0, 0))
            self.assertEqual(win.battle_map.get_pos(mid), (0, 1))
            win.set_free_walls(True)
            self._drag_token(win, 4, 0)
            self.assertEqual(win.battle_map.get_pos(left), (4, 0))
            self.assertEqual(win.battle_map.get_pos(mid), (4, 1))
            self.assertEqual(left.moved_ft, 0)
        finally:
            win.close()

    def test_autobattle_still_uses_speed_and_walls(self):
        battle_map = BattleMap(8, 2)
        left = _fighter('Пеший', 0, speed=30)
        right = _fighter('Цель', 1, speed=0)
        left.free_move = True
        battle_map.place(left, 0, 0)
        battle_map.place(right, 6, 0)
        for x in range(8):
            battle_map.set_terrain(x, 1, 'wall')
        battle_map.set_terrain(1, 0, 'wall')
        battle_map.move_towards(left, right, 30, reach_ft=5)
        self.assertEqual(battle_map.get_pos(left), (0, 0))
        self.assertLessEqual(left.moved_ft, 30)
        self.assertNotEqual(battle_map.terrain_at(
            int(battle_map.get_pos(left)[0]), int(battle_map.get_pos(left)[1])), 'wall')

        win, mover, target = self._window(speed=30)
        try:
            field = BattleMap(8, 2)
            mover.free_move = True
            mover.speed = 30
            field.place(mover, 0, 0)
            field.place(target, 6, 0)
            for x in range(8):
                field.set_terrain(x, 1, 'wall')
            field.set_terrain(1, 0, 'wall')
            win.battle_map = field
            win.set_free_move_mode(True)
            win.set_free_walls(True)
            win.auto_move.setChecked(True)
            win.map_view.rebuild(field, win.sides, mover, [mover])
            random.seed(3)

            class Flat:
                def randint(self, a, b):
                    return 10 if b >= 10 else a

            mover._rng = Flat()
            target._rng = Flat()
            win.run_round()
            pos = field.get_pos(mover)
            self.assertEqual(pos, (0, 0))
            self.assertLessEqual(mover.moved_ft, mover.speed)
            self.assertNotEqual(field.terrain_at(int(pos[0]), int(pos[1])), 'wall')
        finally:
            win.close()


if __name__ == '__main__':
    unittest.main()
