"""Клиент Long Story Short Character API v1.

OAuth 2.0 Authorization Code + PKCE (S256), без client_secret.
Токены живут только в пользовательской конфигурации, не в файлах боя.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import Request, urlopen

CLIENT_ID = 'dnd-battle-simulator'
ORIGIN = 'https://renegats.github.io'
REDIRECT_URI = 'https://renegats.github.io/DnDBattleSimulator/lss/callback/'
SCOPE = 'room:read room:command'
AUTHORIZE_URL = 'https://longstoryshort.app/oauth/authorize/'
TOKEN_URL = 'https://api.longstoryshort.app/oauth/token'
API_ROOT = 'https://api.longstoryshort.app/character-api/v1/rooms'
DEFAULT_TIMEOUT = 20
SSE_READ_TIMEOUT = 70
REFRESH_SKEW_SECONDS = 60
PORT_MIN = 1024
PORT_MAX = 65535
REQUEST_ID_RE = re.compile(r'^[a-zA-Z0-9_-]{1,128}$')
ROOM_ID_RE = re.compile(r'^[a-fA-F0-9]{24}$')
REFRESH_ID_RE = re.compile(
    r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89aAbB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$'
)


class LssError(Exception):
    """Ошибка API или авторизации LSS."""

    def __init__(self, message, *, status=None, code=None, payload=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.payload = payload


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def generate_code_verifier(nbytes=64) -> str:
    """PKCE verifier: 43–128 символов из unreserved-набора."""
    verifier = secrets.token_urlsafe(nbytes)
    verifier = re.sub(r'[^A-Za-z0-9._~-]', '', verifier)
    if len(verifier) < 43:
        verifier = (verifier + secrets.token_urlsafe(43))[:43]
    return verifier[:128]


def code_challenge_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode('ascii')).digest()
    return _b64url(digest)


def generate_state(port=None) -> str:
    """Случайный state. Если задан локальный порт, он кодируется в хвосте."""
    nonce = secrets.token_urlsafe(24)
    if port is None:
        return nonce
    port = int(port)
    if port < PORT_MIN or port > PORT_MAX:
        raise ValueError('локальный порт должен быть в диапазоне 1024..65535')
    return f'{nonce}.{port}'


def parse_state_port(state) -> int | None:
    text = str(state or '')
    match = re.search(r'(?:^|[.~_-])(?:p|port)?[=:]?(\d{4,5})$', text, re.I)
    if match is None:
        match = re.search(r'(?:port|p)[=:_-](\d{4,5})', text, re.I)
    if match is None:
        return None
    port = int(match.group(1))
    if PORT_MIN <= port <= PORT_MAX:
        return port
    return None


def generate_ext_room_id() -> str:
    return 'dndbs-' + uuid.uuid4().hex


def generate_refresh_id() -> str:
    return str(uuid.uuid4())


def generate_request_id() -> str:
    return uuid.uuid4().hex


def default_config_dir() -> str:
    if os.name == 'nt':
        base = os.environ.get('APPDATA') or os.path.expanduser('~')
    else:
        base = os.environ.get('XDG_CONFIG_HOME') or os.path.join(
            os.path.expanduser('~'), '.config')
    return os.path.join(base, 'DnDBattleSimulator')


def default_session_path() -> str:
    return os.path.join(default_config_dir(), 'lss_session.json')


def parse_callback_input(text: str) -> dict:
    """Достаёт code/state/error из URL, query-строки или голого кода."""
    raw = str(text or '').strip()
    result = {'code': '', 'state': '', 'error': '', 'error_description': ''}
    if not raw:
        return result
    query = raw
    if '://' in raw or raw.startswith('?'):
        parsed = urlparse(raw if '://' in raw else 'http://local/' + raw)
        query = parsed.query or parsed.fragment
    elif '=' in raw and ('code=' in raw or 'error=' in raw or 'state=' in raw):
        query = raw[1:] if raw.startswith('?') else raw
    else:
        result['code'] = raw
        return result
    values = parse_qs(query, keep_blank_values=True)
    for key in result:
        items = values.get(key) or []
        result[key] = items[0] if items else ''
    return result


def build_authorize_url(*, state, code_challenge, ext_room_id, room_name=None,
                        room_id=None, client_id=CLIENT_ID, redirect_uri=REDIRECT_URI,
                        scope=SCOPE) -> str:
    params = {
        'response_type': 'code',
        'client_id': client_id,
        'redirect_uri': redirect_uri,
        'scope': scope,
        'state': state,
        'code_challenge': code_challenge,
        'code_challenge_method': 'S256',
        'ext_room_id': ext_room_id,
    }
    name = (room_name or '').strip()
    if name:
        params['room_name'] = name[:128]
    if room_id:
        params['room_id'] = room_id
    return AUTHORIZE_URL + '?' + urlencode(params)


class TokenStore:
    """Локальное хранилище сессии LSS. Файл не должен попадать в git и в сейв боя."""

    def __init__(self, path=None):
        self.path = path or default_session_path()
        self._lock = threading.RLock()

    def load(self) -> dict:
        with self._lock:
            if not os.path.isfile(self.path):
                return {}
            try:
                with open(self.path, 'r', encoding='utf-8') as handle:
                    data = json.load(handle)
            except (OSError, json.JSONDecodeError):
                return {}
            return data if isinstance(data, dict) else {}

    def save(self, data: dict) -> None:
        with self._lock:
            folder = os.path.dirname(self.path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            tmp = self.path + '.tmp'
            payload = dict(data or {})
            with open(tmp, 'w', encoding='utf-8') as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def clear(self) -> None:
        with self._lock:
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass


def _strip_payload(data):
    if isinstance(data, dict):
        return {str(key).strip(): _strip_payload(value) for key, value in data.items()}
    if isinstance(data, list):
        return [_strip_payload(item) for item in data]
    if isinstance(data, str):
        return data.strip()
    return data


def _read_json(response):
    raw = response.read()
    if not raw:
        return {}
    try:
        return _strip_payload(json.loads(raw.decode('utf-8')))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LssError('Сервер LSS вернул не JSON') from exc


def http_json(method, url, *, body=None, headers=None, timeout=DEFAULT_TIMEOUT,
              opener=None):
    payload = None
    req_headers = {'Accept': 'application/json'}
    if headers:
        req_headers.update(headers)
    if body is not None:
        payload = json.dumps(body).encode('utf-8')
        req_headers['Content-Type'] = 'application/json'
    request = Request(url, data=payload, headers=req_headers, method=method)
    open_fn = opener or urlopen
    try:
        with open_fn(request, timeout=timeout) as response:
            status = getattr(response, 'status', 200)
            data = _read_json(response)
            return status, data, dict(getattr(response, 'headers', {}) or {})
    except HTTPError as exc:
        raw = b''
        try:
            raw = exc.read() or b''
        except Exception:
            raw = b''
        parsed = {}
        if raw:
            try:
                parsed = _strip_payload(json.loads(raw.decode('utf-8')))
            except Exception:
                parsed = {'error': raw.decode('utf-8', 'replace')}
        retry_after = None
        if exc.headers:
            retry_after = exc.headers.get('Retry-After')
        raise LssError(
            _error_message(exc.code, parsed),
            status=exc.code,
            code=(parsed.get('error') or parsed.get('code') if isinstance(parsed, dict) else None),
            payload={'body': parsed, 'retry_after': retry_after},
        ) from exc
    except URLError as exc:
        raise LssError(f'Нет связи с LSS: {exc.reason}') from exc


def _error_message(status, payload):
    if isinstance(payload, dict):
        for key in ('error_description', 'message', 'error', 'code'):
            value = payload.get(key)
            if value:
                return f'LSS {status}: {value}'
    return f'LSS ответил кодом {status}'


class LssClient:
    """HTTP-клиент комнаты: токены, состав, снимки, команды, SSE."""

    def __init__(self, store=None, *, opener=None, sleeper=None, clock=None):
        self.store = store or TokenStore()
        self.opener = opener
        self.sleeper = sleeper or time.sleep
        self.clock = clock or time.time
        self._refresh_lock = threading.Lock()
        self.session = self.store.load()

    def reload(self):
        self.session = self.store.load()
        return self.session

    def save_session(self, data):
        merged = dict(self.session or {})
        merged.update(data or {})
        self.session = merged
        self.store.save(merged)
        return merged

    def clear_session(self):
        self.session = {}
        self.store.clear()

    @property
    def connected(self) -> bool:
        return bool((self.session or {}).get('access_token') and (self.session or {}).get('room_id'))

    def access_token(self) -> str:
        return str((self.session or {}).get('access_token') or '')

    def room_id(self) -> str:
        return str((self.session or {}).get('room_id') or '')

    def room_code(self) -> str:
        return str((self.session or {}).get('room_code') or '')

    def ensure_ext_room_id(self) -> str:
        current = str((self.session or {}).get('ext_room_id') or '')
        if current:
            return current
        value = generate_ext_room_id()
        self.save_session({'ext_room_id': value})
        return value

    def exchange_code(self, code, verifier, *, redirect_uri=REDIRECT_URI):
        body = {
            'grant_type': 'authorization_code',
            'client_id': CLIENT_ID,
            'code': str(code).strip(),
            'redirect_uri': redirect_uri,
            'code_verifier': verifier,
        }
        _status, data, _headers = http_json(
            'POST', TOKEN_URL, body=body, opener=self.opener)
        return self._store_token_response(data, keep_room_code=True)

    def refresh_tokens(self, *, force=False):
        with self._refresh_lock:
            self.reload()
            session = self.session or {}
            refresh_token = session.get('refresh_token')
            if not refresh_token:
                raise LssError('Нет refresh_token — подключите комнату заново')
            expires_at = float(session.get('expires_at') or 0)
            if not force and expires_at and self.clock() < expires_at - REFRESH_SKEW_SECONDS:
                return session
            refresh_id = session.get('pending_refresh_id') or generate_refresh_id()
            if not REFRESH_ID_RE.match(refresh_id):
                refresh_id = generate_refresh_id()
            self.save_session({'pending_refresh_id': refresh_id})
            body = {
                'grant_type': 'refresh_token',
                'client_id': CLIENT_ID,
                'refresh_token': refresh_token,
                'refresh_id': refresh_id,
            }
            try:
                _status, data, _headers = self._token_request_with_retry(body)
            except LssError as exc:
                if exc.status == 400 and (exc.code == 'invalid_grant' or
                                          'invalid_grant' in str(exc)):
                    previous = dict(self.session or {})
                    self.reload()
                    current = self.session or {}
                    if (current.get('access_token') and
                            current.get('access_token') != previous.get('access_token')):
                        return current
                raise
            stored = self._store_token_response(data, keep_room_code=True)
            stored.pop('pending_refresh_id', None)
            self.session = stored
            self.store.save(stored)
            return stored

    def _token_request_with_retry(self, body):
        try:
            return http_json('POST', TOKEN_URL, body=body, opener=self.opener)
        except LssError as exc:
            if exc.status != 429:
                raise
            wait = 1
            try:
                wait = max(1, int((exc.payload or {}).get('retry_after') or 1))
            except (TypeError, ValueError):
                wait = 1
            self.sleeper(wait)
            return http_json('POST', TOKEN_URL, body=body, opener=self.opener)

    def _store_token_response(self, data, *, keep_room_code):
        data = _strip_payload(data or {})
        now = self.clock()
        expires_in = int(data.get('expires_in') or 900)
        update = {
            'access_token': data.get('access_token'),
            'refresh_token': data.get('refresh_token'),
            'token_type': data.get('token_type') or 'Bearer',
            'expires_in': expires_in,
            'expires_at': now + expires_in,
            'room_id': data.get('room_id') or (self.session or {}).get('room_id'),
            'scope': data.get('scope') or (self.session or {}).get('scope') or SCOPE,
        }
        if data.get('room_code'):
            update['room_code'] = data.get('room_code')
        elif keep_room_code and (self.session or {}).get('room_code'):
            update['room_code'] = self.session.get('room_code')
        update['pending_refresh_id'] = None
        return self.save_session(update)

    def ensure_fresh_token(self):
        self.reload()
        session = self.session or {}
        if not session.get('access_token'):
            raise LssError('Комната LSS не подключена')
        expires_at = float(session.get('expires_at') or 0)
        if expires_at and self.clock() >= expires_at - REFRESH_SKEW_SECONDS:
            self.refresh_tokens(force=True)
        return self.access_token()

    def _api_url(self, suffix):
        room = self.room_id()
        if not room:
            raise LssError('Нет room_id')
        return f'{API_ROOT}/{room}{suffix}'

    def _authorized(self, method, suffix, *, body=None, retry=True):
        token = self.ensure_fresh_token()
        headers = {'Authorization': f'Bearer {token}'}
        try:
            return http_json(method, self._api_url(suffix), body=body,
                             headers=headers, opener=self.opener)
        except LssError as exc:
            if retry and exc.status == 401:
                self.refresh_tokens(force=True)
                return self._authorized(method, suffix, body=body, retry=False)
            raise

    def get_roster(self):
        _status, data, _headers = self._authorized('GET', '/characters')
        characters = data.get('characters') if isinstance(data, dict) else None
        return list(characters or [])

    def get_character(self, character_id):
        _status, data, _headers = self._authorized(
            'GET', f'/characters/{character_id}')
        return data

    def post_command(self, character_id, action, request_id=None):
        request_id = request_id or generate_request_id()
        if not REQUEST_ID_RE.match(request_id):
            raise LssError('Некорректный requestId')
        body = {'requestId': request_id, 'action': dict(action)}
        _status, data, _headers = self._authorized(
            'POST', f'/characters/{character_id}/commands', body=body)
        return data

    def get_command(self, character_id, request_id):
        _status, data, _headers = self._authorized(
            'GET', f'/characters/{character_id}/commands/{request_id}')
        return data

    def open_events(self, *, timeout=SSE_READ_TIMEOUT):
        token = self.ensure_fresh_token()
        request = Request(
            self._api_url('/events'),
            headers={
                'Authorization': f'Bearer {token}',
                'Accept': 'text/event-stream',
            },
            method='GET',
        )
        open_fn = self.opener or urlopen
        try:
            return open_fn(request, timeout=timeout)
        except HTTPError as exc:
            if exc.code == 401:
                self.refresh_tokens(force=True)
                token = self.access_token()
                request = Request(
                    self._api_url('/events'),
                    headers={
                        'Authorization': f'Bearer {token}',
                        'Accept': 'text/event-stream',
                    },
                    method='GET',
                )
                return open_fn(request, timeout=timeout)
            raise LssError(f'Поток событий недоступен ({exc.code})', status=exc.code) from exc


class SseParser:
    """Разбор text/event-stream: пары (event, data)."""

    def __init__(self):
        self._buffer = ''
        self._event = 'message'
        self._data = []

    def feed(self, chunk: str):
        if not chunk:
            return []
        self._buffer += chunk.replace('\r\n', '\n').replace('\r', '\n')
        events = []
        while '\n' in self._buffer:
            line, self._buffer = self._buffer.split('\n', 1)
            item = self._consume_line(line)
            if item is not None:
                events.append(item)
        return events

    def _consume_line(self, line):
        if line == '':
            if not self._data and self._event == 'message':
                self._event = 'message'
                return None
            payload = '\n'.join(self._data)
            event = self._event or 'message'
            self._event = 'message'
            self._data = []
            return event, payload
        if line.startswith(':'):
            return None
        if ':' in line:
            field, value = line.split(':', 1)
            if value.startswith(' '):
                value = value[1:]
        else:
            field, value = line, ''
        if field == 'event':
            self._event = value
        elif field == 'data':
            self._data.append(value)
        return None


def parse_sse_data(payload):
    text = (payload or '').strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {'raw': text}
    return data if isinstance(data, (dict, list)) else {'value': data}


class CallbackServer:
    """Временный HTTP-сервер на 127.0.0.1 для приёма OAuth callback."""

    def __init__(self, host='127.0.0.1'):
        self.host = host
        self.port = None
        self.result = None
        self._event = threading.Event()
        self._httpd = None
        self._thread = None

    def start(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, _format, *_args):
                return

            def _cors(self):
                self.send_header('Access-Control-Allow-Origin', ORIGIN)
                self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
                self.send_header('Cache-Control', 'no-store')

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self):
                parsed = urlparse(self.path)
                if parsed.path not in ('/callback', '/'):
                    self.send_response(404)
                    self._cors()
                    self.end_headers()
                    return
                values = parse_qs(parsed.query)
                payload = {
                    'code': (values.get('code') or [''])[0],
                    'state': (values.get('state') or [''])[0],
                    'error': (values.get('error') or [''])[0],
                    'error_description': (values.get('error_description') or [''])[0],
                }
                owner.result = payload
                owner._event.set()
                body = (
                    '<!DOCTYPE html><html lang="ru"><meta charset="utf-8">'
                    '<title>Готово</title><body style="font-family:sans-serif;padding:24px">'
                    '<h1>Код передан в симулятор</h1>'
                    '<p>Можно закрыть эту вкладку и вернуться в DnD Battle Simulator.</p>'
                    '</body></html>'
                ).encode('utf-8')
                self.send_response(200)
                self._cors()
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind((self.host, 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, daemon=True, name='lss-oauth-callback')
        self._thread.start()
        return self.port

    def wait(self, timeout=300):
        self._event.wait(timeout)
        return self.result

    def stop(self):
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass


class OAuthFlow:
    """Один заход PKCE: сервер, state, verifier, обмен кода."""

    def __init__(self, client: LssClient):
        self.client = client
        self.server = None
        self.verifier = None
        self.challenge = None
        self.state = None
        self.ext_room_id = None

    def begin(self, *, room_name=None, room_id=None):
        self.server = CallbackServer()
        port = self.server.start()
        self.verifier = generate_code_verifier()
        self.challenge = code_challenge_s256(self.verifier)
        self.state = generate_state(port)
        self.ext_room_id = self.client.ensure_ext_room_id()
        url = build_authorize_url(
            state=self.state,
            code_challenge=self.challenge,
            ext_room_id=self.ext_room_id,
            room_name=room_name,
            room_id=room_id or (self.client.session or {}).get('room_id'),
        )
        self.client.save_session({
            'pending_verifier': self.verifier,
            'pending_state': self.state,
            'ext_room_id': self.ext_room_id,
            'room_name': (room_name or '').strip(),
        })
        return url, port

    def finish_with_payload(self, payload):
        payload = payload or {}
        if payload.get('error'):
            raise LssError(payload.get('error_description') or payload.get('error'))
        state = payload.get('state') or ''
        expected = self.state or (self.client.session or {}).get('pending_state')
        if expected and state and state != expected:
            raise LssError('state не совпал — авторизация отклонена')
        code = (payload.get('code') or '').strip()
        if not code:
            raise LssError('В ответе нет кода авторизации')
        verifier = self.verifier or (self.client.session or {}).get('pending_verifier')
        if not verifier:
            raise LssError('Нет PKCE verifier — начните подключение заново')
        session = self.client.exchange_code(code, verifier)
        session.pop('pending_verifier', None)
        session.pop('pending_state', None)
        self.client.session = session
        self.client.store.save(session)
        return session

    def finish_with_text(self, text):
        return self.finish_with_payload(parse_callback_input(text))

    def wait_callback(self, timeout=300):
        if self.server is None:
            return None
        return self.server.wait(timeout)

    def close(self):
        if self.server is not None:
            self.server.stop()
            self.server = None
