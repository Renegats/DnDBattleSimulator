"""Окно Long Story Short и пункт меню. QT_QPA_PLATFORM=offscreen."""
import os
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from unittest import mock

from PyQt6.QtWidgets import QApplication, QMessageBox

from qt_app import MainWindow


def _app():
    return QApplication.instance() or QApplication([])


class TestQtLssShell(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def setUp(self):
        self.win = MainWindow()

    def tearDown(self):
        self.win.close()

    def test_menu_and_indicator_exist_and_lss_starts_off(self):
        battle = [action.text() for action in self.win.menu_battle.actions()]
        self.assertIn('Комната Long Story Short…', battle)
        self.assertEqual(self.win._lss_label.text(), 'LSS: выкл.')
        self.assertFalse(self.win.lss_sync.connected)
        self.assertEqual(self.win.crit_mode.currentData(), 'double_all')

    def test_dialog_shows_mock_roster_without_connecting_live_api(self):
        dialog = self.win.show_lss_dialog()
        self.assertEqual(dialog.objectName(), 'lss_dialog')
        self.assertFalse(dialog.isModal())
        dialog.room_name.setText('Стол у камина')
        self.win.lss_sync.roster = [{
            'member': {'characterId': '654000000000000000000002',
                       'name': 'Мира Янтарная', 'color': '#FF9800'},
            'state': {
                'characterId': '654000000000000000000002',
                'freshness': 'current',
                'snapshot': {
                    'name': 'Мира Янтарная',
                    'hp': {'current': 16, 'max': 20, 'temp': 0},
                    'ac': 16,
                },
            },
        }, {
            'member': {'characterId': '654000000000000000000003', 'name': 'Торин'},
            'state': {'characterId': '654000000000000000000003',
                      'freshness': 'missing', 'snapshot': None},
        }]
        dialog.fill_table(self.win.lss_sync.roster)
        self.assertEqual(dialog.table.rowCount(), 2)
        self.assertEqual(dialog.table.item(0, 0).text(), 'Мира Янтарная')
        self.assertIn('не открыт', dialog.table.item(1, 3).text())
        self.assertTrue(dialog.chk_sse.isChecked())
        self.assertTrue(dialog.chk_cmd.isChecked())
        self.assertTrue(dialog.chk_log.isChecked())
        dialog.hide()

    def test_add_mock_character_places_token_once(self):
        member = {'characterId': '654000000000000000000002',
                  'name': 'Мира Янтарная', 'color': '#FF9800'}
        state = {
            'characterId': '654000000000000000000002',
            'freshness': 'current',
            'snapshot': {
                'characterId': '654000000000000000000002',
                'name': 'Мира Янтарная',
                'hp': {'current': 16, 'max': 20, 'temp': 2},
                'ac': 16,
                'speed': 30,
                'initiative': 2,
                'catalog': {
                    'attacks': [{'id': 'sword', 'name': 'Длинный меч',
                                 'attackBonus': 5, 'damage': '1d8+3',
                                 'damageType': 'рубящий'}],
                    'skills': [],
                    'spells': [],
                },
            },
        }
        first = self.win.add_lss_character(member, state, 0)
        second = self.win.add_lss_character(member, state, 0)
        self.assertIs(first, second)
        placed = [enemy for side in self.win.sides for enemy in side
                  if getattr(enemy, 'lss_character_id', None) == member['characterId']]
        self.assertEqual(len(placed), 1)
        self.assertEqual(placed[0].token_color, '#FF9800')
        self.assertEqual(placed[0].hp, 16)

    def test_dialog_explains_automatic_code_and_accepts_already_connected(self):
        dialog = self.win.show_lss_dialog()
        self.assertIn('автоматически', dialog.code_hint.text())
        self.assertIn('Вручную его вписывать не нужно', dialog.code_hint.text())
        self.win.lss_sync.client.session = {
            'access_token': 'token', 'room_id': 'room-1', 'room_code': 'ABCD'}
        self.assertTrue(self.win.lss_sync.connected)
        with mock.patch.object(QMessageBox, 'information') as info, \
                mock.patch.object(QMessageBox, 'warning') as warning:
            dialog.manual.setText('')
            dialog.accept_manual()
            info.assert_called()
            self.assertIn('уже подключена', info.call_args[0][2])
            warning.assert_not_called()
        dialog.hide()
