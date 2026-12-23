"""Портреты в файле боя: перенос, старые сохранения и пропавший файл."""
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtWidgets import QApplication, QFileDialog

import portraits
from qt_app import MainWindow


PNG_1X1 = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')


def _app():
    return QApplication.instance() or QApplication([])


class TestPortraitBundle(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(lambda: os.chdir(self.prev))

    def _store_portrait(self, type_name, url='https://example.test/goblin.png'):
        portraits.set_urls(type_name, [url])
        portraits.pick(type_name, 0)
        path = portraits._cache_path(url)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as handle:
            handle.write(PNG_1X1)
        return path

    def test_export_import_survives_wiped_cache(self):
        path = self._store_portrait('гоблин')
        bundle = portraits.export_bundle(['гоблин'])
        self.assertIn('гоблин', bundle)
        self.assertTrue(bundle['гоблин'].get('data'))
        os.remove(path)
        portraits._save_index({})
        self.assertIsNone(portraits.local_path('гоблин'))

        portraits.import_bundle(bundle)
        restored = portraits.local_path('гоблин')
        self.assertIsNotNone(restored)
        with open(restored, 'rb') as handle:
            self.assertEqual(handle.read(), PNG_1X1)

    def test_import_skips_broken_payload(self):
        portraits.import_bundle({
            'гоблин': {'urls': ['https://example.test/goblin.png'], 'index': 0,
                       'data': 'это не картинка'},
            'битый': 'строка вместо объекта',
        })
        self.assertIsNone(portraits.local_path('гоблин'))
        portraits.import_bundle(None)
        portraits.import_bundle('нет')


class TestPortraitBattleFile(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls._app = _app()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prev = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(lambda: os.chdir(self.prev))
        self.win = MainWindow()

    def tearDown(self):
        self.win.close()

    def _store_card_portrait(self):
        type_name = self.win.cards[0]['type']
        url = 'https://example.test/hero.png'
        portraits.set_urls(type_name, [url])
        portraits.pick(type_name, 0)
        path = portraits._cache_path(url)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as handle:
            handle.write(PNG_1X1)
        self.win._show_cached_portrait(self.win.cards[0])
        return type_name, path

    def test_saved_battle_keeps_portrait_after_cache_wipe(self):
        type_name, path = self._store_card_portrait()
        self.assertTrue(self.win.cards[0]['frame'].has_portrait())
        self.win.save_settings()
        saved = next(Path('battle_settings').glob('battle_*.json'))
        data = json.loads(saved.read_text(encoding='utf-8'))
        self.assertIn(type_name, data.get('portraits') or {})
        self.assertTrue(data['portraits'][type_name].get('data'))

        os.remove(path)
        portraits._save_index({})
        self.win._show_cached_portrait(self.win.cards[0])
        self.assertFalse(self.win.cards[0]['frame'].has_portrait())

        with mock.patch.object(QFileDialog, 'getOpenFileName',
                               return_value=(str(saved), '')):
            self.win.load_settings()
        restored = portraits.local_path(type_name)
        self.assertIsNotNone(restored)
        self.assertTrue(self.win.cards[0]['frame'].has_portrait())

    def test_old_battle_file_without_portraits_still_loads(self):
        old = {
            'num_sides': 2,
            'side_names': ['А', 'Б'],
            'side_counts': [1, 1],
            'army_types': ['орк', 'эльф'],
            'strategy_types': ['случайная', 'случайная'],
        }
        path = Path('battle_settings')
        path.mkdir(exist_ok=True)
        old_path = path / 'old.json'
        old_path.write_text(json.dumps(old), encoding='utf-8')
        with mock.patch.object(QFileDialog, 'getOpenFileName',
                               return_value=(str(old_path), '')):
            self.win.load_settings()
        self.assertEqual(self.win.cards[0]['name'].text(), 'А')
        self.assertEqual(self.win.cards[0]['type'], 'орк')
        self.assertFalse(self.win.cards[0]['frame'].has_portrait())

    def test_missing_portrait_file_does_not_crash(self):
        type_name, path = self._store_card_portrait()
        os.remove(path)
        self.win._show_cached_portrait(self.win.cards[0])
        self.assertFalse(self.win.cards[0]['frame'].has_portrait())
        self.win.cards[0]['frame'].set_portrait(None)
