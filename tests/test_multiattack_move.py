"""Мультиатака делит движение между ударами, как в D&D 5e.

Если первая атака убила цель или рядом никого нет, существо тратит оставшуюся
скорость, подходит к следующей цели и продолжает оставшиеся удары. Когда
скорости не хватает или дойти нельзя, оставшиеся атаки не выполняются.
"""
import random
import unittest

from battle_map_model import BattleMap
from battle_round import run_round
from battle_strategies import AggressiveStrategy
from decision_engine import DecisionEngine
from entities import Attack, Enemy


class ScriptedRng:
    def __init__(self, rolls):
        self._rolls = list(rolls)
        self._i = 0

    def randint(self, a, b):
        if self._i >= len(self._rolls):
            return b if b >= a else a
        value = self._rolls[self._i]
        self._i += 1
        return value


def greataxe():
    return Attack('Секира', 20, 3, 'd12', 6, 'рубящий', range_ft=10)


def shortbow():
    return Attack('Короткий лук', -20, 1, 'd6', 2, 'колющий', range_ft=80)


def giant(*, speed=40, hp=138):
    unit = Enemy('Морозный великан', hp, 15, [greataxe()], 1, speed=speed,
                 rng=ScriptedRng([18, 12, 12, 12] * 8))
    unit.size = 'Огромный'
    unit.multiattack = [{'attack': 'Секира', 'count': 2}]
    unit.strategy = AggressiveStrategy()
    unit.ability_scores = {'dex': 9, 'int': 9}
    unit.ability_mods = {'dex': -1, 'int': -1}
    return unit


def goblin(name, *, hp=7):
    unit = Enemy(name, hp, 15, [shortbow()], 0, speed=0,
                 rng=ScriptedRng([2] * 20))
    unit.size = 'Малый'
    unit.strategy = AggressiveStrategy()
    unit.ability_scores = {'dex': 14, 'int': 10}
    unit.ability_mods = {'dex': 2, 'int': 0}
    return unit


def attacks_by(log, actor):
    return [line for line in log.splitlines()
            if line.startswith(f'{actor} →') and 'Секира' in line]


def moves_by(result, actor):
    return [event for event in result.events
            if event.kind == 'move' and event.actor == actor]


class TestMultiattackMoveSplit(unittest.TestCase):

    def _round(self, battle_map, sides, *, auto_move=True, seed=1):
        return run_round(
            sides, ['Гоблины', 'Великаны'], {}, battle_map, DecisionEngine(),
            auto_move=auto_move, rng=random.Random(seed), round_no=1)

    def test_kills_first_then_moves_and_hits_second(self):
        battle_map = BattleMap(20, 16)
        foe = giant()
        first = goblin('A1')
        second = goblin('A2')
        battle_map.place(foe, 5, 5)
        battle_map.place(first, 8, 5)
        battle_map.place(second, 12, 5)
        self.assertEqual(battle_map.distance_ft(foe, first), 5.0)
        self.assertGreater(battle_map.distance_ft(foe, second), 10.0)

        result = self._round(battle_map, [[first, second], [foe]])
        log = result.text

        self.assertFalse(first.alive)
        self.assertFalse(second.alive)
        self.assertEqual(len(attacks_by(log, foe.name)), 2)
        self.assertTrue(moves_by(result, foe.name))
        self.assertLessEqual(foe.moved_ft, foe.speed)
        self.assertLessEqual(battle_map.distance_ft(foe, second), 10.0)
        self.assertNotIn('не может достать', log)

    def test_already_in_reach_still_chases_after_kill(self):
        """Как раунд 4: великан уже достаёт первую цель и раньше останавливался."""
        battle_map = BattleMap(20, 16)
        foe = giant()
        first = goblin('A11')
        second = goblin('A7')
        battle_map.place(foe, 4, 4)
        battle_map.place(first, 7, 5)
        battle_map.place(second, 12, 5)
        self.assertLessEqual(battle_map.distance_ft(foe, first), 10.0)
        self.assertGreater(battle_map.distance_ft(foe, second), 10.0)

        result = self._round(battle_map, [[first, second], [foe]])
        self.assertFalse(first.alive)
        self.assertFalse(second.alive)
        self.assertEqual(len(attacks_by(result.text, foe.name)), 2)
        self.assertTrue(moves_by(result, foe.name))
        self.assertGreater(foe.moved_ft, 0)
        self.assertLessEqual(foe.moved_ft, 40)

    def test_stops_when_remaining_speed_cannot_reach_second(self):
        battle_map = BattleMap(20, 16)
        foe = giant(speed=5)
        first = goblin('A1')
        second = goblin('A2')
        battle_map.place(foe, 5, 5)
        battle_map.place(first, 8, 5)
        battle_map.place(second, 14, 5)
        self.assertGreater(battle_map.distance_ft(foe, second), 15.0)

        result = self._round(battle_map, [[first, second], [foe]])
        self.assertFalse(first.alive)
        self.assertTrue(second.alive)
        self.assertEqual(second.hp, 7)
        self.assertEqual(len(attacks_by(result.text, foe.name)), 1)
        self.assertLessEqual(foe.moved_ft, 5)

    def test_stops_when_second_target_is_unreachable(self):
        battle_map = BattleMap(16, 8)
        foe = giant(speed=40)
        first = goblin('A1')
        second = goblin('A2')
        battle_map.place(foe, 1, 2)
        battle_map.place(first, 4, 2)
        battle_map.place(second, 12, 2)
        for y in range(8):
            battle_map.set_terrain(8, y, 'wall')

        result = self._round(battle_map, [[first, second], [foe]])
        self.assertFalse(first.alive)
        self.assertTrue(second.alive)
        self.assertEqual(len(attacks_by(result.text, foe.name)), 1)
        self.assertLessEqual(foe.moved_ft, foe.speed)
        giant_x = battle_map.get_pos(foe)[0]
        self.assertLess(giant_x, 8)

    def test_second_target_already_in_reach_does_not_need_move(self):
        battle_map = BattleMap(16, 12)
        foe = giant()
        first = goblin('A1')
        second = goblin('A2')
        battle_map.place(foe, 4, 4)
        battle_map.place(first, 7, 4)
        battle_map.place(second, 7, 6)
        self.assertLessEqual(battle_map.distance_ft(foe, first), 10.0)
        self.assertLessEqual(battle_map.distance_ft(foe, second), 10.0)

        result = self._round(battle_map, [[first, second], [foe]])
        self.assertFalse(first.alive)
        self.assertFalse(second.alive)
        self.assertEqual(len(attacks_by(result.text, foe.name)), 2)
        self.assertEqual(foe.moved_ft, 0)
        self.assertFalse(moves_by(result, foe.name))

    def test_auto_move_off_does_not_chase_between_attacks(self):
        battle_map = BattleMap(20, 16)
        foe = giant()
        first = goblin('A1')
        second = goblin('A2')
        battle_map.place(foe, 5, 5)
        battle_map.place(first, 8, 5)
        battle_map.place(second, 12, 5)

        result = self._round(
            battle_map, [[first, second], [foe]], auto_move=False)
        self.assertFalse(first.alive)
        self.assertTrue(second.alive)
        self.assertEqual(len(attacks_by(result.text, foe.name)), 1)
        self.assertEqual(foe.moved_ft, 0)

    def test_difficult_terrain_can_exhaust_remaining_speed(self):
        battle_map = BattleMap(18, 8)
        foe = giant(speed=10)
        first = goblin('A1')
        second = goblin('A2')
        battle_map.place(foe, 2, 2)
        battle_map.place(first, 5, 2)
        battle_map.place(second, 12, 2)
        for x in range(6, 12):
            for y in range(8):
                battle_map.set_terrain(x, y, 'difficult')
        self.assertLessEqual(battle_map.distance_ft(foe, first), 10.0)
        self.assertGreater(battle_map.distance_ft(foe, second), 10.0)

        result = self._round(battle_map, [[first, second], [foe]])
        self.assertFalse(first.alive)
        self.assertTrue(second.alive)
        self.assertEqual(len(attacks_by(result.text, foe.name)), 1)
        self.assertLessEqual(foe.moved_ft, 10)

    def test_approach_then_split_remaining_movement(self):
        battle_map = BattleMap(24, 16)
        foe = giant(speed=40)
        first = goblin('A1')
        second = goblin('A2')
        battle_map.place(foe, 10, 12)
        battle_map.place(first, 10, 7)
        battle_map.place(second, 10, 2)

        result = self._round(battle_map, [[first, second], [foe]])
        self.assertFalse(first.alive)
        self.assertFalse(second.alive)
        self.assertEqual(len(attacks_by(result.text, foe.name)), 2)
        self.assertGreaterEqual(len(moves_by(result, foe.name)), 1)
        self.assertLessEqual(foe.moved_ft, 40)
        self.assertGreater(foe.moved_ft, 0)

    def test_movement_budget_never_exceeds_speed(self):
        battle_map = BattleMap(24, 16)
        foe = giant(speed=25)
        first = goblin('A1')
        second = goblin('A2')
        third = goblin('A3')
        battle_map.place(foe, 10, 10)
        battle_map.place(first, 10, 5)
        battle_map.place(second, 4, 5)
        battle_map.place(third, 16, 5)

        self._round(battle_map, [[first, second, third], [foe]])
        self.assertLessEqual(foe.moved_ft, 25)
        self.assertGreaterEqual(foe.moved_ft, 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
