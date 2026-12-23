"""OAuth/PKCE, refresh с refresh_id, SSE-парсер и callback GitHub Pages."""
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from lss_api import (CLIENT_ID, REDIRECT_URI, SCOPE, CallbackServer, LssClient,
                     LssError, OAuthFlow, SseParser, TokenStore, build_authorize_url,
                     code_challenge_s256, generate_code_verifier, generate_refresh_id,
                     generate_state, parse_callback_input, parse_sse_data,
                     parse_state_port)


ROOT = Path(__file__).resolve().parents[1]
CALLBACK = ROOT / 'docs' / 'lss' / 'callback' / 'index.html'


class FakeResponse:
    def __init__(self, payload, status=200, headers=None):
        self._payload = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload).encode('utf-8')
        self.status = status
        self.headers = headers or {}

    def read(self, _n=None):
        data = self._payload
        self._payload = b''
        return data

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class TestPkceAndState(unittest.TestCase):
    def test_challenge_is_s256_base64url_without_padding(self):
        verifier = generate_code_verifier()
        self.assertGreaterEqual(len(verifier), 43)
        self.assertLessEqual(len(verifier), 128)
        challenge = code_challenge_s256(verifier)
        self.assertEqual(len(challenge), 43)
        self.assertNotIn('=', challenge)
        digest = hashlib.sha256(verifier.encode('ascii')).digest()
        import base64
        expected = base64.urlsafe_b64encode(digest).rstrip(b'=').decode('ascii')
        self.assertEqual(challenge, expected)

    def test_state_encodes_local_port_in_range(self):
        state = generate_state(54321)
        self.assertEqual(parse_state_port(state), 54321)
        self.assertIsNone(parse_state_port(generate_state()))
        with self.assertRaises(ValueError):
            generate_state(80)
        with self.assertRaises(ValueError):
            generate_state(70000)

    def test_authorize_url_has_pkce_and_room_scope(self):
        url = build_authorize_url(
            state='abc.12345', code_challenge='x' * 43,
            ext_room_id='dndbs-room', room_name='Стол мастера')
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.scheme, 'https')
        self.assertIn('longstoryshort.app/oauth/authorize', url)
        self.assertEqual(query['response_type'], ['code'])
        self.assertEqual(query['client_id'], [CLIENT_ID])
        self.assertEqual(query['redirect_uri'], [REDIRECT_URI])
        self.assertEqual(query['scope'], [SCOPE])
        self.assertEqual(query['code_challenge_method'], ['S256'])
        self.assertEqual(query['ext_room_id'], ['dndbs-room'])
        self.assertEqual(query['room_name'], ['Стол мастера'])
        self.assertNotIn('client_secret', query)

    def test_parse_callback_url_and_raw_code(self):
        parsed = parse_callback_input(
            'https://renegats.github.io/DnDBattleSimulator/lss/callback/'
            '?code=one-time&state=xyz.15000')
        self.assertEqual(parsed['code'], 'one-time')
        self.assertEqual(parsed['state'], 'xyz.15000')
        self.assertEqual(parse_callback_input('bare-code')['code'], 'bare-code')
        denied = parse_callback_input('?error=access_denied&state=s1&error_description=no')
        self.assertEqual(denied['error'], 'access_denied')


class TestTokenExchangeAndRefresh(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TokenStore(os.path.join(self.tmp.name, 'lss_session.json'))
        self.calls = []

        def opener(request, timeout=20):
            body = json.loads(request.data.decode('utf-8')) if request.data else {}
            self.calls.append((request.full_url, body, dict(request.header_items())))
            if body.get('grant_type') == 'authorization_code':
                return FakeResponse({
                    'access_token': 'access-1',
                    'token_type': 'Bearer',
                    'expires_in': 900,
                    'refresh_token': 'aaaaaaaaaaaaaaaaaaaaaaaa.' + ('b' * 43),
                    'room_id': '654000000000000000000001',
                    'room_code': 'Ab3kP9',
                    'scope': SCOPE,
                })
            if body.get('grant_type') == 'refresh_token':
                self.assertIn('refresh_id', body)
                self.assertRegex(
                    body['refresh_id'],
                    r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89aAbB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$')
                return FakeResponse({
                    'access_token': 'access-2',
                    'token_type': 'Bearer',
                    'expires_in': 800,
                    'refresh_token': 'aaaaaaaaaaaaaaaaaaaaaaaa.' + ('c' * 43),
                    'room_id': '654000000000000000000001',
                    'scope': SCOPE,
                })
            raise AssertionError(body)

        self.client = LssClient(self.store, opener=opener, clock=lambda: 1_000.0)

    def tearDown(self):
        self.tmp.cleanup()

    def test_exchange_code_stores_tokens_outside_battle_file(self):
        session = self.client.exchange_code('the-code', 'v' * 43)
        self.assertEqual(session['access_token'], 'access-1')
        self.assertEqual(session['room_code'], 'Ab3kP9')
        saved = self.store.load()
        self.assertEqual(saved['refresh_token'], session['refresh_token'])
        self.assertTrue(self.store.path.startswith(self.tmp.name))
        self.assertEqual(self.calls[0][1]['client_id'], CLIENT_ID)
        self.assertEqual(self.calls[0][1]['redirect_uri'], REDIRECT_URI)
        self.assertNotIn('client_secret', self.calls[0][1])

    def test_refresh_sends_uuid_v4_and_keeps_room_code(self):
        self.client.exchange_code('the-code', 'v' * 43)
        refreshed = self.client.refresh_tokens(force=True)
        self.assertEqual(refreshed['access_token'], 'access-2')
        self.assertEqual(refreshed['room_code'], 'Ab3kP9')
        refresh_body = self.calls[-1][1]
        self.assertEqual(refresh_body['grant_type'], 'refresh_token')
        self.assertEqual(refresh_body['client_id'], CLIENT_ID)
        self.assertNotIn('code_verifier', refresh_body)
        self.assertTrue(refresh_body['refresh_id'])

    def test_pending_refresh_id_is_reused_after_lost_response(self):
        self.client.exchange_code('the-code', 'v' * 43)
        pending = generate_refresh_id()
        self.client.save_session({'pending_refresh_id': pending, 'expires_at': 0})
        self.client.refresh_tokens(force=True)
        self.assertEqual(self.calls[-1][1]['refresh_id'], pending)

    def test_tokens_are_not_required_for_legacy_enemy_dict(self):
        from entities import Attack, Enemy
        enemy = Enemy('Мира', 20, 16, [Attack('Меч', 5, 1, 'd8', 3)], 0)
        data = enemy.to_dict()
        self.assertNotIn('access_token', data)
        self.assertNotIn('refresh_token', data)
        self.assertIsNone(data.get('lss_character_id'))


class TestSseParser(unittest.TestCase):
    def test_parses_named_events_and_heartbeat(self):
        parser = SseParser()
        chunk = (
            'event: roster\n'
            'data: {"characters":[{"characterId":"654000000000000000000002","name":"Мира Янтарная","color":"#FF9800"}]}\n'
            '\n'
            'event: heartbeat\n'
            'data: {}\n'
            '\n'
            'event: roll\n'
            'data: {"id":"roll-1","characterId":"654000000000000000000002","roll":{"total":17,"formula":"1d20+5"}}\n'
            '\n'
        )
        events = parser.feed(chunk)
        self.assertEqual([name for name, _ in events], ['roster', 'heartbeat', 'roll'])
        roster = parse_sse_data(events[0][1])
        self.assertEqual(roster['characters'][0]['name'], 'Мира Янтарная')
        roll = parse_sse_data(events[2][1])
        self.assertEqual(roll['id'], 'roll-1')

    def test_split_chunks_and_comments(self):
        parser = SseParser()
        self.assertEqual(parser.feed(': keep-alive\n'), [])
        self.assertEqual(parser.feed('event: character\n'), [])
        self.assertEqual(parser.feed('data: {"characterId":"aa"'), [])
        events = parser.feed(',"freshness":"missing","snapshot":null}\n\n')
        self.assertEqual(events[0][0], 'character')
        payload = parse_sse_data(events[0][1])
        self.assertEqual(payload['freshness'], 'missing')
        self.assertIsNone(payload['snapshot'])


class TestCallbackPage(unittest.TestCase):
    def test_docs_callback_page_and_nojekyll(self):
        self.assertTrue((ROOT / 'docs' / '.nojekyll').is_file())
        html = CALLBACK.read_text(encoding='utf-8')
        for needle in ('code', 'state', 'error', 'error_description',
                       '127.0.0.1', '1024', '65535', 'Скопировать',
                       '60 секунд', 'URLSearchParams',
                       'автоматически', 'Вручную его вписывать не нужно'):
            self.assertIn(needle, html)
        self.assertIn('lang="ru"', html)

    def test_local_callback_server_receives_code(self):
        server = CallbackServer()
        port = server.start()
        try:
            self.assertGreaterEqual(port, 1024)
            import urllib.request
            url = f'http://127.0.0.1:{port}/callback?code=abc&state=s.{port}'
            with urllib.request.urlopen(url, timeout=3) as response:
                body = response.read().decode('utf-8')
            self.assertIn('симулятор', body)
            result = server.wait(1)
            self.assertEqual(result['code'], 'abc')
        finally:
            server.stop()


class TestOAuthFlowManual(unittest.TestCase):
    def test_state_mismatch_is_rejected(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        client = LssClient(TokenStore(os.path.join(tmp.name, 's.json')))
        flow = OAuthFlow(client)
        flow.state = 'expected'
        flow.verifier = 'v' * 43
        with self.assertRaises(LssError):
            flow.finish_with_payload({'code': 'abc', 'state': 'other'})
