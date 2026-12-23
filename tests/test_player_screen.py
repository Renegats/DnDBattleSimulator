"""Сериализация экрана игрока, приватность хитов и HTTP/SSE-сервер."""
import json
import socket
import threading
import time
import unittest
from http.client import HTTPConnection
from types import SimpleNamespace
from unittest import mock

from battle_map_model import BattleMap
from battle_round import run_round
from combat_log import CombatEvent
from conditions import apply_condition
from decision_engine import DecisionEngine
from entities import Attack, Enemy
from monte_carlo import run_batch, snapshot_from_sides
from player_screen import (HP_DOWN, HP_UNHARMED, HP_WOUNDED, PlayerScreenServer,
                           begin_batch, default_privacy, end_batch, hp_status,
                           serialize_player_state)


def _axe():
    return Attack('Секира', 5, 1, 'd8', 3, 'рубящий')


def _hero(name, side, hp, max_hp=None):
    enemy = Enemy(name, max_hp if max_hp is not None else hp, 15, [_axe()], side, speed=30)
    enemy.hp = hp
    enemy.alive = hp > 0
    enemy.size = 'Средний'
    enemy.ability_scores = {'dex': 12, 'int': 10}
    enemy.ability_mods = {'dex': 1, 'int': 0}
    enemy.initiative_score = 14 if side == 0 else 9
    return enemy


def _scene():
    hero = _hero('Мира', 0, 18, 20)
    foe = _hero('Орк', 1, 137, 241)
    foe.token_color = '#FF9800'
    apply_condition(foe, 'prone')
    battle = BattleMap(10, 8)
    battle.place(hero, 1, 1)
    battle.place(foe, 4, 2)
    battle.set_terrain(2, 2, 'wall')
    battle.set_terrain(3, 2, 'difficult')
    battle.set_terrain(3, 3, 'water')
    events = [
        CombatEvent(kind='round_start', round=1, text='Раунд 1'),
        CombatEvent(
            kind='attack', round=1, actor='Мира', target='Орк',
            actor_side=0, target_side=1, result='hit',
            hp_before=241, hp_after=137, max_hp=241,
            text='Мира → Орк (Секира: 18 vs AC 13) - ПОПАДАНИЕ! 8 урона (рубящий) (137/241)'),
    ]
    source = SimpleNamespace(
        sides=[[hero], [foe]],
        side_names=['Герои', 'Враги'],
        battle_map=battle,
        battle_events=events,
        round_no=1,
        _manual_actor=hero,
        map_view=None,
    )
    return source, hero, foe


def _read_sse_event(sock, timeout=3.0, *, skip_headers=False):
    sock.settimeout(timeout)
    buf = b''
    deadline = time.time() + timeout
    headers_done = not skip_headers
    while time.time() < deadline:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
        if not headers_done:
            split = buf.find(b'\r\n\r\n')
            if split < 0:
                continue
            buf = buf[split + 4:]
            headers_done = True
        if b'\n\n' in buf:
            parts = buf.split(b'\n\n')
            buf = parts[-1]
            for part in parts[:-1]:
                if b'event: state' in part and b'data: ' in part:
                    for line in part.split(b'\n'):
                        if line.startswith(b'data: '):
                            return json.loads(line[6:].decode('utf-8'))
    raise AssertionError(f'SSE не прислал state, буфер={buf!r}')


class TestPlayerPrivacy(unittest.TestCase):

    def test_hp_status_bands(self):
        self.assertEqual(hp_status(20, 20, True), HP_UNHARMED)
        self.assertEqual(hp_status(12, 20, True), HP_WOUNDED)
        self.assertEqual(hp_status(0, 20, False), HP_DOWN)

    def test_default_hides_enemy_hp_numbers(self):
        source, _hero_e, foe = _scene()
        state = serialize_player_state(source, default_privacy())
        blob = json.dumps(state, ensure_ascii=False)
        ally = next(tok for tok in state['tokens'] if tok['name'] == 'Мира')
        enemy = next(tok for tok in state['tokens'] if tok['name'] == 'Орк')
        self.assertEqual(ally['hp'], 18)
        self.assertEqual(ally['max_hp'], 20)
        self.assertNotIn('hp', enemy)
        self.assertNotIn('max_hp', enemy)
        self.assertEqual(enemy['hp_status'], HP_WOUNDED)
        self.assertNotIn('137', blob)
        self.assertNotIn('241', blob)
        self.assertEqual(enemy['color'], '#FF9800')
        self.assertTrue(any(item['kind'] == 'wall' for item in state['map']['terrain']))
        self.assertTrue(any(item['kind'] == 'water' for item in state['map']['terrain']))
        self.assertTrue(state['initiative'])
        self.assertTrue(state['log'])
        self.assertNotIn('137/241', blob)
        self.assertEqual(state['active_id'], ally['id'])
        self.assertTrue(foe.conditions)

    def test_auto_round_actor_highlights_without_manual_mode(self):
        source, hero, foe = _scene()
        source._manual_actor = None
        source._player_actor = foe
        state = serialize_player_state(source, default_privacy())
        enemy = next(tok for tok in state['tokens'] if tok['name'] == 'Орк')
        ally = next(tok for tok in state['tokens'] if tok['name'] == 'Мира')
        self.assertEqual(state['active_id'], enemy['id'])
        self.assertTrue(enemy['active'])
        self.assertFalse(ally['active'])
        source._player_actor = None
        idle = serialize_player_state(source, default_privacy())
        self.assertIsNone(idle['active_id'])

    def test_run_round_reports_each_turn_and_monte_carlo_skips_callback(self):
        source, hero, foe = _scene()
        seen = []
        run_round([[hero], [foe]], ['Герои', 'Враги'], {}, source.battle_map,
                  DecisionEngine(), round_no=1, on_turn=seen.append)
        self.assertGreaterEqual(len(seen), 1)
        self.assertTrue(all(actor in (hero, foe) for actor in seen))

        snapshot = snapshot_from_sides([[hero], [foe]], ['Герои', 'Враги'], source.battle_map)
        import monte_carlo
        with mock.patch.object(monte_carlo, 'run_round', wraps=monte_carlo.run_round) as wrapped:
            run_batch(snapshot, battles=1, seed=1, max_rounds=2, workers=1)
        self.assertTrue(wrapped.called)
        for call in wrapped.call_args_list:
            self.assertIsNone(call.kwargs.get('on_turn'))

    def test_privacy_flags_toggle_payload(self):
        source, _hero_e, _foe = _scene()
        shown = default_privacy()
        shown['show_enemy_hp'] = True
        shown['show_ally_hp'] = False
        shown['show_initiative'] = False
        shown['show_log'] = False
        state = serialize_player_state(source, shown)
        ally = next(tok for tok in state['tokens'] if tok['ally'])
        enemy = next(tok for tok in state['tokens'] if not tok['ally'])
        self.assertNotIn('hp', ally)
        self.assertEqual(enemy['hp'], 137)
        self.assertEqual(state['initiative'], [])
        self.assertEqual(state['log'], [])
        blob = json.dumps(state, ensure_ascii=False)
        self.assertNotIn('"hp": 18', blob)
        self.assertNotIn('"max_hp": 20', blob)


class TestPlayerServer(unittest.TestCase):

    def setUp(self):
        self.server = PlayerScreenServer(port=0, heartbeat_sec=30, debounce_sec=0.02)
        self.port = self.server.start()
        self.addCleanup(self.server.stop)

    def _conn(self):
        conn = HTTPConnection('127.0.0.1', self.port, timeout=3)
        self.addCleanup(conn.close)
        return conn

    def test_get_root_state_and_readonly(self):
        source, _h, _f = _scene()
        self.server.publish(serialize_player_state(source), debounce=False)
        conn = self._conn()
        conn.request('GET', '/')
        page = conn.getresponse()
        html = page.read().decode('utf-8')
        self.assertEqual(page.status, 200)
        self.assertIn('Экран игрока', html)
        self.assertNotIn('cdn.', html.lower())
        self.assertNotIn('https://', html)

        conn.request('GET', '/api/state')
        resp = conn.getresponse()
        payload = json.loads(resp.read().decode('utf-8'))
        self.assertEqual(resp.status, 200)
        self.assertEqual(payload['round'], 1)
        enemy = next(tok for tok in payload['tokens'] if tok['name'] == 'Орк')
        self.assertNotIn('hp', enemy)

        conn.request('POST', '/api/state', body=b'{}')
        denied = conn.getresponse()
        denied.read()
        self.assertEqual(denied.status, 405)

    def test_sse_pushes_live_update(self):
        source, hero, _f = _scene()
        self.server.publish(serialize_player_state(source), debounce=False)
        sock = socket.create_connection(('127.0.0.1', self.port), timeout=3)
        self.addCleanup(sock.close)
        sock.sendall(b'GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n')
        first = _read_sse_event(sock, skip_headers=True)
        self.assertEqual(first['round'], 1)
        self.assertGreaterEqual(self.server.viewer_count(), 1)

        hero.hp = 7
        source.round_no = 2
        self.server.publish(serialize_player_state(source), debounce=False)
        second = _read_sse_event(sock)
        self.assertEqual(second['round'], 2)
        ally = next(tok for tok in second['tokens'] if tok['name'] == 'Мира')
        self.assertEqual(ally['hp'], 7)

    def test_stop_releases_port_quickly(self):
        port = self.port
        started = time.time()
        self.server.stop()
        self.assertLess(time.time() - started, 2.0)
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('127.0.0.1', port))
        finally:
            probe.close()

    def test_busy_port_picks_another(self):
        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.bind(('127.0.0.1', 0))
        holder.listen(1)
        busy = holder.getsockname()[1]
        other = PlayerScreenServer(host='127.0.0.1', port=busy, heartbeat_sec=30)
        try:
            chosen = other.start()
            self.assertNotEqual(chosen, busy)
            conn = HTTPConnection('127.0.0.1', chosen, timeout=3)
            conn.request('GET', '/api/state')
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 200)
            conn.close()
        finally:
            other.stop()
            holder.close()


class TestPlayerScreenBatchMute(unittest.TestCase):

    def test_monte_carlo_does_not_push_events(self):
        server = PlayerScreenServer(port=0, heartbeat_sec=30, debounce_sec=0.01)
        server.start()
        self.addCleanup(server.stop)
        source, hero, foe = _scene()
        server.publish(serialize_player_state(source), debounce=False)

        sock = socket.create_connection(('127.0.0.1', server.port), timeout=3)
        self.addCleanup(sock.close)
        sock.sendall(b'GET /api/events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n')
        first = _read_sse_event(sock, skip_headers=True)
        self.assertEqual(first['round'], 1)

        snapshot = snapshot_from_sides([[hero], [foe]], ['Герои', 'Враги'], source.battle_map)
        received = []

        def listen():
            try:
                received.append(_read_sse_event(sock, timeout=1.2))
            except Exception:
                received.append(None)

        worker = threading.Thread(target=listen, daemon=True)
        begin_batch()
        try:
            worker.start()
            source.round_no = 9
            server.publish(serialize_player_state(source), debounce=False)
            run_batch(snapshot, battles=2, seed=1, max_rounds=3, workers=1)
            worker.join(timeout=2)
        finally:
            end_batch()
        self.assertTrue(received)
        self.assertIsNone(received[0])

        # После пакета отложенный снимок доходит до зрителя.
        later = _read_sse_event(sock, timeout=3)
        self.assertEqual(later['round'], 9)
