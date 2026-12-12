"""Ручная инициатива: фиксация, переброс, порядок, карточка, список, undo.

Запускать с QT_QPA_PLATFORM=offscreen.
"""
import json
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QLineEdit, QPushButton

from battle_history import capture_battle
from battle_map_model import BattleMap
from battle_round import living_initiative, reroll_initiative, run_round
from decision_engine import DecisionEngine
from entities import Attack, Enemy
from factory import EnemyFactory
from qt_app import MainWindow


class ScriptedRng:
    def __init__(self, rolls):
        self._rolls = list(rolls)
        self._i = 0

    def randint(self, a, b):
        if self._i >= len(self._rolls):
            raise AssertionError(
                f'rng вызван {self._i + 1}-й раз, скрипт задан на {len(self._rolls)}')
        value = self._rolls[self._i]
        self._i += 1
        return value


def _app():
    return QApplication.instance() or QApplication([])


def _fighter(name, side, hp=30, speed=30):
    enemy = Enemy(name, hp, 14, [Attack('Секира', 5, 1, 'd12', 3, 'рубящий')], side,
                  speed=speed)
    enemy.ability_scores = {'dex': 12}
    enemy.ability_mods = {'dex': 1}
    enemy.size = 'Средний'
    return enemy


def _unit(name, side, dex=10):
    enemy = Enemy(name, 20, 14, [Attack('Топор', 5, 1, 'd8', 3, 'рубящий')], side)
    mod = (dex - 10) // 2
    enemy.ability_scores = {'dex': dex}
    enemy.ability_mods = {'dex': mod}
    enemy.strategy = enemy.strategy
    return enemy


def _baseline(win):
    win.history.clear()
    win._current = capture_battle(win)
    win._sync_history_actions()


def _rows(win):
    listing = win.initiative_list
    rows = []
    for index in range(listing.count()):
        item = listing.item(index)
        enemy = item.data(Qt.ItemDataRole.UserRole)
        widget = listing.itemWidget(item)
        edit = None if widget is None else widget.findChild(QLineEdit, 'init_value')
        rows.append((enemy, edit))
    return rows


class TestInitiativeRules(unittest.TestCase):

    def test_locked_score_sorts_first_and_does_not_consume_rng(self):
        locked = _unit('Фикс', 0, dex=10)
        locked.initiative_score = 25
        locked.initiative_locked = True
        other = _unit('Бросок', 1, dex=10)
        rng = ScriptedRng([4, 9])
        order = living_initiative([[locked], [other]], rng=rng)
        self.assertEqual([row.enemy.name for row in order], ['Фикс', 'Бросок'])
        self.assertEqual(order[0].total, 25)
        self.assertEqual(order[1].total, 4)
        self.assertEqual(rng._i, 2)
        self.assertTrue(locked.initiative_locked)
        self.assertFalse(other.initiative_locked)
        self.assertEqual(other.initiative_score, 4)

    def test_reroll_keeps_locked_until_reset(self):
        locked = _unit('Фикс', 0, dex=10)
        locked.initiative_score = 3
        locked.initiative_locked = True
        other = _unit('Бросок', 1, dex=14)
        rolled, kept = reroll_initiative([locked, other], rng=ScriptedRng([8, 2]))
        self.assertEqual([enemy.name for enemy in kept], ['Фикс'])
        self.assertEqual([enemy.name for enemy in rolled], ['Бросок'])
        self.assertEqual(locked.initiative_score, 3)
        self.assertEqual(other.initiative_score, 8 + 2)
        locked.initiative_locked = False
        rolled, kept = reroll_initiative([locked], rng=ScriptedRng([12, 1]))
        self.assertEqual(kept, [])
        self.assertEqual(locked.initiative_score, 12)
        self.assertFalse(locked.initiative_locked)

    def test_default_roll_still_spends_two_dice_each(self):
        sides = [[_unit('A', 0), _unit('B', 0)], [_unit('C', 1)]]
        rng = ScriptedRng([5, 1, 18, 1, 12, 1])
        order = living_initiative(sides, rng=rng)
        self.assertEqual([row.enemy.name for row in order], ['B', 'C', 'A'])
        self.assertEqual(rng._i, 6)
        self.assertTrue(all(not enemy.initiative_locked
                            for side in sides for enemy in side))

    def test_round_keeps_locked_order(self):
        first = _unit('Ранний', 0, dex=8)
        first.hp = first.max_hp = 80
        first.ac = 25
        first.initiative_score = 30
        first.initiative_locked = True
        second = _unit('Поздний', 1, dex=18)
        second.hp = second.max_hp = 80
        second.ac = 25
        _outcome, log = run_round(
            [[first], [second]], ['А', 'Б'], {}, None, DecisionEngine(),
            auto_move=False, rng=ScriptedRng([1, 1]))
        line = next(row for row in log.splitlines() if row.startswith('Инициатива:'))
        self.assertLess(line.index('Ранний'), line.index('Поздний'))
        self.assertIn('Ранний (30)', line)
        self.assertEqual(first.initiative_score, 30)
        self.assertTrue(first.initiative_locked)

    def test_roundtrip_keeps_manual_score_and_free_move(self):
        enemy = _unit('Хранитель', 0)
        enemy.initiative_score = 17
        enemy.initiative_locked = True
        enemy.initiative_natural = None
        enemy.initiative_tie = 0
        enemy.initiative_bonus = 2
        enemy.free_move = True
        restored = Enemy.from_dict(enemy.to_dict())
        self.assertEqual(restored.initiative_score, 17)
        self.assertTrue(restored.initiative_locked)
        self.assertIsNone(restored.initiative_natural)
        self.assertEqual(restored.initiative_bonus, 2)
        self.assertTrue(restored.free_move)
        legacy = enemy.to_dict()
        for key in ('initiative_score', 'initiative_locked', 'initiative_natural',
                    'initiative_tie', 'free_move'):
            legacy.pop(key, None)
        legacy_enemy = Enemy.from_dict(legacy)
        self.assertIsNone(legacy_enemy.initiative_score)
        self.assertFalse(legacy_enemy.initiative_locked)
        self.assertFalse(legacy_enemy.free_move)


class TestInitiativeUi(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def setUp(self):
        self._types = json.loads(json.dumps(EnemyFactory.CUSTOM_TYPES))

    def tearDown(self):
        EnemyFactory.CUSTOM_TYPES.clear()
        EnemyFactory.CUSTOM_TYPES.update(self._types)

    def _window(self):
        win = MainWindow()
        left = _fighter('Орк 3', 0)
        right = _fighter('Эльф 1', 1, hp=20)
        win.sides = [[left], [right]]
        win.side_names = ['Орки', 'Эльфы']
        win.ignore_sides = {}
        win.battle_map = BattleMap(16, 8)
        win.battle_map.place(left, 0, 0)
        win.battle_map.place(right, 1, 0)
        win.log_panel.set_roster(win.sides, win.side_names)
        win.rebuild_battle_lists()
        win.map_view.rebuild(win.battle_map, win.sides, None)
        win._refresh_initiative()
        _baseline(win)
        return win, left, right

    def _edit(self, win, enemy, text):
        row = next(item for item in _rows(win) if item[0] is enemy)
        edit = row[1]
        self.assertIsNotNone(edit)
        edit.setText(text)
        edit.editingFinished.emit()
        self._app.processEvents()

    def test_list_edit_resorts_locks_and_undoes(self):
        win, left, right = self._window()
        try:
            self.assertEqual(win.crit_mode.currentData(), 'double_all')
            names = [enemy.name for enemy, _edit in _rows(win)]
            self.assertEqual(names, ['Орк 3', 'Эльф 1'])
            self._edit(win, left, '5')
            self.assertEqual(left.initiative_score, 5)
            self.assertTrue(left.initiative_locked)
            self.assertEqual(left.initiative_bonus, 0)
            self._edit(win, right, '20')
            self.assertEqual([enemy.name for enemy, _edit in _rows(win)], ['Эльф 1', 'Орк 3'])
            self.assertEqual(win.history.undo_label(), 'инициатива: Эльф 1')
            win.do_undo()
            self.assertIsNone(right.initiative_score)
            self.assertFalse(right.initiative_locked)
            self.assertEqual(left.initiative_score, 5)
            win.do_undo()
            self.assertIsNone(left.initiative_score)
            win.do_redo()
            self.assertEqual(left.initiative_score, 5)
            self.assertTrue(left.initiative_locked)
        finally:
            win.close()

    def test_group_selection_sets_every_selected_score(self):
        win, left, right = self._window()
        try:
            win.set_selection([left, right], primary=right)
            _baseline(win)
            self._edit(win, left, '11')
            self.assertEqual(left.initiative_score, 11)
            self.assertEqual(right.initiative_score, 11)
            self.assertTrue(left.initiative_locked and right.initiative_locked)
            self.assertEqual(win.history.undo_label(), 'инициатива группы (2)')
            snap = capture_battle(win)
            stored = [enemy['initiative_score'] for side in snap['sides'] for enemy in side]
            self.assertEqual(stored, [11, 11])
            self.assertTrue(all(enemy['initiative_locked']
                                for side in snap['sides'] for enemy in side))
            win.do_undo()
            self.assertIsNone(left.initiative_score)
            self.assertIsNone(right.initiative_score)
        finally:
            win.close()

    def test_sheet_sets_score_without_losing_bonus(self):
        win, left, _right = self._window()
        try:
            sheet = win.open_creature_sheet([left])
            self.assertEqual(sheet.initiative.objectName(), 'sheet_init')
            sheet.initiative.setValue(2)
            sheet.init_score.setValue(18)
            self.assertTrue(sheet.init_lock.isChecked())
            self.assertTrue(sheet.apply_changes())
            self.assertEqual(left.initiative_bonus, 2)
            self.assertEqual(left.initiative_score, 18)
            self.assertTrue(left.initiative_locked)
            win.do_undo()
            self.assertEqual(left.initiative_bonus, 0)
            self.assertIsNone(left.initiative_score)
            self.assertFalse(left.initiative_locked)
            sheet.close()
        finally:
            win.close()

    def test_reroll_skips_locked_and_menu_exists(self):
        win, left, right = self._window()
        try:
            left.initiative_score = 15
            left.initiative_locked = True
            right._rng = ScriptedRng([10, 4])
            _baseline(win)
            self.assertEqual(win.act_reroll_all.objectName(), 'act_reroll_all')
            self.assertIsNotNone(win.findChild(QPushButton, 'reroll_initiative'))
            self.assertIsNotNone(win.findChild(QPushButton, 'reroll_initiative_selected'))
            win.reroll_all_initiative()
            self.assertEqual(left.initiative_score, 15)
            self.assertTrue(left.initiative_locked)
            self.assertEqual(right.initiative_score, 11)
            self.assertFalse(right.initiative_locked)
            self.assertEqual(win.history.undo_label(), 'переброс инициативы')
            win.set_initiative_lock([left], False)
            left._rng = ScriptedRng([6, 2])
            win.set_selection([left])
            win.reroll_selected_initiative()
            self.assertEqual(left.initiative_score, 7)
            self.assertFalse(left.initiative_locked)
            self.assertEqual(right.initiative_score, 11)
            menu = win.build_token_menu(right)
            texts = [action.text() for action in menu.actions()]
            self.assertIn('Инициатива', texts)
            self.assertIn('Свободное перемещение для этого существа', texts)
        finally:
            win.close()


if __name__ == '__main__':
    unittest.main()
