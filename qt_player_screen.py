"""Немодальное окно «Экран игрока»: порт, ссылки и настройки видимости."""
from __future__ import annotations

import webbrowser

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QGroupBox,
                             QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                             QPushButton, QSpinBox, QVBoxLayout)

from player_screen import (DEFAULT_PORT, PlayerScreenServer, default_privacy,
                           lan_ip, serialize_player_state)


class PlayerScreenDialog(QDialog):
    def __init__(self, host, parent=None):
        super().__init__(parent or host)
        self.host = host
        self.setObjectName('player_screen_dialog')
        self.setWindowTitle('Экран игрока')
        self.setModal(False)
        self.resize(680, 640)
        self._build()
        self.refresh()

        self._watch = QTimer(self)
        self._watch.setInterval(400)
        self._watch.timeout.connect(self.refresh)
        self._watch.start()

    def _build(self):
        root = QVBoxLayout(self)

        server_box = QGroupBox('Трансляция')
        form = QFormLayout(server_box)
        self.port = QSpinBox()
        self.port.setObjectName('player_port')
        self.port.setRange(0, 65535)
        self.port.setValue(DEFAULT_PORT)
        self.port.setSpecialValueText('авто')
        self.port.setToolTip('0 — подобрать свободный порт автоматически')
        form.addRow('Порт:', self.port)

        buttons = QHBoxLayout()
        self.start_btn = QPushButton('Запустить трансляцию')
        self.start_btn.setObjectName('player_start')
        self.start_btn.clicked.connect(self.start_broadcast)
        self.stop_btn = QPushButton('Остановить')
        self.stop_btn.setObjectName('player_stop')
        self.stop_btn.clicked.connect(self.stop_broadcast)
        buttons.addWidget(self.start_btn)
        buttons.addWidget(self.stop_btn)
        form.addRow(buttons)

        self.status = QLabel('Трансляция выключена')
        self.status.setObjectName('player_status')
        self.status.setWordWrap(True)
        form.addRow('Статус:', self.status)

        self.viewers = QLabel('Зрителей: 0')
        self.viewers.setObjectName('player_viewers')
        form.addRow(self.viewers)
        root.addWidget(server_box)

        links = QGroupBox('Ссылки')
        link_form = QFormLayout(links)
        self.local_url = QLineEdit()
        self.local_url.setObjectName('player_local_url')
        self.local_url.setReadOnly(True)
        local_col = QVBoxLayout()
        local_col.addWidget(self.local_url)
        local_row = QHBoxLayout()
        self.open_local = QPushButton('Открыть в браузере')
        self.open_local.setObjectName('player_open_local')
        self.open_local.clicked.connect(lambda: self._open(self.local_url.text()))
        self.copy_local = QPushButton('Скопировать')
        self.copy_local.setObjectName('player_copy_local')
        self.copy_local.clicked.connect(lambda: self._copy(self.local_url.text()))
        local_row.addWidget(self.open_local)
        local_row.addWidget(self.copy_local)
        local_row.addStretch()
        local_col.addLayout(local_row)
        link_form.addRow('Локальная:', local_col)

        self.lan_url = QLineEdit()
        self.lan_url.setObjectName('player_lan_url')
        self.lan_url.setReadOnly(True)
        lan_col = QVBoxLayout()
        lan_col.addWidget(self.lan_url)
        lan_row = QHBoxLayout()
        self.open_lan = QPushButton('Открыть в браузере')
        self.open_lan.setObjectName('player_open_lan')
        self.open_lan.clicked.connect(lambda: self._open(self.lan_url.text()))
        self.copy_lan = QPushButton('Скопировать')
        self.copy_lan.setObjectName('player_copy_lan')
        self.copy_lan.clicked.connect(lambda: self._copy(self.lan_url.text()))
        lan_row.addWidget(self.open_lan)
        lan_row.addWidget(self.copy_lan)
        lan_row.addStretch()
        lan_col.addLayout(lan_row)
        link_form.addRow('Сеть:', lan_col)
        root.addWidget(links)

        privacy = QGroupBox('Что видят игроки')
        priv = QVBoxLayout(privacy)
        self.show_ally_hp = QCheckBox('Показывать точные ХП союзников')
        self.show_ally_hp.setObjectName('player_show_ally_hp')
        self.show_ally_hp.setChecked(True)
        self.show_enemy_hp = QCheckBox('Показывать точные ХП врагов')
        self.show_enemy_hp.setObjectName('player_show_enemy_hp')
        self.show_enemy_hp.setChecked(False)
        self.show_initiative = QCheckBox('Показывать порядок инициативы')
        self.show_initiative.setObjectName('player_show_initiative')
        self.show_initiative.setChecked(True)
        self.show_log = QCheckBox('Показывать журнал сражения')
        self.show_log.setObjectName('player_show_log')
        self.show_log.setChecked(True)
        for box in (self.show_ally_hp, self.show_enemy_hp,
                    self.show_initiative, self.show_log):
            box.toggled.connect(self._privacy_changed)
            priv.addWidget(box)
        ally_row = QHBoxLayout()
        ally_row.addWidget(QLabel('Союзная сторона:'))
        self.ally_side = QComboBox()
        self.ally_side.setObjectName('player_ally_side')
        self.ally_side.currentIndexChanged.connect(self._privacy_changed)
        ally_row.addWidget(self.ally_side, 1)
        priv.addLayout(ally_row)
        hint_ally = QLabel(
            'Союзники — выбранная сторона. Остальные считаются врагами, '
            'даже если стороны в союзе.')
        hint_ally.setWordWrap(True)
        hint_ally.setProperty('role', 'muted')
        priv.addWidget(hint_ally)
        root.addWidget(privacy)

        self.tunnel_hint = QLabel('')
        self.tunnel_hint.setObjectName('player_tunnel_hint')
        self.tunnel_hint.setWordWrap(True)
        self.tunnel_hint.setProperty('role', 'muted')
        root.addWidget(self.tunnel_hint)
        root.addStretch()
        self._fill_sides()

    def _fill_sides(self):
        current = self.ally_side.currentData()
        self.ally_side.blockSignals(True)
        self.ally_side.clear()
        names = list(getattr(self.host, 'side_names', None) or [])
        if not names:
            names = ['Сторона A']
        for index, name in enumerate(names):
            self.ally_side.addItem(str(name), index)
        if current is not None:
            found = self.ally_side.findData(current)
            if found >= 0:
                self.ally_side.setCurrentIndex(found)
        self.ally_side.blockSignals(False)

    def privacy(self):
        data = default_privacy()
        data['show_ally_hp'] = self.show_ally_hp.isChecked()
        data['show_enemy_hp'] = self.show_enemy_hp.isChecked()
        data['show_initiative'] = self.show_initiative.isChecked()
        data['show_log'] = self.show_log.isChecked()
        side = self.ally_side.currentData()
        data['ally_side'] = 0 if side is None else int(side)
        return data

    def start_broadcast(self):
        self.host.start_player_screen(int(self.port.value()))
        self.refresh()

    def stop_broadcast(self):
        self.host.stop_player_screen()
        self.refresh()

    def _privacy_changed(self, *_args):
        self.host.player_privacy = self.privacy()
        self.host.notify_player_screen(immediate=True)

    def refresh(self):
        self._fill_sides()
        server = getattr(self.host, 'player_server', None)
        running = server is not None and server.running()
        self.start_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        self.port.setEnabled(not running)
        for widget in (self.local_url, self.lan_url, self.open_local, self.copy_local,
                       self.open_lan, self.copy_lan):
            widget.setEnabled(running)
        if running:
            port = server.port
            self.port.blockSignals(True)
            if self.port.value() != port:
                self.port.setValue(port)
            self.port.blockSignals(False)
            local = server.local_url()
            remote = server.lan_url()
            self.local_url.setText(local)
            self.lan_url.setText(remote)
            count = server.viewer_count()
            self.viewers.setText(f'Зрителей: {count}')
            self.status.setText(f'В эфире · порт {port} · {lan_ip()}')
            self.tunnel_hint.setText(
                f'Чтобы открыть доступ из интернета: cloudflared tunnel --url http://127.0.0.1:{port}')
        else:
            self.local_url.clear()
            self.lan_url.clear()
            self.viewers.setText('Зрителей: 0')
            self.status.setText('Трансляция выключена')
            port = int(self.port.value() or DEFAULT_PORT)
            self.tunnel_hint.setText(
                f'Чтобы открыть доступ из интернета: cloudflared tunnel --url http://127.0.0.1:{port}')

    def _open(self, url):
        if not url:
            return
        if not QDesktopServices.openUrl(QUrl(url)):
            webbrowser.open(url)

    def _copy(self, url):
        if not url:
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(url)
        self.host.status.showMessage('Ссылка скопирована.')

    def closeEvent(self, event):
        self._watch.stop()
        super().closeEvent(event)


class PlayerScreenController:
    """Держит сервер, debounce и индикатор статусбара главного окна."""

    def __init__(self, win):
        self.win = win
        self.server = None
        self.dialog = None
        self._timer = QTimer(win)
        self._timer.setSingleShot(True)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._push)

    def show_dialog(self):
        if self.dialog is None:
            self.dialog = PlayerScreenDialog(self.win, self.win)
        self.dialog.refresh()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        return self.dialog

    def start(self, port=DEFAULT_PORT):
        self.stop()
        server = PlayerScreenServer(port=int(port))
        try:
            server.start()
        except OSError as exc:
            QMessageBox.warning(
                self.win, 'Экран игрока',
                f'Не удалось запустить сервер: {exc}')
            return None
        self.server = server
        self.win.player_server = server
        self._push()
        self._sync_indicator()
        if self.dialog is not None:
            self.dialog.refresh()
        self.win.status.showMessage(
            f'Экран игрока: {server.local_url()}  ·  {server.lan_url()}')
        return server

    def stop(self):
        self._timer.stop()
        server = self.server
        self.server = None
        self.win.player_server = None
        if server is not None:
            server.stop()
        self._sync_indicator()
        if self.dialog is not None:
            self.dialog.refresh()

    def notify(self, immediate=False):
        if self.server is None or not self.server.running():
            return
        if immediate:
            self._timer.stop()
            self._push()
            return
        self._timer.start()

    def _push(self):
        server = self.server
        if server is None or not server.running():
            return
        privacy = getattr(self.win, 'player_privacy', None) or default_privacy()
        try:
            state = serialize_player_state(self.win, privacy)
        except Exception:
            return
        bg = None
        map_view = getattr(self.win, 'map_view', None)
        if map_view is not None:
            bg = getattr(map_view, 'background_path', None)
        server.set_map_background(bg)
        server.publish(state, debounce=False)

    def _sync_indicator(self):
        label = getattr(self.win, '_player_label', None)
        if label is None:
            return
        server = self.server
        if server is not None and server.running():
            label.setText(f'Экран: {server.port}')
            label.setToolTip(f'Трансляция экрана игрока на порту {server.port}')
            label.show()
        else:
            label.setText('')
            label.hide()

    def shutdown(self):
        if self.dialog is not None:
            self.dialog.close()
            self.dialog = None
        self.stop()
