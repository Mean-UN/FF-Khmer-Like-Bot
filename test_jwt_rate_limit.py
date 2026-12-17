import tempfile
import unittest
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import requests

from jwt_rate_limit import JwtRateLimit


class JwtRateLimitTests(unittest.TestCase):
    def test_wait_rechecks_quota_without_long_sleeps(self):
        limiter = JwtRateLimit('unused')
        with patch.object(limiter, 'reserve', side_effect=[60, 1, 0]) as reserve, patch('jwt_rate_limit.time.sleep') as sleep:
            limiter.wait()
            self.assertEqual(reserve.call_count, 3)
            self.assertEqual([call.args for call in sleep.call_args_list], [(1,), (1,)])

    def test_refresh_reserves_before_each_auth_attempt(self):
        import lssj
        events = []
        def authenticate(*args):
            events.append('auth')
            raise ValueError('mock login failure')
        with patch.object(lssj.token_refresh_rate_limit, 'wait', side_effect=lambda: events.append('reserve')), \
             patch.object(lssj.jwt_protocol, 'generate_access_token', side_effect=authenticate), \
             patch.object(lssj.time, 'sleep'):
            with self.assertRaises(ValueError):
                lssj.fetch_guest_jwt_for_like_with_retry('123', 'fake', max_retries=2)
        self.assertEqual(events, ['reserve', 'auth', 'reserve', 'auth'])

    def test_refresh_limiter_is_configured_for_100_per_minute(self):
        import lssj
        self.assertEqual(lssj.token_refresh_rate_limit.limit, 100)
        self.assertEqual(lssj.token_refresh_rate_limit.window, 60)

    def test_sliding_window_and_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'quota.sqlite3')
            limiter = JwtRateLimit(path)
            with patch('jwt_rate_limit.time.time', return_value=1000):
                self.assertEqual([limiter.reserve() for _ in range(limiter.LIMIT)], [0] * limiter.LIMIT)
                self.assertEqual(JwtRateLimit(path).reserve(), 60)
            with patch('jwt_rate_limit.time.time', return_value=1059.1):
                self.assertEqual(limiter.reserve(), 1)
            with patch('jwt_rate_limit.time.time', return_value=1060):
                self.assertEqual(limiter.reserve(), 0)

    def test_refresh_limiter_enforces_spacing_between_grants(self):
        with tempfile.TemporaryDirectory() as folder:
            limiter = JwtRateLimit(str(Path(folder) / 'paced.sqlite3'), limit=45,
                                   window=60, min_interval=1.25)
            with patch('jwt_rate_limit.time.time', return_value=1000):
                self.assertEqual(limiter.reserve(), 0)
            with patch('jwt_rate_limit.time.time', return_value=1000.5):
                self.assertAlmostEqual(limiter.reserve(), 0.75)
            with patch('jwt_rate_limit.time.time', return_value=1001.25):
                self.assertEqual(limiter.reserve(), 0)

    def test_oauth_429_retry_honors_retry_after(self):
        import requests
        import lssj
        response = requests.Response()
        response.status_code = 429
        response.headers['Retry-After'] = '7'
        failure = requests.HTTPError('rate limited', response=response)
        good = {'uid': '123', 'token': 'new-token'}
        with patch.object(lssj, 'fetch_guest_jwt_for_like', side_effect=[failure, good]), \
             patch.object(lssj.time, 'sleep') as sleep:
            result = lssj.fetch_guest_jwt_for_like_with_retry('123', 'password', max_retries=3)
        self.assertEqual(result, good)
        sleep.assert_called_once_with(7.0)

    def test_token_refresh_preserves_old_token_when_oauth_is_rate_limited(self):
        import lssj
        with tempfile.TemporaryDirectory() as folder:
            uidpass = Path(folder) / 'uidpass.json'
            token_file = Path(folder) / 'tokens.json'
            uidpass.write_text(json.dumps([
                {'uid': '101', 'password': 'pw1'},
                {'uid': '202', 'password': 'pw2'},
            ]), encoding='utf-8')
            token_file.write_text(json.dumps([
                {'uid': '101', 'token': 'old-101'},
                {'uid': '202', 'token': 'old-202'},
            ]), encoding='utf-8')
            response = requests.Response()
            response.status_code = 429
            rate_limit = requests.HTTPError('rate limited', response=response)
            with patch.object(lssj, 'fetch_guest_jwt_for_like_with_retry',
                              side_effect=[{'uid': '101', 'token': 'new-101'}, rate_limit]):
                lssj.update_tokens_from_uidpass(str(uidpass), str(token_file))
            tokens = json.loads(token_file.read_text(encoding='utf-8'))
            self.assertEqual(tokens, [
                {'uid': '101', 'token': 'new-101'},
                {'uid': '202', 'token': 'old-202'},
            ])

    def test_concurrent_workers_share_quota(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / 'quota.sqlite3')
            with patch('jwt_rate_limit.time.time', return_value=1000):
                with ThreadPoolExecutor(max_workers=8) as pool:
                    results = list(pool.map(lambda _: JwtRateLimit(path).reserve(), range(300)))
            self.assertEqual(results.count(0), JwtRateLimit.LIMIT)
            self.assertEqual(results.count(60), 300 - JwtRateLimit.LIMIT)

    def test_jwt_route_has_no_local_rate_limit(self):
        import lssj
        client = lssj.app.test_client()
        with patch.object(lssj.jwt_protocol, 'generate_access_token', return_value=({'uid': '123'}, 'open-id', 'access-token')) as auth, \
             patch.object(lssj.jwt_protocol, 'major_login', return_value={'token': 'header.eyJhY2NvdW50X2lkIjoxfQ.signature'}) as login:
            for response in (client.get('/jwt?uid=123&pw=pw'),
                             client.get('/jwt?uid=123&pw=pw')):
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json['status'], 'success')
            self.assertEqual(auth.call_count, 2)
            self.assertEqual(login.call_count, 2)
            self.assertEqual(client.get('/jwt').status_code, 400)
