"""Инициатива 5e: один бросок на бой, сброс на новое столкновение."""
import os
import random
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from battle_map_model import BattleMap
from battle_round import (living_initiative, reset_sides_initiative, run_round)
from battle_strategies import AggressiveStrategy
from decision_engine import DecisionEngine
from entities import Attack, Enemy
from monte_carlo import run_one, snapshot_from_sides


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


def unit(name, side, *, hp=40, ac=18, dex=10, rng=None):
    enemy = Enemy(name, hp, ac, [Attack('Топор', 5, 1, 'd8', 3, 'рубящий')],
                  side, speed=30, rng=rng)
    enemy.strategy = AggressiveStrategy()
    enemy.size = 'Средний'
    enemy.ability_scores = {'dex': dex, 'int': 10}
    enemy.ability_mods = {'dex': (dex - 10) // 2, 'int': 0}
    return enemy


def init_line(log):
    return next(row for row in log.splitlines() if row.startswith('Инициатива:'))


class TestFixedInitiative(unittest.TestCase):

    def test_second_round_keeps_order_and_does_not_reroll(self):
        left = unit('Ранний', 0, dex=10, hp=80)
        right = unit('Поздний', 1, dex=10, hp=80)
        sides = [[left], [right]]
        engine = DecisionEngine()
        first_rng = ScriptedRng([18, 2, 4, 1] + [10, 3] * 8)
        _outcome, log1 = run_round(
            sides, ['А', 'Б'], {}, None, engine, auto_move=False,
            rng=first_rng, round_no=1)
        line1 = init_line(log1)
        self.assertEqual(left.initiative_score, 18)
        self.assertEqual(right.initiative_score, 4)
        self.assertLess(line1.index('Ранний'), line1.index('Поздний'))

        second_rng = ScriptedRng([10, 3] * 8)
        _outcome, log2 = run_round(
            sides, ['А', 'Б'], {}, None, engine, auto_move=False,
            rng=second_rng, round_no=2)
        line2 = init_line(log2)
        self.assertEqual(line1, line2)
        self.assertEqual(left.initiative_score, 18)
        self.assertEqual(right.initiative_score, 4)
        reuse = ScriptedRng([])
        living_initiative(sides, rng=reuse)
        self.assertEqual(reuse._i, 0, 'повторный порядок не должен тратить кости инициативы')

    def test_living_initiative_reuses_previous_roll(self):
        left = unit('А', 0)
        right = unit('Б', 1)
        first = living_initiative([[left], [right]], rng=ScriptedRng([12, 1, 7, 2]))
        second_rng = ScriptedRng([20, 20, 1, 1])
        second = living_initiative([[left], [right]], rng=second_rng)
        self.assertEqual([row.enemy.name for row in first],
                         [row.enemy.name for row in second])
        self.assertEqual([row.total for row in first], [row.total for row in second])
        self.assertEqual(second_rng._i, 0)

    def test_reset_clears_unlocked_and_keeps_manual(self):
        locked = unit('Фикс', 0)
        locked.initiative_score = 22
        locked.initiative_locked = True
        rolled = unit('Бросок', 1)
        rolled.initiative_score = 9
        rolled.initiative_locked = False
        rolled.initiative_natural = 9
        reset_sides_initiative([[locked], [rolled]], keep_locked=True)
        self.assertEqual(locked.initiative_score, 22)
        self.assertTrue(locked.initiative_locked)
        self.assertIsNone(rolled.initiative_score)
        self.assertFalse(rolled.initiative_locked)

        rng = ScriptedRng([5, 3])
        order = living_initiative([[locked], [rolled]], rng=rng)
        self.assertEqual([row.enemy.name for row in order], ['Фикс', 'Бросок'])
        self.assertEqual(rolled.initiative_score, 5)
        self.assertEqual(rng._i, 2)

    def test_manual_score_survives_later_rounds(self):
        first = unit('Герой', 0, hp=80)
        first.initiative_score = 25
        first.initiative_locked = True
        second = unit('Враг', 1, hp=80)
        engine = DecisionEngine()
        _outcome, log1 = run_round(
            [[first], [second]], ['А', 'Б'], {}, None, engine,
            auto_move=False, rng=ScriptedRng([3, 1] + [8, 2] * 6), round_no=1)
        self.assertIn('Герой (25)', init_line(log1))
        later = ScriptedRng([8, 2] * 6)
        _outcome, log2 = run_round(
            [[first], [second]], ['А', 'Б'], {}, None, engine,
            auto_move=False, rng=later, round_no=2)
        self.assertEqual(first.initiative_score, 25)
        self.assertTrue(first.initiative_locked)
        self.assertIn('Герой (25)', init_line(log2))
        reuse = ScriptedRng([])
        living_initiative([[first], [second]], rng=reuse)
        self.assertEqual(reuse._i, 0)

    def test_newcomer_without_score_rolls_once(self):
        left = unit('Старый', 0, hp=80)
        right = unit('Цель', 1, hp=80)
        engine = DecisionEngine()
        run_round([[left], [right]], ['А', 'Б'], {}, None, engine,
                  auto_move=False, rng=ScriptedRng([15, 1, 6, 2] + [9, 2] * 6),
                  round_no=1)
        newbie = unit('Новичок', 0, hp=80)
        sides = [[left, newbie], [right]]
        rng = ScriptedRng([11, 4] + [9, 2] * 8)
        _outcome, log = run_round(
            sides, ['А', 'Б'], {}, None, engine, auto_move=False,
            rng=rng, round_no=2)
        self.assertEqual(left.initiative_score, 15)
        self.assertEqual(right.initiative_score, 6)
        self.assertEqual(newbie.initiative_score, 11)
        self.assertIn('Новичок (11)', init_line(log))
        self.assertGreaterEqual(rng._i, 2)

    def test_monte_carlo_resets_unlocked_initiative_each_battle(self):
        left = unit('Орк', 0, hp=30, ac=14)
        right = unit('Гоблин', 1, hp=30, ac=13)
        left.initiative_score = 30
        left.initiative_locked = False
        right.initiative_score = 1
        right.initiative_locked = False
        battle = BattleMap(8, 6)
        battle.place(left, 0, 0)
        battle.place(right, 2, 0)
        snap = snapshot_from_sides([[left], [right]], ['Орки', 'Гоблины'], battle)
        row = run_one(snap, seed=7, max_rounds=2)
        self.assertIn(row.outcome, ('victory', 'draw', 'timeout'))
        # Исходный снимок не меняется, а прогон не обязан сохранить старые числа.
        self.assertEqual(snap['sides'][0][0]['initiative_score'], 30)
        again = run_one(snap, seed=7, max_rounds=2)
        self.assertEqual(again.winner, row.winner)
        self.assertEqual([(c.hp, c.dealt) for c in again.creatures],
                         [(c.hp, c.dealt) for c in row.creatures])

    def test_monte_carlo_keeps_locked_manual_initiative(self):
        left = unit('Вожак', 0, hp=40, ac=16)
        right = unit('Страж', 1, hp=12, ac=10)
        left.initiative_score = 28
        left.initiative_locked = True
        right.initiative_score = 2
        right.initiative_locked = True
        battle = BattleMap(8, 6)
        battle.place(left, 0, 0)
        battle.place(right, 1, 0)
        snap = snapshot_from_sides([[left], [right]], ['А', 'Б'], battle)
        rng = random.Random(3)
        from monte_carlo import spawn_scene
        from rng_channel import bound
        with bound(rng):
            sides, names, ignore, battle_map = spawn_scene(snap, rng)
            reset_sides_initiative(sides, keep_locked=True)
            self.assertEqual(sides[0][0].initiative_score, 28)
            self.assertTrue(sides[0][0].initiative_locked)
            order = living_initiative(sides, rng=ScriptedRng([]))
        self.assertEqual(order[0].enemy.name, 'Вожак')
        self.assertEqual(order[0].total, 28)


if __name__ == '__main__':
    unittest.main()
