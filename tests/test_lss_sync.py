"""Команды LSS, защита от петель, автобой и Monte Carlo."""
import os
import tempfile
import unittest
from unittest import mock

from entities import Attack, Enemy
from lss_api import LssClient, TokenStore
from lss_sync import LssSync, block_commands, commands_blocked, set_active_sync
from monte_carlo import run_batch, snapshot_from_sides
from battle_map_model import BattleMap


CHAR_ID = '654000000000000000000002'


def _hero():
    enemy = Enemy('Мира', 20, 16, [Attack('Меч', 5, 1, 'd8', 3)], 0)
    enemy.lss_character_id = CHAR_ID
    enemy.hp = 16
    return enemy


class TestCommandGuards(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        store = TokenStore(os.path.join(self.tmp.name, 's.json'))
        self.client = LssClient(store)
        self.client.save_session({
            'access_token': 'tok',
            'refresh_token': 'aaaaaaaaaaaaaaaaaaaaaaaa.' + ('b' * 43),
            'room_id': '654000000000000000000001',
            'room_code': 'Ab3kP9',
            'expires_at': 9_999_999_999,
        })
        self.sent = []
        self.sync = LssSync(self.client)
        self.sync.send_action_async = lambda cid, action: self.sent.append((cid, action)) or 'req'
        set_active_sync(self.sync)

    def tearDown(self):
        set_active_sync(None)
        self.tmp.cleanup()

    def test_damage_and_heal_send_commands(self):
        hero = _hero()
        hero.take_damage(5)
        hero.heal(2)
        kinds = [item[1]['type'] for item in self.sent]
        self.assertEqual(kinds, ['health.damage', 'health.heal'])
        self.assertEqual(self.sent[0][1]['amount'], 5)
        self.assertEqual(self.sent[1][0], CHAR_ID)

    def test_sse_apply_does_not_echo_command(self):
        hero = _hero()
        sides = [[hero]]
        payload = {
            'characterId': CHAR_ID,
            'freshness': 'current',
            'snapshot': {
                'characterId': CHAR_ID,
                'name': 'Мира',
                'hp': {'current': 9, 'max': 20, 'temp': 0},
                'ac': 16,
            },
        }
        self.sync.apply_character_to_battle(sides, payload)
        self.assertEqual(hero.hp, 9)
        self.assertEqual(self.sent, [])
        hero.take_damage(1)
        self.assertEqual(self.sent[-1][1]['type'], 'health.damage')

    def test_loop_flag_blocks_during_apply(self):
        hero = _hero()
        self.sync._apply_remote.add(CHAR_ID)
        self.sync.handle_hp_change(hero, 'damage', 4, 16, 12)
        self.assertEqual(self.sent, [])

    def test_auto_and_monte_carlo_never_send(self):
        hero = _hero()
        with block_commands():
            self.assertTrue(commands_blocked())
            hero.take_damage(3)
        self.assertEqual(self.sent, [])

        left = _hero()
        right = Enemy('Гоблин', 12, 13, [Attack('Кинжал', 4, 1, 'd6', 2)], 1)
        battle = BattleMap(8, 6)
        battle.place(left, 0, 0)
        battle.place(right, 1, 0)
        snap = snapshot_from_sides([[left], [right]], ['Герои', 'Враги'], battle)
        run_batch(snap, battles=2, seed=1, max_rounds=3, workers=1)
        self.assertEqual(self.sent, [])

    def test_unbound_creature_is_silent(self):
        goblin = Enemy('Гоблин', 7, 13, [Attack('Кинжал', 4, 1, 'd6', 2)], 1)
        goblin.take_damage(2)
        self.assertEqual(self.sent, [])

    def test_roll_and_spell_dedup(self):
        seen = []
        self.sync.on_event = lambda kind, payload: seen.append(kind)
        roll = {'id': 'roll-1', 'characterId': CHAR_ID, 'roll': {'total': 12},
                'originRequestId': 'req-1'}
        self.sync.handle_sse('roll', roll)
        self.sync.handle_sse('roll', roll)
        self.sync.handle_sse('spell.cast', {
            'id': 'cast-1', 'characterId': CHAR_ID,
            'spell': {'id': 'bless', 'name': 'Благословение', 'level': 1,
                      'castLevel': 1, 'payment': 'spells'},
            'rolls': [],
        })
        self.sync.handle_sse('spell.cast', {
            'id': 'cast-1', 'characterId': CHAR_ID,
            'spell': {'id': 'bless', 'name': 'Благословение', 'level': 1,
                      'castLevel': 1, 'payment': 'spells'},
            'rolls': [],
        })
        self.assertEqual(seen.count('roll'), 1)
        self.assertEqual(seen.count('spell.cast'), 1)

    def test_rejected_command_does_not_raise(self):
        events = []
        self.sync.on_event = lambda kind, payload: events.append((kind, payload))
        self.sync.send_action_async = LssSync.send_action_async.__get__(self.sync, LssSync)

        def boom(*_args, **_kwargs):
            from lss_api import LssError
            raise LssError('unavailable', status=403)

        self.client.post_command = boom
        self.sync.send_commands = True
        request_id = self.sync.send_action_async(CHAR_ID, {'type': 'health.damage', 'amount': 1})
        self.assertTrue(request_id)
        import time
        for _ in range(40):
            if events:
                break
            time.sleep(0.05)
        self.assertTrue(any(kind == 'error' for kind, _ in events))

    def test_add_or_update_does_not_duplicate(self):
        hero = _hero()
        sides = [[hero]]
        member = {'characterId': CHAR_ID, 'name': 'Мира Янтарная', 'color': '#FF9800'}
        state = {
            'characterId': CHAR_ID,
            'freshness': 'current',
            'snapshot': {
                'characterId': CHAR_ID, 'name': 'Мира Янтарная',
                'hp': {'current': 11, 'max': 20, 'temp': 0}, 'ac': 17,
                'catalog': {'attacks': [], 'skills': [], 'spells': []},
            },
        }
        enemy, created = self.sync.add_or_update(sides, member, state, side=0)
        self.assertFalse(created)
        self.assertIs(enemy, hero)
        self.assertEqual(hero.hp, 11)
        self.assertEqual(len(sides[0]), 1)
