"""Немодальное окно комнаты Long Story Short."""
from __future__ import annotations

import threading
import webbrowser

from PyQt6.QtCore import Qt, QObject, pyqtSignal
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog,
                             QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
                             QLabel, QLineEdit, QMessageBox, QPushButton,
                             QTableWidget, QTableWidgetItem, QVBoxLayout)

from lss_api import LssError, OAuthFlow, parse_callback_input
from lss_map import freshness_label
from lss_sync import LssSync, set_active_sync


class LssBridge(QObject):
    event = pyqtSignal(str, object)


class LssDialog(QDialog):
    def __init__(self, host, sync: LssSync, parent=None):
        super().__init__(parent or host)
        self.host = host
        self.sync = sync
        self.flow = None
        self.setObjectName('lss_dialog')
        self.setWindowTitle('Long Story Short')
        self.setModal(False)
        self.resize(760, 620)
        self._build()
        self.refresh_from_sync()

    def _build(self):
        root = QVBoxLayout(self)

        connect_box = QGroupBox('Подключение')
        form = QFormLayout(connect_box)
        self.room_name = QLineEdit()
        self.room_name.setObjectName('lss_room_name')
        self.room_name.setPlaceholderText('Название комнаты для мастера')
        form.addRow('Комната:', self.room_name)

        row = QHBoxLayout()
        self.connect_btn = QPushButton('Подключить комнату LSS')
        self.connect_btn.setObjectName('lss_connect_btn')
        self.connect_btn.clicked.connect(self.start_connect)
        self.disconnect_btn = QPushButton('Отключить')
        self.disconnect_btn.setObjectName('lss_disconnect')
        self.disconnect_btn.clicked.connect(self.disconnect_room)
        row.addWidget(self.connect_btn)
        row.addWidget(self.disconnect_btn)
        form.addRow(row)

        self.manual = QLineEdit()
        self.manual.setObjectName('lss_manual_code')
        self.manual.setPlaceholderText('Только если код не пришёл сам: URL возврата или код')
        manual_row = QHBoxLayout()
        manual_row.addWidget(self.manual, 1)
        self.manual_btn = QPushButton('Принять код')
        self.manual_btn.setObjectName('lss_manual_btn')
        self.manual_btn.clicked.connect(self.accept_manual)
        manual_row.addWidget(self.manual_btn)
        form.addRow('Код / URL:', manual_row)
        self.code_hint = QLabel(
            'После «Подключить комнату LSS» код передаётся в симулятор автоматически. '
            'Вручную его вписывать не нужно. Поле выше — запасной путь, если браузер '
            'не смог вернуть код сам.')
        self.code_hint.setObjectName('lss_code_hint')
        self.code_hint.setWordWrap(True)
        self.code_hint.setProperty('role', 'muted')
        form.addRow(self.code_hint)

        self.status = QLabel('Не подключено')
        self.status.setObjectName('lss_status')
        self.status.setWordWrap(True)
        form.addRow('Статус:', self.status)

        code_row = QHBoxLayout()
        self.room_code = QLabel('—')
        self.room_code.setObjectName('lss_room_code')
        self.copy_code = QPushButton('Скопировать код для игроков')
        self.copy_code.setObjectName('lss_copy_code')
        self.copy_code.clicked.connect(self.copy_room_code)
        code_row.addWidget(self.room_code, 1)
        code_row.addWidget(self.copy_code)
        form.addRow('Код комнаты:', code_row)
        root.addWidget(connect_box)

        roster_box = QGroupBox('Участники комнаты')
        roster_lay = QVBoxLayout(roster_box)
        side_row = QHBoxLayout()
        side_row.addWidget(QLabel('Сторона для новых токенов:'))
        self.side_combo = QComboBox()
        self.side_combo.setObjectName('lss_side_combo')
        side_row.addWidget(self.side_combo, 1)
        self.refresh_btn = QPushButton('Обновить состав')
        self.refresh_btn.setObjectName('lss_refresh')
        self.refresh_btn.clicked.connect(self.reload_roster)
        side_row.addWidget(self.refresh_btn)
        roster_lay.addLayout(side_row)

        self.table = QTableWidget(0, 6)
        self.table.setObjectName('lss_roster')
        self.table.setHorizontalHeaderLabels(
            ['Имя', 'ХП', 'КД', 'Снимок', 'На карте', ''])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 5):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, 148)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        roster_lay.addWidget(self.table)
        root.addWidget(roster_box, 1)

        sync_box = QGroupBox('Синхронизация')
        sync_lay = QVBoxLayout(sync_box)
        self.chk_sse = QCheckBox('Принимать обновления из LSS (SSE)')
        self.chk_sse.setObjectName('lss_sync_sse')
        self.chk_cmd = QCheckBox('Отправлять урон и лечение в LSS')
        self.chk_cmd.setObjectName('lss_sync_commands')
        self.chk_log = QCheckBox('Писать броски и заклинания LSS в журнал')
        self.chk_log.setObjectName('lss_sync_journal')
        for box in (self.chk_sse, self.chk_cmd, self.chk_log):
            box.setChecked(True)
            box.toggled.connect(self._sync_flags)
            sync_lay.addWidget(box)
        hint = QLabel('Во время автобоя и пакетной симуляции команды в LSS не отправляются.')
        hint.setWordWrap(True)
        hint.setProperty('role', 'muted')
        sync_lay.addWidget(hint)
        root.addWidget(sync_box)

    def refresh_sides(self):
        labels = self.host._side_labels() if hasattr(self.host, '_side_labels') else ['Сторона A']
        current = self.side_combo.currentIndex()
        self.side_combo.blockSignals(True)
        self.side_combo.clear()
        for index, name in enumerate(labels or ['Герои']):
            self.side_combo.addItem(name or f'Сторона {index + 1}', index)
        if 0 <= current < self.side_combo.count():
            self.side_combo.setCurrentIndex(current)
        else:
            self.side_combo.setCurrentIndex(0)
        self.side_combo.blockSignals(False)

    def refresh_from_sync(self):
        self.refresh_sides()
        session = self.sync.client.session or {}
        if session.get('room_name') and not self.room_name.text().strip():
            self.room_name.setText(session.get('room_name') or '')
        connected = self.sync.connected
        self.disconnect_btn.setEnabled(connected)
        self.refresh_btn.setEnabled(connected)
        self.copy_code.setEnabled(bool(self.sync.client.room_code()))
        self.room_code.setText(self.sync.client.room_code() or '—')
        self.status.setText(self.sync.status or ('подключено' if connected else 'Не подключено'))
        self.chk_sse.setChecked(self.sync.receive_sse)
        self.chk_cmd.setChecked(self.sync.send_commands)
        self.chk_log.setChecked(self.sync.write_journal)
        self.fill_table(self.sync.roster)

    def fill_table(self, rows):
        rows = rows or []
        for row in range(self.table.rowCount()):
            old = self.table.cellWidget(row, 5)
            if old is not None:
                self.table.removeCellWidget(row, 5)
                old.deleteLater()
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        bound = {}
        for side in getattr(self.host, 'sides', []) or []:
            for enemy in side:
                cid = getattr(enemy, 'lss_character_id', None)
                if cid:
                    bound[cid] = enemy
        for index, row in enumerate(rows):
            member = row.get('member') or row
            state = row.get('state') or {}
            snapshot = state.get('snapshot') if isinstance(state, dict) else None
            cid = member.get('characterId')
            name = (snapshot or {}).get('name') or member.get('name') or '—'
            hp = '—'
            ac = '—'
            if isinstance(snapshot, dict):
                health = snapshot.get('hp') or {}
                hp = f"{health.get('current', '—')}/{health.get('max', '—')}"
                if health.get('temp'):
                    hp += f" +{health.get('temp')}"
                if snapshot.get('ac') is not None:
                    ac = str(snapshot.get('ac'))
            freshness = freshness_label(state.get('freshness') if isinstance(state, dict) else None)
            if not isinstance(snapshot, dict):
                freshness = 'лист ещё не открыт'
            on_map = 'да' if cid in bound else 'нет'
            values = [name, hp, ac, freshness, on_map]
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setData(Qt.ItemDataRole.UserRole, cid)
                self.table.setItem(index, col, item)
            button = QPushButton('Обновить' if cid in bound else 'Добавить в бой')
            button.setMinimumWidth(136)
            button.clicked.connect(lambda _checked=False, i=index: self._place_row(i))
            self.table.setCellWidget(index, 5, button)

    def _place_row(self, index):
        if index < 0 or index >= len(self.sync.roster):
            return
        row = self.sync.roster[index]
        side = self.side_combo.currentData()
        if side is None:
            side = 0
        self.host.add_lss_character(row.get('member') or {}, row.get('state') or {}, int(side))
        self.fill_table(self.sync.roster)

    def _sync_flags(self):
        self.sync.receive_sse = self.chk_sse.isChecked()
        self.sync.send_commands = self.chk_cmd.isChecked()
        self.sync.write_journal = self.chk_log.isChecked()
        if self.sync.connected and self.sync.receive_sse:
            self.sync.start_sse()
        elif not self.sync.receive_sse:
            self.sync.stop_sse()

    def start_connect(self):
        room_name = self.room_name.text().strip()
        try:
            if self.flow is not None:
                self.flow.close()
            self.flow = OAuthFlow(self.sync.client)
            url, port = self.flow.begin(
                room_name=room_name or None,
                room_id=(self.sync.client.session or {}).get('room_id'),
            )
        except Exception as exc:
            QMessageBox.warning(self, 'Long Story Short', f'Не удалось начать вход: {exc}')
            return
        self.status.setText(
            f'Откройте браузер и подтвердите доступ. Код передастся сам, '
            f'вписывать его не нужно. Локальный порт: {port}. '
            'Если вкладка не вернётся сама, вставьте код ниже.')
        webbrowser.open(url)
        threading.Thread(target=self._wait_browser, daemon=True, name='lss-oauth-wait').start()

    def _wait_browser(self):
        flow = self.flow
        if flow is None:
            return
        payload = flow.wait_callback(300)
        if payload:
            self.sync.emit('oauth', payload)

    def _oauth_pending(self):
        if self.flow is not None and (self.flow.verifier or self.flow.state):
            return True
        session = self.sync.client.session or {}
        return bool(session.get('pending_verifier'))

    def _already_connected_message(self):
        self.status.setText('Комната уже подключена.')
        QMessageBox.information(self, 'Long Story Short', 'Комната уже подключена.')

    def accept_manual(self):
        text = self.manual.text().strip()
        if self.sync.connected and not self._oauth_pending():
            self._already_connected_message()
            return
        if not text:
            QMessageBox.information(self, 'Long Story Short', 'Вставьте код или URL возврата.')
            return
        if self.flow is None:
            self.flow = OAuthFlow(self.sync.client)
            session = self.sync.client.session or {}
            self.flow.verifier = session.get('pending_verifier')
            self.flow.state = session.get('pending_state')
        try:
            payload = parse_callback_input(text)
            self.complete_oauth(payload if payload.get('code') or payload.get('error') else {'code': text})
        except LssError as exc:
            QMessageBox.warning(self, 'Long Story Short', str(exc))

    def complete_oauth(self, payload):
        try:
            if self.sync.connected and not self._oauth_pending():
                self._already_connected_message()
                return
            if self.flow is None:
                raise LssError('Сначала нажмите «Подключить комнату LSS»')
            self.flow.finish_with_payload(payload)
            self.flow.close()
            self.flow = None
        except LssError as exc:
            if self.sync.connected and 'PKCE verifier' in str(exc):
                self._already_connected_message()
                return
            self.status.setText(str(exc))
            QMessageBox.warning(self, 'Long Story Short', str(exc))
            return
        self.sync.apply_session_status()
        set_active_sync(self.sync)
        self.status.setText('Комната подключена, загружаем состав…')
        threading.Thread(target=self._load_after_connect, daemon=True, name='lss-roster').start()

    def _load_after_connect(self):
        try:
            self.sync.refresh_roster()
            if self.sync.receive_sse:
                self.sync.start_sse()
            self.sync.emit('connected', self.sync.client.session)
        except Exception as exc:
            self.sync.emit('error', str(exc))

    def reload_roster(self):
        if not self.sync.connected:
            return
        self.status.setText('Обновляем состав комнаты…')
        threading.Thread(target=self._reload_worker, daemon=True, name='lss-reload').start()

    def _reload_worker(self):
        try:
            self.sync.refresh_roster()
        except Exception as exc:
            self.sync.emit('error', str(exc))

    def copy_room_code(self):
        code = self.sync.client.room_code()
        if not code:
            return
        from PyQt6.QtWidgets import QApplication
        QApplication.clipboard().setText(code)
        self.status.setText(f'Код комнаты скопирован: {code}')

    def disconnect_room(self):
        if self.flow is not None:
            self.flow.close()
            self.flow = None
        self.sync.disconnect()
        set_active_sync(None)
        self.refresh_from_sync()
        self.host._sync_lss_indicator()

    def closeEvent(self, event):
        self.hide()
        event.ignore()
