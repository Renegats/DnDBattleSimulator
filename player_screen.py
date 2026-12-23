"""Экран игрока: снимок боя для браузера и встроенный HTTP/SSE-сервер.

Сервер только читает состояние. Игроки не могут менять карту, хиты или журнал.
Страница самодостаточная: HTML, CSS и JS отдаются с этого же процесса, без CDN.
"""
from __future__ import annotations

import json
import os
import queue
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import portraits
from battle_history import ensure_uid
from battle_round import dex_score
from combat_log import CombatEvent, _hp_subject_side, _strip_hp_fraction
from conditions import active_conditions, condition_color, condition_name, condition_short
from creature_size import canon_size, size_cells
from terrain import KIND_LABEL

DEFAULT_HOST = '0.0.0.0'
DEFAULT_PORT = 8765
HEARTBEAT_SEC = 15.0
DEBOUNCE_SEC = 0.08
SSE_QUEUE_SIZE = 8

SIDE_PALETTE = ['#e74c3c', '#3498db', '#2ecc71', '#f1c40f', '#9b59b6', '#e67e22']

HP_UNHARMED = 'Невредим'
HP_WOUNDED = 'Ранен'
HP_BLOODIED = 'Тяжело ранен'
HP_CRITICAL = 'При смерти'
HP_DOWN = 'Повержен'

_PAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'player_screen.html')

_batch_lock = threading.Lock()
_batch_depth = 0
_live_servers = []
_live_lock = threading.Lock()


def begin_batch():
    """Пометить начало пакетной симуляции: пуши на экран игрока глушатся."""
    global _batch_depth
    with _batch_lock:
        _batch_depth += 1


def end_batch():
    """Снять пометку пакетной симуляции и отдать отложенный снимок, если он был."""
    global _batch_depth
    with _batch_lock:
        _batch_depth = max(0, _batch_depth - 1)
        idle = _batch_depth == 0
    if idle:
        with _live_lock:
            servers = list(_live_servers)
        for server in servers:
            server.flush_after_batch()


def batch_running():
    with _batch_lock:
        return _batch_depth > 0


@contextmanager
def batch_simulation():
    begin_batch()
    try:
        yield
    finally:
        end_batch()


def default_privacy():
    return {
        'show_ally_hp': True,
        'show_enemy_hp': False,
        'show_initiative': True,
        'show_log': True,
        'ally_side': 0,
    }


def normalize_privacy(raw=None):
    data = default_privacy()
    if isinstance(raw, dict):
        for key in ('show_ally_hp', 'show_enemy_hp', 'show_initiative', 'show_log'):
            if key in raw:
                data[key] = bool(raw[key])
        if 'ally_side' in raw:
            try:
                data['ally_side'] = int(raw['ally_side'])
            except (TypeError, ValueError):
                data['ally_side'] = 0
    if data['ally_side'] < 0:
        data['ally_side'] = 0
    return data


def hp_status(hp, max_hp, alive=True):
    """Качественный статус вместо точных хитов."""
    try:
        current = int(hp or 0)
    except (TypeError, ValueError):
        current = 0
    try:
        maximum = int(max_hp or 0)
    except (TypeError, ValueError):
        maximum = 0
    if not alive or current <= 0:
        return HP_DOWN
    if maximum <= 0 or current >= maximum:
        return HP_UNHARMED
    ratio = current / maximum
    if ratio > 0.5:
        return HP_WOUNDED
    if ratio > 0.25:
        return HP_BLOODIED
    return HP_CRITICAL


def lan_ip():
    """Адрес в локальной сети для ссылки игрокам. Без сети — петля."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(('8.8.8.8', 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith('127.'):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith('127.'):
                return ip
    except OSError:
        pass
    return '127.0.0.1'


def load_player_page():
    with open(_PAGE_PATH, 'r', encoding='utf-8') as handle:
        return handle.read()


def _side_color(index, palette=None):
    colors = palette or SIDE_PALETTE
    if not colors:
        return '#888888'
    return colors[int(index) % len(colors)]


def _token_color(enemy, side, palette=None):
    custom = getattr(enemy, 'token_color', None)
    if custom:
        text = str(custom).strip()
        if text:
            return text
    return _side_color(side, palette)


def _pos_of(enemy, battle_map):
    if battle_map is not None:
        pos = battle_map.get_pos(enemy)
        if pos is not None:
            return pos
    return getattr(enemy, 'pos', None)


def _condition_rows(enemy):
    rows = []
    for item in active_conditions(enemy):
        if not isinstance(item, dict):
            continue
        cid = item.get('id')
        rows.append({
            'id': cid,
            'name': condition_name(cid),
            'short': condition_short(cid, item.get('level')),
            'color': condition_color(cid),
        })
    return rows


def _show_exact_hp(side, privacy):
    if int(side) == int(privacy['ally_side']):
        return bool(privacy['show_ally_hp'])
    return bool(privacy['show_enemy_hp'])


def _initiative_key(enemy, side_index, index):
    score = getattr(enemy, 'initiative_score', None)
    missing = score is None
    total = 0 if missing else int(score)
    dex = dex_score(enemy)
    tie = int(getattr(enemy, 'initiative_tie', 0) or 0)
    alive_rank = 0 if getattr(enemy, 'alive', False) else 1
    return (alive_rank, 1 if missing else 0, -total, -dex, -tie, side_index, index)


def _conceal_event_hp(event, privacy):
    """Убрать точные хиты сторон, которым мастер скрыл числа."""
    clone = CombatEvent.from_dict(event.to_dict())
    subject = _hp_subject_side(clone)
    if subject is None:
        if not (privacy['show_ally_hp'] and privacy['show_enemy_hp']):
            clone.hp_before = None
            clone.hp_after = None
            clone.max_hp = None
            if clone.text:
                clone.text = _strip_hp_fraction(clone.text)
        return clone
    if _show_exact_hp(subject, privacy):
        return clone
    clone.hp_before = None
    clone.hp_after = None
    clone.max_hp = None
    if clone.text:
        clone.text = _strip_hp_fraction(clone.text)
    return clone


def _event_for_player(event, privacy):
    """Журнал без точных хитов тех сторон, которым хиты скрыты."""
    if isinstance(event, CombatEvent):
        current = event
    elif isinstance(event, dict):
        current = CombatEvent.from_dict(event)
    else:
        return None
    current = _conceal_event_hp(current, privacy)
    payload = {
        'kind': current.kind,
        'round': current.round,
        'text': current.text,
        'actor': current.actor,
        'target': current.target,
        'actor_side': current.actor_side,
        'target_side': current.target_side,
        'result': current.result,
    }
    if _show_exact_hp_for_event(current, privacy):
        if current.hp_after is not None:
            payload['hp_after'] = current.hp_after
        if current.max_hp is not None:
            payload['max_hp'] = current.max_hp
    return payload


def _show_exact_hp_for_event(event, privacy):
    side = event.target_side
    if event.kind == 'heal' and event.action == 'регенерация':
        side = event.actor_side
    if side is None:
        side = event.actor_side
    if side is None:
        return bool(privacy['show_ally_hp'] and privacy['show_enemy_hp'])
    return _show_exact_hp(side, privacy)


def serialize_player_state(source, privacy=None):
    """Снимок для браузера. Числовые хиты скрытых сторон в JSON не попадают."""
    privacy = normalize_privacy(privacy if privacy is not None
                                else getattr(source, 'player_privacy', None))
    sides = getattr(source, 'sides', None) or []
    side_names = list(getattr(source, 'side_names', None) or [])
    battle_map = getattr(source, 'battle_map', None)
    palette = SIDE_PALETTE
    map_view = getattr(source, 'map_view', None)
    if map_view is not None:
        name = (getattr(map_view, 'opts', None) or {}).get('sides', 'classic')
        try:
            from qt_map_view import SIDE_PALETTES
            palette = SIDE_PALETTES.get(name) or SIDE_PALETTE
        except Exception:
            palette = SIDE_PALETTE

    ally_side = privacy['ally_side']
    if sides and ally_side >= len(sides):
        ally_side = 0
        privacy = dict(privacy)
        privacy['ally_side'] = 0

    active = getattr(source, '_manual_actor', None)
    if active is None:
        active = getattr(source, '_player_actor', None)
    active_uid = ensure_uid(active) if active is not None else None

    tokens = []
    order_rows = []
    for side_index, side in enumerate(sides):
        side_name = side_names[side_index] if side_index < len(side_names) else f'Сторона {side_index + 1}'
        for index, enemy in enumerate(side):
            uid = ensure_uid(enemy)
            pos = _pos_of(enemy, battle_map)
            alive = bool(getattr(enemy, 'alive', False))
            size_key = canon_size(getattr(enemy, 'size', None))
            token = {
                'id': uid,
                'name': str(getattr(enemy, 'name', '') or 'Существо'),
                'x': None if pos is None else pos[0],
                'y': None if pos is None else pos[1],
                'size': size_key,
                'size_cells': size_cells(size_key),
                'side': side_index,
                'side_name': side_name,
                'color': _token_color(enemy, side_index, palette),
                'conditions': _condition_rows(enemy),
                'alive': alive,
                'active': uid == active_uid,
                'ally': side_index == ally_side,
                'hp_status': hp_status(getattr(enemy, 'hp', 0),
                                       getattr(enemy, 'max_hp', 0), alive),
                'portrait': portraits.portrait_key_for_enemy(enemy),
            }
            if _show_exact_hp(side_index, privacy):
                token['hp'] = int(getattr(enemy, 'hp', 0) or 0)
                token['max_hp'] = int(getattr(enemy, 'max_hp', 0) or 0)
                temp = int(getattr(enemy, 'temp_hp', 0) or 0)
                if temp:
                    token['temp_hp'] = temp
            tokens.append(token)
            score = getattr(enemy, 'initiative_score', None)
            order_rows.append((
                _initiative_key(enemy, side_index, index),
                {
                    'id': uid,
                    'name': token['name'],
                    'side': side_index,
                    'side_name': side_name,
                    'color': token['color'],
                    'alive': alive,
                    'active': token['active'],
                    'score': None if score is None else int(score),
                    'hp_status': token['hp_status'],
                    **({'hp': token['hp'], 'max_hp': token['max_hp']}
                       if 'hp' in token else {}),
                },
            ))

    order_rows.sort(key=lambda row: row[0])
    initiative = [row[1] for row in order_rows] if privacy['show_initiative'] else []

    terrain = []
    width = 24
    height = 16
    if battle_map is not None:
        width = int(battle_map.width)
        height = int(battle_map.height)
        records = battle_map.terrain_records() if hasattr(battle_map, 'terrain_records') else []
        for item in records:
            if not item or len(item) < 3:
                continue
            kind = item[2]
            terrain.append({
                'x': int(item[0]),
                'y': int(item[1]),
                'kind': kind,
                'label': KIND_LABEL.get(kind, kind),
            })

    background = None
    bg_path = None
    if map_view is not None:
        bg_path = getattr(map_view, 'background_path', None)
    if not bg_path:
        bg_path = getattr(source, 'map_bg', None)
    if bg_path and os.path.exists(bg_path):
        background = portraits.portrait_stamp(bg_path)

    log = []
    if privacy['show_log']:
        for event in getattr(source, 'battle_events', None) or []:
            row = _event_for_player(event, privacy)
            if row is not None and (row.get('text') or row.get('kind') == 'round_start'):
                log.append(row)

    side_rows = []
    for index, name in enumerate(side_names or [f'Сторона {i + 1}' for i in range(len(sides))]):
        side_rows.append({
            'index': index,
            'name': str(name),
            'color': _side_color(index, palette),
            'ally': index == ally_side,
        })

    return {
        'round': int(getattr(source, 'round_no', 0) or 0),
        'active_id': active_uid,
        'map': {
            'width': width,
            'height': height,
            'terrain': terrain,
            'background': background,
        },
        'sides': side_rows,
        'tokens': tokens,
        'initiative': initiative,
        'log': log,
        'privacy': {
            'show_ally_hp': bool(privacy['show_ally_hp']),
            'show_enemy_hp': bool(privacy['show_enemy_hp']),
            'show_initiative': bool(privacy['show_initiative']),
            'show_log': bool(privacy['show_log']),
            'ally_side': int(ally_side),
        },
    }


def empty_player_state(privacy=None):
    privacy = normalize_privacy(privacy)
    return {
        'round': 0,
        'active_id': None,
        'map': {'width': 24, 'height': 16, 'terrain': [], 'background': None},
        'sides': [],
        'tokens': [],
        'initiative': [],
        'log': [],
        'privacy': privacy,
    }


class _PlayerHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'DnDPlayerScreen/1.0'

    def log_message(self, _format, *_args):
        return

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/':
            self._send_page()
            return
        if path == '/api/state':
            self._send_json(self.server.owner.snapshot())
            return
        if path == '/api/events':
            self._serve_sse()
            return
        if path.startswith('/api/portrait/'):
            self._send_portrait(path[len('/api/portrait/'):])
            return
        if path == '/api/map-background':
            self._send_map_background()
            return
        self._send_text(404, 'Не найдено')

    def do_POST(self):
        self._reject_write()

    def do_PUT(self):
        self._reject_write()

    def do_PATCH(self):
        self._reject_write()

    def do_DELETE(self):
        self._reject_write()

    def do_HEAD(self):
        path = urlparse(self.path).path
        if path in ('/', '/api/state', '/api/events'):
            self.send_response(200)
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            return
        if path.startswith('/api/portrait/'):
            self._send_portrait(path[len('/api/portrait/'):], head=True)
            return
        if path == '/api/map-background':
            self._send_map_background(head=True)
            return
        self.send_response(404)
        self.end_headers()

    def _reject_write(self):
        body = json.dumps({'error': 'Сервер экрана игрока только читает состояние боя.'},
                          ensure_ascii=False).encode('utf-8')
        self.send_response(405)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Allow', 'GET, HEAD')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, code, text):
        body = str(text).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, body, content_type, *, cache='no-store', head=False):
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _send_portrait(self, key, head=False):
        key = (key or '').strip().strip('/')
        resolved = portraits.resolve_portrait(key)
        if resolved is None:
            self._send_text(404, 'Портрет не найден')
            return
        path, mime = resolved
        try:
            with open(path, 'rb') as handle:
                body = handle.read()
        except OSError:
            self._send_text(404, 'Портрет не найден')
            return
        self._send_bytes(body, mime, cache='public, max-age=86400, immutable', head=head)

    def _send_map_background(self, head=False):
        resolved = self.server.owner.map_background()
        if resolved is None:
            self._send_text(404, 'Фон карты не задан')
            return
        path, mime = resolved
        try:
            with open(path, 'rb') as handle:
                body = handle.read()
        except OSError:
            self._send_text(404, 'Фон карты не задан')
            return
        stamp = portraits.portrait_stamp(path) or 'bg'
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'public, max-age=3600')
        self.send_header('ETag', f'"{stamp}"')
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _send_page(self):
        body = self.server.owner.page_bytes()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _serve_sse(self):
        owner = self.server.owner
        client = owner.add_client()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'keep-alive')
        self.send_header('X-Accel-Buffering', 'no')
        self.end_headers()
        try:
            self.wfile.write(b'retry: 1500\n\n')
            self.wfile.flush()
            self._write_sse('state', owner.snapshot())
            while not owner.stopped():
                try:
                    item = client.get(timeout=owner.heartbeat_sec)
                except queue.Empty:
                    self.wfile.write(b': heartbeat\n\n')
                    self.wfile.flush()
                    continue
                if item is None:
                    break
                kind, payload = item
                self._write_sse(kind, payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            owner.remove_client(client)

    def _write_sse(self, kind, payload):
        data = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        chunk = f'event: {kind}\ndata: {data}\n\n'.encode('utf-8')
        self.wfile.write(chunk)
        self.wfile.flush()


class _BoundServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def __init__(self, address, handler, owner):
        self.owner = owner
        super().__init__(address, handler)


class PlayerScreenServer:
    """HTTP + SSE. publish() можно звать с главного потока Qt."""

    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, heartbeat_sec=HEARTBEAT_SEC,
                 debounce_sec=DEBOUNCE_SEC):
        self.host = host
        self.requested_port = int(port)
        self.port = int(port)
        self.heartbeat_sec = float(heartbeat_sec)
        self.debounce_sec = float(debounce_sec)
        self._httpd = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._state = empty_player_state()
        self._page = None
        self._clients = []
        self._debounce = None
        self._pending = None
        self._held_during_batch = None
        self._seq = 0
        self._map_bg_path = None

    def page_bytes(self):
        if self._page is None:
            self._page = load_player_page().encode('utf-8')
        return self._page

    def snapshot(self):
        with self._lock:
            return json.loads(json.dumps(self._state, ensure_ascii=False))

    def set_map_background(self, path):
        with self._lock:
            self._map_bg_path = path if path and os.path.exists(path) else None

    def map_background(self):
        with self._lock:
            path = self._map_bg_path
        if not path or not os.path.exists(path) or os.path.getsize(path) <= 0:
            return None
        return path, portraits.mime_for_path(path)

    def viewer_count(self):
        with self._lock:
            return len(self._clients)

    def stopped(self):
        return self._stop.is_set()

    def running(self):
        return self._httpd is not None and not self._stop.is_set()

    def start(self):
        if self.running():
            return self.port
        self._stop.clear()
        self._page = load_player_page().encode('utf-8')
        httpd = self._bind(self.requested_port)
        self._httpd = httpd
        self.port = int(httpd.server_address[1])
        self._thread = threading.Thread(
            target=httpd.serve_forever, name='player-screen-http', daemon=True)
        self._thread.start()
        with _live_lock:
            if self not in _live_servers:
                _live_servers.append(self)
        return self.port

    def _bind(self, port):
        try:
            return _BoundServer((self.host, int(port)), _PlayerHandler, self)
        except OSError:
            if int(port) == 0:
                raise
            return _BoundServer((self.host, 0), _PlayerHandler, self)

    def stop(self):
        self._stop.set()
        timer = None
        with self._lock:
            timer = self._debounce
            self._debounce = None
            self._pending = None
            clients = list(self._clients)
            self._clients.clear()
        if timer is not None:
            timer.cancel()
        for client in clients:
            try:
                client.put_nowait(None)
            except queue.Full:
                try:
                    client.get_nowait()
                except queue.Empty:
                    pass
                try:
                    client.put_nowait(None)
                except queue.Full:
                    pass
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        with _live_lock:
            if self in _live_servers:
                _live_servers.remove(self)

    def publish(self, state, *, debounce=True):
        """Принять новый снимок. Во время Monte Carlo пуш откладывается."""
        if self.stopped() or not self.running():
            with self._lock:
                self._state = state
            return
        if batch_running():
            with self._lock:
                self._held_during_batch = state
            return
        if not debounce or self.debounce_sec <= 0:
            self._emit(state)
            return
        with self._lock:
            self._pending = state
            if self._debounce is not None:
                self._debounce.cancel()
            timer = threading.Timer(self.debounce_sec, self._flush_pending)
            timer.daemon = True
            self._debounce = timer
            timer.start()

    def flush(self):
        self._flush_pending()

    def flush_after_batch(self):
        held = None
        with self._lock:
            held = self._held_during_batch
            self._held_during_batch = None
        if held is not None and self.running() and not self.stopped():
            self.publish(held, debounce=False)

    def _flush_pending(self):
        with self._lock:
            state = self._pending
            self._pending = None
            self._debounce = None
        if state is not None:
            self._emit(state)

    def _emit(self, state):
        payload = dict(state)
        with self._lock:
            self._seq += 1
            payload['seq'] = self._seq
            self._state = payload
            clients = list(self._clients)
        for client in clients:
            try:
                client.put_nowait(('state', payload))
            except queue.Full:
                try:
                    client.get_nowait()
                except queue.Empty:
                    pass
                try:
                    client.put_nowait(('state', payload))
                except queue.Full:
                    pass

    def add_client(self):
        client = queue.Queue(maxsize=SSE_QUEUE_SIZE)
        with self._lock:
            self._clients.append(client)
        return client

    def remove_client(self, client):
        with self._lock:
            if client in self._clients:
                self._clients.remove(client)

    def local_url(self):
        return f'http://127.0.0.1:{self.port}/'

    def lan_url(self):
        return f'http://{lan_ip()}:{self.port}/'
