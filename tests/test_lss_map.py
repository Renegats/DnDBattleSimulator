"""Маппинг снимка LSS, missing snapshot и русские строки журнала."""
import unittest

from entities import Enemy
from lss_map import (apply_fields, enemy_from_fields, format_roll_event,
                     format_spell_event, parse_damage_formula, snapshot_fields)


MIRA_STATE = {
    'characterId': '654000000000000000000002',
    'serverVersion': '2026-12-09T12:00:00.000Z',
    'snapshotVersion': '2026-12-09T12:00:00.000Z',
    'freshness': 'current',
    'snapshot': {
        'characterId': '654000000000000000000002',
        'name': 'Мира Янтарная',
        'race': 'Человек',
        'class': 'Воин',
        'level': 3,
        'hp': {'current': 16, 'max': 20, 'temp': 4},
        'ac': 16,
        'attributes': {
            'str': {'label': 'Сила', 'score': 16, 'modifier': 3},
            'dex': {'label': 'Ловкость', 'score': 14, 'modifier': 2},
            'con': {'label': 'Телосложение', 'score': 13, 'modifier': 1},
            'int': {'label': 'Интеллект', 'score': 10, 'modifier': 0},
            'wis': {'label': 'Мудрость', 'score': 12, 'modifier': 1},
            'cha': {'label': 'Харизма', 'score': 8, 'modifier': -1},
        },
        'saves': {'str': {'label': 'Сила', 'modifier': 5}},
        'initiative': 2,
        'speed': 30,
        'conditions': ['сбит с ног'],
        'statuses': [{'kind': 'condition', 'id': 'prone', 'name': 'сбит с ног', 'icon': 'prone'}],
        'exhaustion': 0,
        'attacks': [{'id': 'sword', 'name': 'Длинный меч', 'attackBonus': '+5',
                     'damage': '1d8+3', 'damageType': 'рубящий'}],
        'catalog': {
            'attacks': [{'id': 'sword', 'name': 'Длинный меч', 'attackBonus': 5,
                         'damage': '1d8+3', 'damageType': 'рубящий'}],
            'skills': [{'id': 'athletics', 'name': 'Атлетика'}],
            'spells': [{'id': 'bless', 'name': 'Благословение', 'level': 1}],
        },
    },
    'actions': ['health.damage'],
    'actionSchema': 'https://longstoryshort.app/schema/v1/character-actions.json',
}

MISSING_STATE = {
    'characterId': '654000000000000000000002',
    'serverVersion': '2026-11-30T12:00:00.000Z',
    'snapshotVersion': None,
    'freshness': 'missing',
    'snapshot': None,
    'actions': [],
    'actionSchema': 'https://longstoryshort.app/schema/v1/character-actions.json',
}


class TestSnapshotMapping(unittest.TestCase):
    def test_full_snapshot_maps_combat_fields(self):
        fields = snapshot_fields(MIRA_STATE, {'characterId': MIRA_STATE['characterId'],
                                              'name': 'Мира Янтарная', 'color': '#FF9800'})
        self.assertEqual(fields['name'], 'Мира Янтарная')
        self.assertEqual((fields['hp'], fields['max_hp'], fields['temp_hp']), (16, 20, 4))
        self.assertEqual(fields['ac'], 16)
        self.assertEqual(fields['ability_scores']['str'], 16)
        self.assertEqual(fields['ability_mods']['dex'], 2)
        self.assertEqual(fields['saves']['Сил'], '+5')
        self.assertEqual(fields['initiative_bonus'], 2)
        self.assertEqual(fields['speed'], 30)
        self.assertEqual(fields['color'], '#FF9800')
        self.assertEqual(fields['attacks'][0].name, 'Длинный меч')
        self.assertEqual(fields['attacks'][0].attack_bonus, 5)
        self.assertEqual(fields['attacks'][0].damage_dice_type, 'd8')
        self.assertEqual(fields['special_actions'][0]['name'], 'Благословение')
        self.assertIn('prone', fields['conditions'])
        enemy = enemy_from_fields(fields, side=0)
        self.assertEqual(enemy.lss_character_id, MIRA_STATE['characterId'])
        self.assertEqual(enemy.token_color, '#FF9800')
        self.assertEqual(enemy.temp_hp, 4)
        self.assertTrue(any(item.get('id') == 'prone' for item in enemy.conditions))

    def test_missing_snapshot_does_not_crash(self):
        fields = snapshot_fields(MISSING_STATE, {'name': 'Мира Янтарная',
                                                 'characterId': MISSING_STATE['characterId']})
        self.assertTrue(fields['missing'])
        self.assertEqual(fields['freshness'], 'missing')
        self.assertEqual(fields['name'], 'Мира Янтарная')
        enemy = enemy_from_fields(fields)
        self.assertEqual(enemy.name, 'Мира Янтарная')
        self.assertEqual(enemy.lss_freshness, 'missing')

    def test_update_existing_token_keeps_identity(self):
        enemy = Enemy('Старое имя', 10, 10, [], 0)
        enemy.uid = 'keep-me'
        fields = snapshot_fields(MIRA_STATE)
        apply_fields(enemy, fields)
        self.assertEqual(enemy.uid, 'keep-me')
        self.assertEqual(enemy.name, 'Мира Янтарная')
        self.assertEqual(enemy.hp, 16)

    def test_damage_formula_and_legacy_roundtrip(self):
        self.assertEqual(parse_damage_formula('1d8+3'), (1, 'd8', 3))
        self.assertEqual(parse_damage_formula('2d6'), (2, 'd6', 0))
        enemy = enemy_from_fields(snapshot_fields(MIRA_STATE))
        restored = Enemy.from_dict(enemy.to_dict())
        self.assertEqual(restored.lss_character_id, enemy.lss_character_id)
        legacy = enemy.to_dict()
        for key in ('temp_hp', 'lss_character_id', 'token_color', 'lss_freshness'):
            legacy.pop(key, None)
        plain = Enemy.from_dict(legacy)
        self.assertEqual(plain.temp_hp, 0)
        self.assertIsNone(plain.lss_character_id)

    def test_journal_lines_are_russian(self):
        roll = format_roll_event({
            'id': 'roll-1',
            'characterId': MIRA_STATE['characterId'],
            'roll': {'formula': '1d20+5', 'total': 18, 'display': {'title': 'Длинный меч'}},
        }, 'Мира Янтарная')
        self.assertIn('Мира Янтарная', roll)
        self.assertIn('бросает', roll)
        self.assertIn('1d20+5', roll)
        spell = format_spell_event({
            'id': 'cast-1',
            'characterId': MIRA_STATE['characterId'],
            'spell': {'id': 'bless', 'name': 'Благословение', 'level': 1,
                      'castLevel': 1, 'payment': 'spells'},
            'rolls': [],
        }, 'Мира Янтарная')
        self.assertIn('сотворяет', spell)
        self.assertIn('Благословение', spell)
