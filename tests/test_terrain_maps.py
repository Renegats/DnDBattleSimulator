"""Сохранение карты рельефа отдельно от сторон и встроенные шаблоны."""
import json
import os
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication

from battle_map_model import BattleMap
from entities import Attack, Enemy
from player_screen import serialize_player_state
from qt_app import MainWindow
from terrain_maps import (MAP_KIND, apply_map, capture_map, load_map, save_map,
                          template_list, template_map)
from types import SimpleNamespace


def _app():
    return QApplication.instance() or QApplication([])


def _fighter(name, side):
    enemy = Enemy(name, 20, 14, [Attack('Секира', 5, 1, 'd8', 3, 'рубящий')], side)
    enemy.size = 'Средний'
    return enemy


class TestTerrainMapFiles(unittest.TestCase):

    def test_save_and_load_keep_grid_without_sides(self):
        battle = BattleMap(10, 8)
        battle.set_terrain(1, 1, 'wall')
        battle.set_terrain(2, 2, 'difficult')
        battle.set_terrain(3, 3, 'water')
        battle.set_terrain(4, 4, 'half')
        payload = capture_map(battle, name='Засада', background_path='/tmp/bg.png',
                              background_mode='cover')
        self.assertEqual(payload['kind'], MAP_KIND)
        self.assertNotIn('sides', payload)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'map.json')
            save_map(path, payload)
            loaded = load_map(path)
            with open(path, 'r', encoding='utf-8') as handle:
                raw = json.load(handle)
        self.assertEqual(loaded['width'], 10)
        self.assertEqual(loaded['height'], 8)
        self.assertEqual(loaded['terrain'], payload['terrain'])
        self.assertEqual(loaded['background']['path'], '/tmp/bg.png')
        self.assertNotIn('sides', raw)
        self.assertNotIn('tokens', raw)

    def test_apply_does_not_replace_sides_and_reseats_tokens(self):
        left = _fighter('Орк', 0)
        right = _fighter('Эльф', 1)
        sides = [[left], [right]]
        battle = BattleMap(16, 12)
        battle.place(left, 14, 10)
        battle.place(right, 1, 1)
        payload = template_map('tavern')
        battle, data = apply_map(battle, sides, payload)
        self.assertEqual(battle.width, data['width'])
        self.assertEqual(battle.height, data['height'])
        self.assertEqual(sides, [[left], [right]])
        self.assertEqual(left.name, 'Орк')
        self.assertEqual(right.name, 'Эльф')
        pos_left = battle.get_pos(left)
        pos_right = battle.get_pos(right)
        self.assertIsNotNone(pos_left)
        self.assertIsNotNone(pos_right)
        self.assertLess(pos_left[0] + 1, battle.width + 0.1)
        self.assertLess(pos_left[1] + 1, battle.height + 0.1)
        self.assertTrue(battle.has_terrain())
        self.assertEqual(battle.terrain_at(0, 0), 'wall')

    def test_templates_cover_requested_scenes(self):
        ids = {item['id'] for item in template_list()}
        for key in ('open_field', 'tavern', 'forest', 'bridge', 'ruins', 'dungeon'):
            self.assertIn(key, ids)
            payload = template_map(key)
            self.assertEqual(payload['kind'], MAP_KIND)
            self.assertGreaterEqual(payload['width'], 12)
            self.assertGreaterEqual(payload['height'], 10)
        self.assertEqual(template_map('open_field')['terrain'], [])
        tavern = {(x, y): kind for x, y, kind in template_map('tavern')['terrain']}
        self.assertIn('wall', tavern.values())
        self.assertIn('total', tavern.values())
        forest = {kind for _x, _y, kind in template_map('forest')['terrain']}
        self.assertIn('difficult', forest)
        bridge = {kind for _x, _y, kind in template_map('bridge')['terrain']}
        self.assertIn('water', bridge)
        self.assertIn('wall', bridge)
        ruins = {kind for _x, _y, kind in template_map('ruins')['terrain']}
        self.assertTrue({'wall', 'half', 'three_quarters'} <= ruins)

    def test_player_state_sees_loaded_terrain(self):
        left = _fighter('Мира', 0)
        battle = BattleMap(24, 16)
        battle.place(left, 2, 2)
        battle, data = apply_map(battle, [[left], []], template_map('bridge'))
        source = SimpleNamespace(
            sides=[[left], []], side_names=['Герои', 'Враги'],
            battle_map=battle, battle_events=[], round_no=0,
            _manual_actor=None, map_view=None)
        state = serialize_player_state(source)
        self.assertEqual(state['map']['width'], data['width'])
        self.assertEqual(state['map']['height'], data['height'])
        kinds = {cell['kind'] for cell in state['map']['terrain']}
        self.assertIn('water', kinds)
        self.assertIn('wall', kinds)


class TestTerrainMapUi(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def test_menu_toolbar_and_template_keep_sides(self):
        win = MainWindow()
        try:
            left = _fighter('Орк 3', 0)
            right = _fighter('Эльф 1', 1)
            win.sides = [[left], [right]]
            win.side_names = ['Орки', 'Эльфы']
            win.battle_map = BattleMap(16, 12)
            win.battle_map.place(left, 0, 0)
            win.battle_map.place(right, 8, 4)
            win.rebuild_battle_lists()
            win.map_view.rebuild(win.battle_map, win.sides, None)
            file_menu = [action.text() for action in win.menu_file.actions()]
            self.assertIn('Сохранить карту рельефа…', file_menu)
            self.assertIn('Загрузить карту рельефа…', file_menu)
            view = [action.text() for action in win.menu_view.actions()]
            self.assertIn('Шаблоны карт…', view)
            self.assertIsNotNone(win.findChild(type(win.terrain_bar), 'terrain_bar')
                                 or win.terrain_bar)
            win.set_terrain_mode(True)
            self._app.processEvents()
            from PyQt6.QtWidgets import QPushButton
            self.assertIsNotNone(win.findChild(QPushButton, 'map_templates'))
            self.assertIsNotNone(win.findChild(QPushButton, 'save_terrain_map'))
            self.assertIsNotNone(win.findChild(QPushButton, 'load_terrain_map'))
            data = win.apply_map_template('forest')
            self.assertEqual(data['name'], 'Лесная поляна')
            self.assertEqual([enemy.name for side in win.sides for enemy in side],
                             ['Орк 3', 'Эльф 1'])
            self.assertEqual(win.battle_map.width, data['width'])
            self.assertTrue(win.battle_map.has_terrain())
            self.assertIsNotNone(win.battle_map.get_pos(left))
            self.assertEqual(win.crit_mode.currentData(), 'double_all')
            with tempfile.TemporaryDirectory() as folder:
                path = os.path.join(folder, 'saved.json')
                from terrain_maps import capture_map, save_map, load_map
                save_map(path, capture_map(win.battle_map, name='поляна'))
                loaded = load_map(path)
            win.battle_map.clear_terrain()
            win.apply_terrain_payload(loaded, label='карта: поляна')
            self.assertTrue(win.battle_map.has_terrain())
            self.assertEqual(len(win.sides[0]), 1)
            self.assertEqual(win.sides[0][0].name, 'Орк 3')
        finally:
            win.close()


if __name__ == '__main__':
    unittest.main()
