"""След решений ИИ, снимки хода и сводка Monte Carlo."""
import random
import unittest

from battle_map_model import BattleMap
from battle_round import ManualAction, run_round
from battle_strategies import AggressiveStrategy
from decision_engine import DecisionEngine
from decision_trace import TRACE_AGGREGATE, TRACE_FULL, BattleTracer, summarize_events
from entities import Attack, Enemy
from monte_carlo import run_batch, snapshot_from_sides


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


def goblin(name, *, hp=7, speed=0):
    unit = Enemy(name, hp, 15, [shortbow()], 0, speed=speed,
                 rng=ScriptedRng([2] * 20))
    unit.size = 'Малый'
    unit.strategy = AggressiveStrategy()
    unit.ability_scores = {'dex': 14, 'int': 10}
    unit.ability_mods = {'dex': 2, 'int': 0}
    return unit


def _engine(mode=TRACE_FULL):
    engine = DecisionEngine()
    engine.tracer = BattleTracer(mode)
    return engine


class TestDecisionTrace(unittest.TestCase):

    def test_giant_multiattack_records_kill_move_and_retarget(self):
        battle_map = BattleMap(20, 16)
        foe = giant()
        first = goblin('A1')
        second = goblin('A2')
        battle_map.place(foe, 5, 5)
        battle_map.place(first, 8, 5)
        battle_map.place(second, 12, 5)
        engine = _engine()
        result = run_round(
            [[first, second], [foe]], ['Гоблины', 'Великаны'], {}, battle_map,
            engine, auto_move=True, rng=random.Random(1), round_no=1)
        self.assertFalse(first.alive)
        self.assertFalse(second.alive)
        giant_turns = [turn for turn in engine.tracer.turns if turn['actor'] == foe.name]
        self.assertTrue(giant_turns)
        turn = giant_turns[0]
        self.assertGreaterEqual(len(turn['strikes']), 2)
        names = [strike.get('target') for strike in turn['strikes'] if strike.get('attack')]
        self.assertIn('A1', names)
        self.assertIn('A2', names)
        notes = ' '.join(strike.get('note') or '' for strike in turn['strikes'])
        moved = (turn.get('movement') or {}).get('used_ft') or 0
        self.assertTrue(
            moved > 0 or 'перемест' in notes or 'новая цель' in notes,
            f'ожидали движение или перенацеливание, notes={notes!r} moved={moved}')
        self.assertTrue(turn.get('snapshot'))
        snap_names = {row['name'] for row in turn['snapshot']['creatures']}
        self.assertEqual(snap_names, {'A1', 'A2', foe.name})
        start_hp = {row['name']: row['hp'] for row in turn['snapshot']['creatures']}
        self.assertEqual(start_hp['A1'], 7)
        self.assertTrue(any(event.kind == 'attack' for event in result.events))

    def test_out_of_reach_candidate_has_reason(self):
        battle_map = BattleMap(24, 12)
        foe = giant(speed=10)
        near = goblin('Близкий')
        far = goblin('Далёкий')
        battle_map.place(foe, 2, 2)
        battle_map.place(near, 5, 2)
        battle_map.place(far, 20, 2)
        engine = _engine()
        run_round(
            [[near, far], [foe]], ['Гоблины', 'Великаны'], {}, battle_map,
            engine, auto_move=True, rng=random.Random(2), round_no=1)
        turn = next(item for item in engine.tracer.turns if item['actor'] == foe.name)
        far_rows = [row for row in turn.get('target_candidates') or []
                    if row.get('target') == 'Далёкий']
        self.assertTrue(far_rows)
        reason = far_rows[0].get('reject') or ''
        self.assertTrue(reason, 'у дальней цели должна быть причина отказа')
        self.assertTrue(
            any(token in reason for token in (
                'досягаем', 'скорост', 'футах', 'фт', 'доступн')),
            reason)
        self.assertFalse(far_rows[0].get('chosen'))

    def test_snapshot_replay_keeps_start_positions(self):
        battle_map = BattleMap(16, 10)
        left = goblin('Орк', hp=20, speed=30)
        right = goblin('Гоблин', hp=20, speed=30)
        left.side = 0
        right.side = 1
        battle_map.place(left, 1, 1)
        battle_map.place(right, 6, 1)
        engine = _engine()
        run_round([[left], [right]], ['А', 'Б'], {}, battle_map, engine,
                  rng=random.Random(3), round_no=1)
        self.assertTrue(engine.tracer.turns)
        first = engine.tracer.turns[0]
        snap = engine.tracer.snapshot_at(0)
        self.assertEqual(snap['width'], 16)
        positions = {row['name']: row['pos'] for row in snap['creatures']}
        self.assertEqual(positions[first['actor']], first['snapshot']['creatures'][
            next(i for i, row in enumerate(first['snapshot']['creatures'])
                 if row['name'] == first['actor'])]['pos'])
        self.assertIsNotNone(positions['Орк'])
        self.assertIsNotNone(positions['Гоблин'])
        dumped = engine.tracer.dump()
        restored = BattleTracer(TRACE_FULL)
        restored.load(dumped)
        self.assertEqual(len(restored.turns), len(engine.tracer.turns))
        self.assertEqual(restored.snapshot_at(0)['creatures'][0]['hp'],
                         snap['creatures'][0]['hp'])

    def test_manual_turn_is_marked_without_ai_candidates(self):
        battle_map = BattleMap(12, 8)
        hero = goblin('Герой', hp=20, speed=30)
        foe = goblin('Враг', hp=20, speed=30)
        hero.side = 0
        foe.side = 1
        battle_map.place(hero, 1, 1)
        battle_map.place(foe, 2, 1)
        engine = _engine()

        def controller(attacker, _side):
            if attacker is hero:
                return ManualAction('attack', attack=hero.attacks[0], target=foe)
            return ManualAction('auto')

        run_round([[hero], [foe]], ['А', 'Б'], {}, battle_map, engine,
                  rng=random.Random(4), round_no=1, controller=controller)
        manual = [turn for turn in engine.tracer.turns if turn.get('manual')]
        self.assertTrue(manual)
        self.assertEqual(manual[0]['actor'], 'Герой')
        self.assertFalse(manual[0].get('target_candidates'))
        self.assertIn('ручн', (manual[0].get('chosen') or {}).get('reason', '').lower())

    def test_monte_carlo_collects_aggregates_without_full_turns(self):
        left = Enemy('Орк', 30, 13, [Attack('Секира', 5, 1, 'd8', 3, 'рубящий')], 0, speed=30)
        right = Enemy('Гоблин', 20, 12, [Attack('Кинжал', 4, 1, 'd6', 2, 'колющий')], 1, speed=30)
        for enemy, dex in ((left, 12), (right, 14)):
            enemy.ability_scores = {'dex': dex, 'int': 10}
            enemy.ability_mods = {'dex': (dex - 10) // 2, 'int': 0}
            enemy.strategy = AggressiveStrategy()
        battle = BattleMap(10, 6)
        battle.place(left, 0, 0)
        battle.place(right, 1, 0)
        snap = snapshot_from_sides([[left], [right]], ['Орки', 'Гоблины'], battle)
        report = run_batch(snap, battles=4, seed=7, max_rounds=6, workers=1)
        self.assertEqual(report.battles_done, 4)
        analysis = report.analysis or {}
        self.assertGreaterEqual(analysis.get('battles', 0), 4)
        self.assertGreater(analysis.get('attacks', 0), 0)
        self.assertIn('miss_rate_by_side', analysis)
        self.assertIn('overkill', analysis)
        self.assertIn('damage_by_round', analysis)
        engine = DecisionEngine()
        engine.explain = False
        engine.tracer = BattleTracer(TRACE_AGGREGATE)
        run_round([[left], [right]], ['Орки', 'Гоблины'], {}, battle, engine,
                  rng=random.Random(8), round_no=1, quiet=True)
        self.assertEqual(engine.tracer.turns, [])
        self.assertGreaterEqual(engine.tracer.aggregates.get('turns', 0), 1)

    def test_summarize_events_counts_misses_and_overkill(self):
        from combat_log import CombatEvent, DamagePart
        events = [
            CombatEvent(kind='attack', result='miss', actor='Орк', actor_side=0,
                        round=1, damages=[]),
            CombatEvent(kind='attack', result='hit', actor='Орк', actor_side=0,
                        round=1, hp_before=3, hp_after=0,
                        damages=[DamagePart('рубящий', 10, 10)]),
            CombatEvent(kind='out_of_reach', actor='Орк', actor_side=0, round=1),
        ]
        summary = summarize_events(events)
        self.assertEqual(summary['misses'], 1)
        self.assertEqual(summary['overkill'], 7)
        self.assertEqual(summary['movement_limited'], 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
