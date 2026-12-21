"""Синхронизация боя с комнатой LSS: SSE, команды, защита от петель."""
from __future__ import annotations

import threading
import time
from contextlib import contextmanager

from entities import register_hp_hook
from lss_api import LssClient, LssError, SseParser, generate_request_id, parse_sse_data
from lss_map import (apply_fields, command_status_text, enemy_from_fields,
                     format_roll_event, format_spell_event, snapshot_fields)

_BLOCK = 0
_BLOCK_LOCK = threading.Lock()
_ACTIVE = None


def commands_blocked() -> bool:
    with _BLOCK_LOCK:
        return _BLOCK > 0


@contextmanager
def block_commands():
    """Автобой и Monte Carlo не должны слать команды в LSS."""
    global _BLOCK
    with _BLOCK_LOCK:
        _BLOCK += 1
    try:
        yield
    finally:
        with _BLOCK_LOCK:
            _BLOCK = max(0, _BLOCK - 1)


def set_active_sync(sync):
    global _ACTIVE
    _ACTIVE = sync


def _on_hp_change(enemy, kind, amount, before, after):
    sync = _ACTIVE
    if sync is None:
        return
    sync.handle_hp_change(enemy, kind, amount, before, after)


register_hp_hook(_on_hp_change)


class LssSync:
    """Живая сессия: состав комнаты, привязки, журнал, исходящие команды."""

    def __init__(self, client=None, *, on_event=None):
        self.client = client or LssClient()
        self.on_event = on_event
        self.roster = []
        self.characters = {}
        self.receive_sse = True
        self.send_commands = True
        self.write_journal = True
        self.status = 'отключено'
        self.last_error = ''
        self._sse_thread = None
        self._sse_stop = threading.Event()
        self._sse_response = None
        self._apply_remote = set()
        self._seen_events = set()
        self._lock = threading.RLock()
        self._command_queue = []

    def emit(self, kind, payload=None):
        if self.on_event is not None:
            try:
                self.on_event(kind, payload)
            except Exception:
                pass

    @property
    def connected(self):
        return self.client.connected

    def apply_session_status(self):
        if self.connected:
            code = self.client.room_code() or self.client.room_id()
            self.status = f'подключено · {code}' if code else 'подключено'
        else:
            self.status = 'отключено'
        self.emit('status', self.status)

    def disconnect(self):
        self.stop_sse()
        self.client.clear_session()
        self.roster = []
        self.characters = {}
        self.status = 'отключено'
        self.emit('status', self.status)
        self.emit('roster', [])

    def refresh_roster(self):
        members = self.client.get_roster()
        detailed = []
        for member in members:
            cid = member.get('characterId')
            state = None
            if cid:
                try:
                    state = self.client.get_character(cid)
                except LssError as exc:
                    state = {
                        'characterId': cid,
                        'freshness': 'missing',
                        'snapshot': None,
                        'error': str(exc),
                    }
            detailed.append({'member': member, 'state': state})
            if cid and state:
                self.characters[cid] = state
        self.roster = detailed
        self.emit('roster', detailed)
        return detailed

    def start_sse(self):
        if not self.connected or not self.receive_sse:
            return
        if self._sse_thread is not None and self._sse_thread.is_alive():
            return
        self._sse_stop.clear()
        self._sse_thread = threading.Thread(
            target=self._sse_loop, daemon=True, name='lss-sse')
        self._sse_thread.start()

    def stop_sse(self):
        self._sse_stop.set()
        response = self._sse_response
        self._sse_response = None
        if response is not None:
            try:
                response.close()
            except Exception:
                pass
        thread = self._sse_thread
        self._sse_thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)

    def _sse_loop(self):
        delay = 1.0
        while not self._sse_stop.is_set():
            if not self.receive_sse or not self.client.connected:
                break
            try:
                self.client.ensure_fresh_token()
                response = self.client.open_events()
                self._sse_response = response
                delay = 1.0
                self.status = 'поток событий открыт'
                self.emit('status', self.status)
                parser = SseParser()
                while not self._sse_stop.is_set():
                    chunk = response.read(512)
                    if not chunk:
                        break
                    text = chunk.decode('utf-8', 'replace') if isinstance(chunk, bytes) else str(chunk)
                    for event, payload in parser.feed(text):
                        self.handle_sse(event, parse_sse_data(payload))
            except Exception as exc:
                self.last_error = str(exc)
                self.emit('error', self.last_error)
            finally:
                response = self._sse_response
                self._sse_response = None
                if response is not None:
                    try:
                        response.close()
                    except Exception:
                        pass
            if self._sse_stop.is_set():
                break
            time.sleep(delay)
            delay = min(15.0, delay * 2)

    def handle_sse(self, event, payload):
        event = event or 'message'
        payload = payload if payload is not None else {}
        if event == 'heartbeat':
            self.emit('heartbeat', payload)
            return
        if event == 'roster':
            characters = payload.get('characters') if isinstance(payload, dict) else payload
            self.emit('roster_raw', characters or [])
            return
        if event == 'character':
            cid = (payload or {}).get('characterId')
            if cid:
                self.characters[cid] = payload
            self.emit('character', payload)
            return
        if event == 'command':
            self.emit('command', payload)
            self.emit('journal', command_status_text(payload))
            return
        if event == 'roll':
            key = self._event_key('roll', payload)
            if key and key in self._seen_events:
                return
            if key:
                self._seen_events.add(key)
            self.emit('roll', payload)
            return
        if event == 'spell.cast':
            key = self._event_key('spell', payload)
            if key and key in self._seen_events:
                return
            if key:
                self._seen_events.add(key)
            self.emit('spell.cast', payload)
            return
        self.emit(event, payload)

    def _event_key(self, prefix, payload):
        payload = payload or {}
        ident = payload.get('id') or payload.get('originRequestId')
        if not ident:
            return None
        origin = payload.get('originRequestId')
        if origin:
            return f'{prefix}:{ident}:{origin}'
        return f'{prefix}:{ident}'

    def find_bound(self, sides, character_id):
        if not character_id:
            return None
        for side in sides or []:
            for enemy in side:
                if getattr(enemy, 'lss_character_id', None) == character_id:
                    return enemy
        return None

    def apply_character_to_battle(self, sides, payload, roster_member=None):
        cid = (payload or {}).get('characterId')
        enemy = self.find_bound(sides, cid)
        if enemy is None:
            return None
        fields = snapshot_fields(payload, roster_member)
        self._apply_remote.add(cid)
        try:
            apply_fields(enemy, fields)
        finally:
            self._apply_remote.discard(cid)
        return enemy

    def add_or_update(self, sides, member, state, *, side=0, place=None):
        cid = (member or {}).get('characterId') or (state or {}).get('characterId')
        existing = self.find_bound(sides, cid)
        fields = snapshot_fields(state, member)
        if existing is not None:
            self._apply_remote.add(cid)
            try:
                apply_fields(existing, fields)
            finally:
                self._apply_remote.discard(cid)
            return existing, False
        enemy = enemy_from_fields(fields, side=side)
        if place is not None:
            place(enemy)
        return enemy, True

    def handle_hp_change(self, enemy, kind, amount, before, after):
        if not self.send_commands or not self.connected:
            return
        if commands_blocked():
            return
        cid = getattr(enemy, 'lss_character_id', None)
        if not cid or cid in self._apply_remote:
            return
        amount = int(amount or 0)
        if amount <= 0:
            return
        if kind == 'damage':
            action = {'type': 'health.damage', 'amount': amount}
        elif kind == 'heal':
            action = {'type': 'health.heal', 'amount': amount}
        elif kind == 'temp':
            action = {'type': 'hp.temp.set', 'amount': max(0, int(after or 0))}
        else:
            return
        self.send_action_async(cid, action)

    def send_temp_hp(self, enemy):
        if not self.send_commands or not self.connected or commands_blocked():
            return
        cid = getattr(enemy, 'lss_character_id', None)
        if not cid or cid in self._apply_remote:
            return
        amount = max(0, int(getattr(enemy, 'temp_hp', 0) or 0))
        self.send_action_async(cid, {'type': 'hp.temp.set', 'amount': amount})

    def send_action_async(self, character_id, action):
        request_id = generate_request_id()

        def worker():
            try:
                receipt = self.client.post_command(character_id, action, request_id=request_id)
                self.emit('command', receipt)
                phase = (receipt or {}).get('phase')
                if phase in ('rejected', 'unknown'):
                    self.emit('journal', command_status_text(receipt))
                    self.emit('error', command_status_text(receipt))
            except LssError as exc:
                text = str(exc)
                if exc.status in (403, 404, 409):
                    text = 'LSS: команда не принята — лист закрыт или нет права room:command'
                self.last_error = text
                self.emit('error', text)
                self.emit('journal', text)
            except Exception as exc:
                self.last_error = str(exc)
                self.emit('error', self.last_error)

        threading.Thread(target=worker, daemon=True, name='lss-command').start()
        return request_id

    def journal_roll(self, payload, sides=None):
        if not self.write_journal:
            return None
        name = self._name_of(payload, sides)
        return format_roll_event(payload, name)

    def journal_spell(self, payload, sides=None):
        if not self.write_journal:
            return None
        name = self._name_of(payload, sides)
        return format_spell_event(payload, name)

    def _name_of(self, payload, sides):
        cid = (payload or {}).get('characterId')
        enemy = self.find_bound(sides, cid) if sides is not None else None
        if enemy is not None:
            return enemy.name
        state = self.characters.get(cid) or {}
        snapshot = state.get('snapshot') or {}
        if snapshot.get('name'):
            return snapshot['name']
        for row in self.roster:
            member = row.get('member') or {}
            if member.get('characterId') == cid:
                return member.get('name')
        return cid
