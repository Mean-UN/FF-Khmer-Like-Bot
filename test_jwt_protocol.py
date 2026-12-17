import unittest
import base64
import gzip
import json
import zlib
from unittest.mock import Mock, patch
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
import jwt_protocol as protocol
from proto import MajorLoginRes_pb2

class JwtProtocolTests(unittest.TestCase):
    def test_requests_do_not_share_credentials_or_nested_fields(self):
        first = protocol.build_major_login_request('first', 'first-secret')
        first.memory_available.version = 999
        second = protocol.build_major_login_request('second', 'second-secret')
        self.assertEqual((first.open_id, first.access_token), ('first', 'first-secret'))
        self.assertEqual((second.open_id, second.access_token), ('second', 'second-secret'))
        self.assertEqual(second.memory_available.version, 55)
        self.assertFalse(protocol._MAJOR_LOGIN_TEMPLATE.access_token)
        self.assertFalse(protocol._MAJOR_LOGIN_TEMPLATE.open_id)

    def test_normal_response_skips_decompression_and_decryption(self):
        raw = MajorLoginRes_pb2.MajorLoginRes(token='test-token').SerializeToString()
        with patch.object(protocol, 'decompress_body') as decompress, patch.object(protocol.AES, 'new') as aes:
            self.assertEqual(protocol.parse_login_response(raw)['token'], 'test-token')
        decompress.assert_not_called()
        aes.assert_not_called()

    def test_request_matches_reference(self):
        req = protocol.build_major_login_request('open', 'access')
        self.assertEqual((req.open_id, req.access_token, req.client_version_code), ('open', 'access', '2019121489'))
        self.assertEqual(req.memory_available.version, 55)
        session = Mock()
        session.post.return_value.content = MajorLoginRes_pb2.MajorLoginRes(token='test-token').SerializeToString()
        protocol.major_login(session, 'open', 'access')
        call = session.post.call_args
        self.assertEqual(session.post.call_count, 1)
        self.assertEqual(call.args[0], protocol.MAJOR_LOGIN_URL)
        self.assertEqual(call.args[0], 'https://loginbp.ppmainecoonghj.com/MajorLogin')
        self.assertNotIn('Host', call.kwargs['headers'])
        plain = unpad(AES.new(protocol.PROTO_KEY, AES.MODE_CBC, protocol.PROTO_IV).decrypt(call.kwargs['data']), 16)
        self.assertEqual(plain, protocol.build_ob56_major_login_request('open', 'access'))

    def test_ob56_login_sends_full_body_and_ob56_headers(self):
        body = protocol.build_ob56_major_login_request('open', 'access', 'BD', 'bn')
        self.assertIn(b'1.135.3', body)
        self.assertIn(b'2019121489', body)
        self.assertIn(b'open', body)
        self.assertIn(b'access', body)
        self.assertIn(b'c8e41b7a93f02d56e1a94c7b8203f5d1', body)
        session = Mock()
        session.post.return_value.content = MajorLoginRes_pb2.MajorLoginRes(token='test-token').SerializeToString()
        protocol.major_login(session, 'open', 'access')
        call = session.post.call_args
        headers = call.kwargs['headers']
        self.assertEqual(headers['PlAy_VeR'], '1.135.3')
        self.assertEqual(headers['Ob_VeR'], 'OB56')
        self.assertEqual(headers['ReleaseVersion'], 'OB56')
        self.assertEqual(headers['X-Ga-Sv'], str(int(protocol.time.time())))
        self.assertEqual(headers['Authorization'], 'Bearer')
        self.assertEqual(headers['X-Unity-Version'], '2018.4.12f1')
        plain = unpad(AES.new(protocol.PROTO_KEY, AES.MODE_CBC, protocol.PROTO_IV).decrypt(call.kwargs['data']), 16)
        self.assertEqual(plain, protocol.build_ob56_major_login_request('open', 'access'))
        self.assertIn(b'c8e41b7a93f02d56e1a94c7b8203f5d1', plain)

    def test_login_falls_back_to_fingerprint_host(self):
        import requests
        token = MajorLoginRes_pb2.MajorLoginRes(token='test-token').SerializeToString()
        session = Mock()
        failure = Mock(); failure.raise_for_status.side_effect = requests.HTTPError('boom')
        failure2 = Mock(); failure2.raise_for_status.side_effect = requests.HTTPError('still failing')
        session.post.side_effect = [failure, failure2, Mock(content=token)]
        self.assertEqual(protocol.major_login(session, 'open', 'access')['token'], 'test-token')
        self.assertEqual([call.args[0] for call in session.post.call_args_list],
                         [protocol.MAJOR_LOGIN_URL, protocol.MAJOR_LOGIN_URL, *protocol.MAJOR_LOGIN_FALLBACK_URLS])
        fallback = session.post.call_args_list[2]
        plain = unpad(AES.new(protocol.PROTO_KEY, AES.MODE_CBC, protocol.PROTO_IV).decrypt(fallback.kwargs['data']), 16)
        parsed = protocol.MajorLoginReq_pb2.MajorLogin(); parsed.ParseFromString(plain)
        self.assertEqual(parsed.client_version_code, protocol.CLIENT_VERSION_CODE)
        self.assertEqual(parsed.access_token, 'access')

    def test_login_reports_both_hosts_when_no_token(self):
        session = Mock()
        session.post.return_value.content = b'BR_LOGIN_VERSION_NOT_ALLOW'
        with self.assertRaises(ValueError) as caught:
            protocol.major_login(session, 'open', 'access')
        for url in (protocol.MAJOR_LOGIN_URL, *protocol.MAJOR_LOGIN_FALLBACK_URLS):
            self.assertIn(url, str(caught.exception))

    def test_major_login_429_preserves_retry_after_without_fallback(self):
        import requests
        response = requests.Response()
        response.status_code = 429
        response.headers['Retry-After'] = '120'
        session = Mock()
        session.post.return_value = response
        with self.assertRaises(requests.HTTPError) as caught:
            protocol.major_login(session, 'open', 'access')
        self.assertIs(caught.exception.response, response)
        session.post.assert_called_once()

    def test_response_encodings_preserve_api_fields(self):
        raw = MajorLoginRes_pb2.MajorLoginRes(
            account_id=123, lock_region='SG', token='test-token',
            server_url='https://example.test', tp_url_2='https://tp.example.test',
            aux=MajorLoginRes_pb2.MajorLoginRes.AuxInfo(region='SG', f2=2), auth=b'auth-data').SerializeToString()
        encrypt = lambda b: AES.new(protocol.PROTO_KEY, AES.MODE_CBC, protocol.PROTO_IV).encrypt(pad(b, 16))
        prefixed = bytes(protocol.RESPONSE_PREFIX_SIZE) + raw
        for data in (raw, b'junk\xff'+raw, prefixed, gzip.compress(raw), zlib.compress(raw), zlib.compress(raw)[2:-4], encrypt(raw), encrypt(gzip.compress(raw))):
            with self.subTest(data=data):
                parsed = protocol.parse_login_response(data)
                self.assertEqual(parsed['account_id'], '123')
                self.assertEqual(parsed['lock_region'], 'SG')
                self.assertEqual(parsed['token'], 'test-token')
                self.assertEqual(parsed['tp_url_2'], 'https://tp.example.test')
                self.assertEqual(parsed['aux']['region'], 'SG')
                self.assertEqual(parsed['auth'], 'YXV0aC1kYXRh')

    def test_missing_token_rejected(self):
        for raw in (b'', b'BR_LOGIN_VERSION_NOT_ALLOW', MajorLoginRes_pb2.MajorLoginRes(account_id=123).SerializeToString()):
            with self.assertRaises(ValueError): protocol.parse_login_response(raw)

    def test_regex_fallback_does_not_invent_region(self):
        payload = base64.urlsafe_b64encode(json.dumps({'account_id': 123}).encode()).rstrip(b'=')
        token = b'eyJhbGciOiJIUzI1NiJ9.'+payload+b'.signature'
        raw = b'\xff\x42'+bytes([len(token)])+token+b'H\x7f\xff'
        parsed = protocol.parse_login_response(raw)
        self.assertEqual(parsed['account_id'], '123')
        self.assertNotIn('lock_region', parsed)
        self.assertEqual(parsed['token'].encode(), token)

    def test_oauth_flat_and_nested(self):
        for auth in ({'open_id':'open','access_token':'access'}, {'data':{'open_id':'open','access_token':'access'}}):
            session=Mock(); session.post.return_value.json.return_value=auth
            self.assertEqual(protocol.generate_access_token(session, '123', 'pw', 'secret')[1:], ('open','access'))
            self.assertIn('data', session.post.call_args.kwargs)

    def test_oauth_uses_reference_host_body_and_headers(self):
        session=Mock(); session.post.return_value.json.return_value={'open_id':'open','access_token':'access'}
        protocol.generate_access_token(session, '123', 'pw', 'secret')
        self.assertEqual(session.post.call_count, 1)
        call = session.post.call_args
        self.assertEqual(call.args[0], 'https://ffmconnect.live.gop.garenanow.com/oauth/guest/token/grant')
        self.assertEqual(call.kwargs['data'],
                         'uid=123&password=pw&response_type=token&client_type=2&client_secret=secret&client_id=100067')
        self.assertEqual(call.kwargs['headers']['User-Agent'], protocol.UNITY_USER_AGENT)

    def test_oauth_falls_back_to_garena_host(self):
        import requests
        session=Mock()
        failure=Mock(); failure.raise_for_status.side_effect=requests.HTTPError('boom')
        session.post.side_effect=[failure, Mock(json=Mock(return_value={'open_id':'open','access_token':'access'}))]
        self.assertEqual(protocol.generate_access_token(session, '123', 'pw', 'secret')[1:], ('open','access'))
        self.assertEqual([call.args[0] for call in session.post.call_args_list],
                         [protocol.OAUTH_URL, *protocol.OAUTH_FALLBACK_URLS])
        self.assertEqual(session.post.call_args_list[1].kwargs['data']['uid'], '123')

    def test_oauth_429_does_not_send_immediate_fallback_request(self):
        import requests
        session = Mock()
        response = Mock(status_code=429, headers={"Retry-After": "10"})
        failure = requests.HTTPError("rate limited", response=response)
        failed_response = Mock()
        failed_response.raise_for_status.side_effect = failure
        session.post.return_value = failed_response
        with self.assertRaises(requests.HTTPError) as caught:
            protocol.generate_access_token(session, '123', 'pw', 'secret')
        self.assertIs(caught.exception.response, response)
        session.post.assert_called_once()

    def test_oauth_failure_names_both_hosts(self):
        session=Mock(); session.post.return_value.json.return_value={'error':'invalid'}
        with self.assertRaises(ValueError) as caught:
            protocol.generate_access_token(session, '123', 'pw', 'secret')
        self.assertEqual(session.post.call_count, 2)
        for url in (protocol.OAUTH_URL, *protocol.OAUTH_FALLBACK_URLS):
            self.assertIn(url, str(caught.exception))

class JwtRouteTests(unittest.TestCase):
    def test_routes_and_refresh(self):
        import lssj
        client=lssj.app.test_client()
        with patch.object(lssj.token_refresh_rate_limit, 'wait'), patch.object(protocol, 'generate_access_token', return_value=({'open_id':'open'}, 'open', 'access')), patch.object(protocol, 'inspect_token', return_value={'open_id':'open'}), patch.object(protocol, 'major_login', return_value={'account_id':'123', 'lock_region':'SG', 'token':'test-token'}):
            for response in (client.get('/jwt?uid=123&pw=pw'), client.post('/jwt', json={'access_token':'access'})):
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json['MajorLogin']['jwt_token'], 'test-token')
                self.assertNotIn('TokenValidation', response.json)
            refreshed = lssj.fetch_guest_jwt_for_like('123','pw')
            self.assertEqual(refreshed['region'], 'SG')
            self.assertNotIn('validation', refreshed)
        self.assertEqual(client.get('/jwt').status_code, 400)
        with patch.object(protocol, 'inspect_token', return_value={'open_id':'open'}), patch.object(protocol, 'major_login', side_effect=ValueError('no token')):
            self.assertEqual(client.post('/jwt', json={'access_token':'access'}).status_code, 502)

class JwtRefreshTests(unittest.TestCase):
    def token(self, **overrides):
        import time
        claims = {'account_id':123, 'lock_region':'SG', 'exp':int(time.time())+3600}
        claims.update(overrides)
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b'=').decode()
        return 'eyJhbGciOiJIUzI1NiJ9.'+payload+'.'+base64.urlsafe_b64encode(b'x'*32).rstrip(b'=').decode()

    def test_refresh_returns_jwt_without_profile_validation_call(self):
        import lssj
        session = Mock()
        token = self.token()
        with patch.object(lssj.token_refresh_rate_limit, 'wait'), \
             patch.object(protocol, 'generate_access_token', return_value=({}, 'open', 'access')), \
             patch.object(protocol, 'major_login', return_value={'token':token, 'account_id':'123', 'lock_region':'SG'}):
            result = lssj.fetch_guest_jwt_for_like('123', 'password', session=session)
        self.assertEqual(result['token'], token)
        self.assertNotIn('validation', result)
        session.post.assert_not_called()

    def test_unframed_regex_token_is_rejected(self):
        with self.assertRaises(ValueError):
            protocol.parse_login_response(b'\xff'+self.token().encode()+b'H\x7f\xff')

if __name__ == '__main__': unittest.main()
