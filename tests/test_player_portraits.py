"""Портреты на экране игрока: ключ в снимке, файл по HTTP, без base64 в SSE."""
import json
import os
import tempfile
import unittest
from http.client import HTTPConnection
from types import SimpleNamespace
from unittest import mock

from battle_map_model import BattleMap
from entities import Attack, Enemy
from player_screen import PlayerScreenServer, serialize_player_state
import portraits


# 1×1 PNG.
PNG_1X1 = (
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
    b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf'
    b'\xc0\x00\x00\x00\x03\x00\x01\x00\x05\xfe\xd4\xef\x00\x00\x00\x00IEND\xaeB`\x82'
)


def _hero(name, side, army_type=None):
    enemy = Enemy(name, 20, 14, [Attack('Секира', 5, 1, 'd8', 3, 'рубящий')], side)
    enemy.size = 'Средний'
    enemy.army_type = army_type
    enemy.ability_scores = {'dex': 12}
    enemy.ability_mods = {'dex': 1}
    return enemy


class TestPlayerPortraits(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.index = os.path.join(self.tmp.name, 'portraits.json')
        self.cache = os.path.join(self.tmp.name, 'cache')
        os.makedirs(self.cache, exist_ok=True)
        self.image = os.path.join(self.cache, 'orc.png')
        with open(self.image, 'wb') as handle:
            handle.write(PNG_1X1)
        with open(self.index, 'w', encoding='utf-8') as handle:
            json.dump({
                'орк': {
                    'urls': ['https://example.test/orc.png'],
                    'index': 0,
                }
            }, handle)
        self.patchers = [
            mock.patch.object(portraits, 'INDEX_FILE', self.index),
            mock.patch.object(portraits, 'CACHE_DIR', self.cache),
            mock.patch.object(portraits, '_cache_path', lambda url: self.image),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _source(self, with_portrait=True):
        hero = _hero('Мира', 0)
        foe = _hero('Орк 1', 1, army_type='орк' if with_portrait else None)
        battle = BattleMap(8, 6)
        battle.place(hero, 1, 1)
        battle.place(foe, 3, 1)
        return SimpleNamespace(
            sides=[[hero], [foe]],
            side_names=['Герои', 'Враги'],
            battle_map=battle,
            battle_events=[],
            round_no=1,
            _manual_actor=hero,
            map_view=None,
        ), hero, foe

    def test_snapshot_carries_portrait_key_not_image_bytes(self):
        source, _hero_e, foe = self._source(True)
        state = serialize_player_state(source)
        token = next(item for item in state['tokens'] if item['name'] == 'Орк 1')
        self.assertTrue(token['portrait'])
        blob = json.dumps(state, ensure_ascii=False)
        self.assertNotIn('data:image', blob)
        self.assertNotIn(PNG_1X1[:8].decode('latin1'), blob)
        bare = next(item for item in state['tokens'] if item['name'] == 'Мира')
        self.assertIsNone(bare['portrait'])
        self.assertEqual(portraits.local_path_for_enemy(foe), self.image)

    def test_http_serves_cached_portrait_and_page_draws_it(self):
        source, _h, _f = self._source(True)
        state = serialize_player_state(source)
        key = next(item['portrait'] for item in state['tokens'] if item['portrait'])
        server = PlayerScreenServer(port=0, heartbeat_sec=30, debounce_sec=0)
        server.start()
        self.addCleanup(server.stop)
        server.publish(state, debounce=False)
        conn = HTTPConnection('127.0.0.1', server.port, timeout=3)
        self.addCleanup(conn.close)
        conn.request('GET', f'/api/portrait/{key}')
        resp = conn.getresponse()
        body = resp.read()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader('Content-Type'), 'image/png')
        self.assertIn('immutable', resp.getheader('Cache-Control'))
        self.assertEqual(body, PNG_1X1)

        conn.request('GET', '/')
        page = conn.getresponse()
        html = page.read().decode('utf-8')
        self.assertEqual(page.status, 200)
        self.assertIn('/api/portrait/', html)
        self.assertIn('drawCover', html)
        self.assertIn('tok.portrait', html)
        self.assertIn('clipToken', html)

        conn.request('GET', '/api/portrait/missing')
        missing = conn.getresponse()
        missing.read()
        self.assertEqual(missing.status, 404)

    def test_missing_portrait_stays_null_and_state_stays_small(self):
        source, _h, _f = self._source(False)
        state = serialize_player_state(source)
        self.assertTrue(all(token['portrait'] is None for token in state['tokens']))
        first = json.dumps(state, ensure_ascii=False, separators=(',', ':'))
        source.round_no = 2
        second = json.dumps(serialize_player_state(source), ensure_ascii=False,
                            separators=(',', ':'))
        self.assertLess(abs(len(first) - len(second)), 40)

    def test_map_background_endpoint(self):
        bg = os.path.join(self.tmp.name, 'bg.png')
        with open(bg, 'wb') as handle:
            handle.write(PNG_1X1)
        server = PlayerScreenServer(port=0, heartbeat_sec=30)
        server.start()
        self.addCleanup(server.stop)
        server.set_map_background(bg)
        conn = HTTPConnection('127.0.0.1', server.port, timeout=3)
        self.addCleanup(conn.close)
        conn.request('GET', '/api/map-background')
        resp = conn.getresponse()
        body = resp.read()
        self.assertEqual(resp.status, 200)
        self.assertEqual(body, PNG_1X1)


if __name__ == '__main__':
    unittest.main()
