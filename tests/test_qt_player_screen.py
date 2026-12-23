"""Окно «Экран игрока»: меню, приватность, запуск и остановка. QT_QPA_PLATFORM=offscreen."""
import json
import os
import unittest
from http.client import HTTPConnection

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication

from battle_map_model import BattleMap
from entities import Attack, Enemy
from qt_app import MainWindow


def _app():
    return QApplication.instance() or QApplication([])


def _fighter(name, side, hp=20):
    enemy = Enemy(name, hp, 14, [Attack('Секира', 5, 1, 'd8', 3, 'рубящий')], side, speed=30)
    enemy.size = 'Средний'
    enemy.ability_scores = {'dex': 12, 'int': 10}
    enemy.ability_mods = {'dex': 1, 'int': 0}
    return enemy


class TestQtPlayerScreen(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def setUp(self):
        self.win = MainWindow()
        left = _fighter('Мира', 0, 18)
        right = _fighter('Орк', 1, 137)
        right.max_hp = 241
        right.hp = 137
        self.win.sides = [[left], [right]]
        self.win.side_names = ['Герои', 'Враги']
        self.win.battle_map = BattleMap(10, 8)
        self.win.battle_map.place(left, 1, 1)
        self.win.battle_map.place(right, 4, 2)
        self.win.battle_map.set_terrain(2, 2, 'wall')

    def tearDown(self):
        self.win.close()

    def test_menu_starts_with_broadcast_off(self):
        view = [action.text() for action in self.win.menu_view.actions()]
        self.assertIn('Экран игрока (веб)…', view)
        self.assertIsNone(self.win.player_server)
        self.assertFalse(self.win._player_label.isVisible())
        self.assertEqual(self.win.crit_mode.currentData(), 'double_all')
        dialog = self.win.show_player_screen()
        self.assertEqual(dialog.objectName(), 'player_screen_dialog')
        self.assertFalse(dialog.isModal())
        self.assertTrue(dialog.show_ally_hp.isChecked())
        self.assertFalse(dialog.show_enemy_hp.isChecked())
        self.assertTrue(dialog.show_initiative.isChecked())
        self.assertTrue(dialog.show_log.isChecked())
        self.assertEqual(dialog.status.text(), 'Трансляция выключена')

    def test_privacy_toggle_and_start_stop(self):
        dialog = self.win.show_player_screen()
        dialog.port.setValue(0)
        dialog.show_enemy_hp.setChecked(False)
        dialog.show_log.setChecked(False)
        self.assertFalse(self.win.player_privacy['show_log'])
        dialog.start_broadcast()
        server = self.win.player_server
        self.assertIsNotNone(server)
        self.assertTrue(server.running())
        self.assertGreater(server.port, 0)
        self.assertIn(str(server.port), self.win._player_label.text())
        self.assertTrue(dialog.local_url.text().startswith('http://127.0.0.1:'))
        self.assertIn('cloudflared tunnel', dialog.tunnel_hint.text())
        server.flush()

        conn = HTTPConnection('127.0.0.1', server.port, timeout=3)
        conn.request('GET', '/api/state')
        resp = conn.getresponse()
        payload = json.loads(resp.read().decode('utf-8'))
        conn.close()
        self.assertEqual(resp.status, 200)
        enemy = next(tok for tok in payload['tokens'] if tok['name'] == 'Орк')
        self.assertNotIn('hp', enemy)
        self.assertEqual(payload['log'], [])
        blob = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn('137', blob)

        dialog.show_enemy_hp.setChecked(True)
        QApplication.processEvents()
        self.win.notify_player_screen(immediate=True)
        server.flush()
        conn = HTTPConnection('127.0.0.1', server.port, timeout=3)
        conn.request('GET', '/api/state')
        resp = conn.getresponse()
        payload = json.loads(resp.read().decode('utf-8'))
        conn.close()
        enemy = next(tok for tok in payload['tokens'] if tok['name'] == 'Орк')
        self.assertEqual(enemy['hp'], 137)

        dialog.stop_broadcast()
        self.assertIsNone(self.win.player_server)
        self.assertEqual(dialog.status.text(), 'Трансляция выключена')
        self.assertFalse(self.win._player_label.isVisible())

    def test_auto_round_publishes_active_turn_when_broadcasting(self):
        dialog = self.win.show_player_screen()
        dialog.port.setValue(0)
        dialog.start_broadcast()
        server = self.win.player_server
        self.assertTrue(server.running())
        seen = []
        original = self.win._on_auto_turn

        def spy(attacker):
            original(attacker)
            seen.append(server.snapshot().get('active_id'))

        self.win._on_auto_turn = spy
        self.win.run_round()
        self.assertTrue(seen)
        self.assertTrue(all(seen))
        self.assertIsNone(self.win._player_actor)
        dialog.stop_broadcast()
