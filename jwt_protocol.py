"""Shared JWT login protocol using the supplied OB56 client values."""
import base64
import gzip
import json
import re
import time
import zlib
from datetime import datetime
from urllib.parse import urlencode

import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from google.protobuf.json_format import MessageToDict
from google.protobuf.message import DecodeError
from proto import MajorLoginReq_pb2, MajorLoginRes_pb2

CLIENT_VERSION = "1.135.3"
CLIENT_VERSION_CODE = "2019121489"
RELEASE_VERSION = "OB56"
CLIENT_ID = "100067"
UNITY_VERSION = "2018.4.12f1"
UNITY_USER_AGENT = f"UnityPlayer/{UNITY_VERSION} (UnityWebRequest/1.0, libcurl/8.5.0-DEV)"
OAUTH_USER_AGENT = "GarenaMSDK/5.5.2P3(SM-A515F;Android 12;en-US;IND;)"
# Build/version headers exactly as sent by the supplied reference login.
PLAY_VERSION = "1.135.3"
REQUEST_TIMEOUT = 30
RESPONSE_PREFIX_SIZE = 64
OAUTH_URL = "https://ffmconnect.live.gop.garenanow.com/oauth/guest/token/grant"
OAUTH_FALLBACK_URLS = ("https://100067.connect.garena.com/oauth/guest/token/grant",)
INSPECT_URL = "https://100067.connect.garena.com/oauth/token/inspect"
MAJOR_LOGIN_URL = "https://loginbp.ppmainecoonghj.com/MajorLogin"
MAJOR_LOGIN_FALLBACK_URLS = ("https://loginbp.ggblueshark.com/MajorLogin",)
# OB56 MajorLogin encryption values from the supplied implementation.
PROTO_KEY = b'4>!?DMF*4U+:T$.4'
PROTO_IV = b'tru1*eN!tIC.b}j~'


def oauth_headers(user_agent):
    return {"User-Agent": user_agent, "Connection": "Keep-Alive",
            "Accept-Encoding": "gzip", "Content-Type": "application/x-www-form-urlencoded"}


def read_oauth_credentials(auth):
    """Guest grant replies are flat or wrapped in a data object."""
    inner = auth.get("data", auth) if isinstance(auth, dict) else {}
    if not isinstance(inner, dict) or not inner.get("open_id") or not inner.get("access_token"):
        return None
    return str(inner["open_id"]), inner["access_token"]


def generate_access_token(session, uid, password, client_secret):
    """Reference grant host first, the Garena connect host as a fallback."""
    attempts = [(OAUTH_URL, urlencode([
        ("uid", uid), ("password", password), ("response_type", "token"),
        ("client_type", "2"), ("client_secret", client_secret), ("client_id", CLIENT_ID),
    ]), oauth_headers(UNITY_USER_AGENT))]
    attempts += [(url, {
        "uid": str(uid), "password": password, "response_type": "token",
        "client_type": "2", "client_id": CLIENT_ID, "client_secret": client_secret,
    }, oauth_headers(OAUTH_USER_AGENT)) for url in OAUTH_FALLBACK_URLS]
    failures = []
    for url, body, headers in attempts:
        try:
            response = session.post(url, data=body, headers=headers, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            auth = response.json()
        except (requests.RequestException, ValueError) as exc:
            response = getattr(exc, "response", None)
            # A 429 is a shared guest-grant quota signal. Calling the fallback
            # host immediately only adds another request during the cooldown.
            if response is not None and response.status_code == 429:
                raise
            failures.append(f"{url}: {exc}")
            continue
        credentials = read_oauth_credentials(auth)
        if credentials:
            return auth, credentials[0], credentials[1]
        failures.append(f"{url}: response had no access_token/open_id")
    raise ValueError("Guest authentication did not return access_token/open_id ("
                     + "; ".join(failures) + ")")


def inspect_token(session, token):
    response = session.get(INSPECT_URL, params={"token": token}, timeout=15)
    response.raise_for_status()
    info = response.json()
    if not isinstance(info, dict) or info.get("error") or not info.get("open_id"):
        raise ValueError("Access token inspection did not return open_id")
    return info


def decompress_body(data):
    for decompress in (gzip.decompress, zlib.decompress,
                       lambda value: zlib.decompress(value, -zlib.MAX_WBITS)):
        try:
            return decompress(data)
        except (OSError, EOFError, zlib.error):
            pass
    return data


def parse_login_response(data):
    # Requests normally already decompressed the body. Try the normal protobuf
    # before compression probes, AES, and compatibility offset scanning.
    response = MajorLoginRes_pb2.MajorLoginRes()
    try:
        response.ParseFromString(data)
    except (DecodeError, UnicodeDecodeError):
        pass
    else:
        if response.token:
            return MessageToDict(response, preserving_proto_field_name=True)
    data = decompress_body(data)
    candidates = [data]
    if data and len(data) % AES.block_size == 0:
        try:
            candidates.append(decompress_body(unpad(
                AES.new(PROTO_KEY, AES.MODE_CBC, PROTO_IV).decrypt(data), AES.block_size)))
        except ValueError:
            pass
    for candidate in candidates:
        offsets = ([RESPONSE_PREFIX_SIZE]
                   if len(candidate) > RESPONSE_PREFIX_SIZE else [])
        offsets.extend(range(min(RESPONSE_PREFIX_SIZE, len(candidate))))
        for offset in offsets:
            response = MajorLoginRes_pb2.MajorLoginRes()
            try:
                response.ParseFromString(candidate[offset:])
            except (DecodeError, UnicodeDecodeError):
                continue
            if response.token:
                return MessageToDict(response, preserving_proto_field_name=True)
    # Field 8 is a length-delimited JWT. Preserve its exact bytes even if
    # unrelated trailing fields are malformed. Regex over the response can
    # consume an adjacent protobuf tag as part of the JWT signature.
    for candidate in candidates:
        for position, tag in enumerate(candidate):
            if tag != 0x42:
                continue
            cursor = position + 1
            length = 0
            for shift in range(0, 35, 7):
                if cursor >= len(candidate):
                    break
                value = candidate[cursor]
                cursor += 1
                length |= (value & 0x7f) << shift
                if value < 0x80:
                    if length <= 0 or cursor + length > len(candidate):
                        break
                    raw_token = candidate[cursor:cursor + length]
                    if not re.fullmatch(rb'eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', raw_token):
                        break
                    try:
                        token = raw_token.decode('ascii')
                        payload = token.split('.')[1]
                        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
                        if not isinstance(claims, dict):
                            break
                    except (ValueError, UnicodeError):
                        break
                    result = {"token": token}
                    if claims.get("account_id") is not None:
                        result["account_id"] = str(claims["account_id"])
                    if claims.get("lock_region"):
                        result["lock_region"] = claims["lock_region"]
                    return result
    raise ValueError("MajorLogin did not return a JWT token")


def login_headers():
    """Header set sent by the supplied reference login."""
    return {
        "User-Agent": UNITY_USER_AGENT, "Accept": "*/*", "Accept-Encoding": "deflate, gzip",
        "X-Ga-Sv": str(int(time.time())), "Authorization": "Bearer", "X-GA": "v1 1",
        "ReleaseVersion": RELEASE_VERSION, "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": UNITY_VERSION, "PlAy_VeR": PLAY_VERSION, "Ob_VeR": RELEASE_VERSION,
    }


def fingerprint_login_headers():
    """Older header set kept for the fallback host."""
    return {
        "User-Agent": UNITY_USER_AGENT, "Accept": "*/*", "Accept-Encoding": "deflate, gzip",
        "X-Ga-Sv": str(int(datetime.now().timestamp())), "Authorization": "Bearer",
        "X-GA": "v1 1", "ReleaseVersion": RELEASE_VERSION,
        "Content-Type": "application/x-www-form-urlencoded", "X-Unity-Version": UNITY_VERSION,
    }


def encrypt_game_payload(payload):
    """Encrypt an OB56 game-service protobuf with its shared AES-CBC pair."""
    if not isinstance(payload, bytes):
        payload = payload.SerializeToString()
    return AES.new(PROTO_KEY, AES.MODE_CBC, PROTO_IV).encrypt(pad(payload, AES.block_size))


def encrypt_login_request(request):
    return encrypt_game_payload(request)


def _encode_varint(value):
    if value < 0:
        raise ValueError("MajorLogin integer fields must be non-negative")
    output = bytearray()
    while value > 0x7f:
        output.append((value & 0x7f) | 0x80)
        value >>= 7
    output.append(value)
    return bytes(output)


def _encode_ob56_fields(fields):
    """Encode the full OB56 MajorLogin field map, including newer unknown fields."""
    packet = bytearray()
    for number, value in fields.items():
        if isinstance(value, bool):
            packet.extend(_encode_varint((number << 3) | 0))
            packet.extend(_encode_varint(int(value)))
        elif isinstance(value, int):
            packet.extend(_encode_varint((number << 3) | 0))
            packet.extend(_encode_varint(value))
        elif isinstance(value, (str, bytes)):
            encoded = value.encode("utf-8") if isinstance(value, str) else value
            packet.extend(_encode_varint((number << 3) | 2))
            packet.extend(_encode_varint(len(encoded)))
            packet.extend(encoded)
        else:
            raise TypeError(f"Unsupported MajorLogin field value for field {number}")
    return bytes(packet)


def build_ob56_major_login_request(open_id, access_token, region="BD", lang="bn"):
    """Build the complete OB56 fingerprint request supplied for this project."""
    return _encode_ob56_fields({
        3: datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        4: "free fire", 5: 1, 7: CLIENT_VERSION,
        8: "Android OS 15 / API-35 (AP3A.240617.008/T.R4T2.24e2a71-650ec)",
        9: "Handheld", 10: "airtel now cirkle", 11: "WIFI",
        12: 1666, 13: 750, 14: "360", 15: "ARM64 FP ASIMD AES | 2000 | 8",
        16: 7723, 17: "Mali-G52 MC2",
        18: "OpenGL ES 3.2 v1.r49p1-03bet0.19498e0ae1d5dac223383c39a2e58f04",
        19: "Google|3744f365-78fe-424a-871e-f77a0a095356", 20: "103.109.214.50",
        21: lang, 22: open_id, 23: "8", 24: "Handheld", 25: "realme RMX3710",
        26: region, 29: access_token, 30: 1,
        41: "airtel now cirkle", 42: "WIFI",
        57: "7428b253defc164018c604a1ebbfebdf",
        60: 225554, 61: 155321, 62: 733, 64: 155845, 65: 225554, 66: 155845,
        67: 225554, 73: 2,
        74: "/data/app/~~ln8dFa29BUuPBtG4A-WwXQ==/com.dts.freefireth-tXx7bnxvKbykwJzwnEHs2Q==/lib/arm64",
        76: 1,
        77: "b8e0cd5e295eee42f5860d3c86e483dd|/data/app/~~ln8dFa29BUuPBtG4A-WwXQ==/com.dts.freefireth-tXx7bnxvKbykwJzwnEHs2Q==/base.apk",
        78: 3, 79: 2, 81: "64", 83: CLIENT_VERSION_CODE, 85: 3,
        86: "OpenGLES2", 87: 8191, 88: 8, 92: 9754, 93: "android",
        94: "KqsHT+PFj/2sTPjf+unI9C5rnnStUzOFVqOADw9TI8tgL2bTnmzrBM/dEzyqy4BtAVua+w9mgLRIMrjXa67/qXm0pz5uQWsxC6sd8Um7OmMNHRmy",
        95: 111207, 96: '{"cur_rate":[60,45,90],"support_etc2":false}', 97: 1,
        99: "4", 100: "4", 102: "4455414f055f5f0336", 104: 52972, 105: 1,
        106: "https://dl-bs.ggpolarbear.com/live/ABHotUpdates/|https://core-bs.ggpolarbear.com/live/ABHotUpdates/|6b2078db9d22dd98f8e9386a39af8462",
        107: "c8e41b7a93f02d56e1a94c7b8203f5d1",
    })


def build_login_request(open_id, access_token):
    """The reference login sends only these four fields, no device fingerprint."""
    request = MajorLoginReq_pb2.MajorLogin()
    request.open_id = open_id
    request.open_id_type = "4"
    request.access_token = access_token
    request.origin_platform_type = "4"
    return request


def major_login(session, open_id, access_token):
    """Try the supplied full OB56 body first, then compatible request variants."""
    attempts = [
        (MAJOR_LOGIN_URL, build_ob56_major_login_request(open_id, access_token), login_headers()),
        (MAJOR_LOGIN_URL, build_login_request(open_id, access_token), login_headers()),
    ]
    attempts += [(url, build_major_login_request(open_id, access_token), fingerprint_login_headers())
                 for url in MAJOR_LOGIN_FALLBACK_URLS]
    failures = []
    for url, request, headers in attempts:
        try:
            response = session.post(url, data=encrypt_login_request(request), headers=headers,
                                    timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            return parse_login_response(response.content)
        except (requests.RequestException, ValueError) as exc:
            failed_response = getattr(exc, "response", None)
            # Preserve upstream throttling so the refresh worker can honor
            # Retry-After instead of immediately probing another login host.
            if failed_response is not None and failed_response.status_code == 429:
                raise
            failures.append(f"{url}: {exc}")
    raise ValueError("MajorLogin did not return a JWT token (" + "; ".join(failures) + ")")


def _build_major_login_template():
    major_login = MajorLoginReq_pb2.MajorLogin()
    major_login.game_name = "free fire"
    major_login.platform_id = 1
    major_login.client_version = CLIENT_VERSION
    major_login.system_software = "Android OS 9 / API-28 (PQ3B.190801.10101846/G9650ZHU2ARC6)"
    major_login.system_hardware = "Handheld"
    major_login.telecom_operator = "Verizon"
    major_login.network_type = "WIFI"
    major_login.screen_width = 1920
    major_login.screen_height = 1080
    major_login.screen_dpi = "280"
    major_login.processor_details = "ARM64 FP ASIMD AES VMH | 2865 | 4"
    major_login.memory = 3003
    major_login.gpu_renderer = "Adreno (TM) 640"
    major_login.gpu_version = "OpenGL ES 3.1 v1.46"
    major_login.unique_device_id = "Google|34a7dcdf-a7d5-4cb6-8d7e-3b0e448a0c57"
    major_login.client_ip = "0.0.0.0"
    major_login.language = "en"
    major_login.open_id_type = "4"
    major_login.device_type = "Handheld"
    major_login.memory_available.version = 55
    major_login.memory_available.hidden_value = 81
    major_login.platform_sdk_id = 1
    major_login.network_operator_a = "Verizon"
    major_login.network_type_a = "WIFI"
    major_login.client_using_version = "7428b253defc164018c604a1ebbfebdf"
    major_login.external_storage_total = 36235
    major_login.external_storage_available = 31335
    major_login.internal_storage_total = 2519
    major_login.internal_storage_available = 703
    major_login.game_disk_storage_available = 25010
    major_login.game_disk_storage_total = 26628
    major_login.external_sdcard_avail_storage = 32992
    major_login.external_sdcard_total_storage = 36235
    major_login.login_by = 3
    major_login.library_path = "/data/app/com.dts.freefireth-YPKM8jHEwAJlhpmhDhv5MQ==/lib/arm64"
    major_login.reg_avatar = 1
    major_login.library_token = "5b892aaabd688e571f688053118a162b|/data/app/com.dts.freefireth-YPKM8jHEwAJlhpmhDhv5MQ==/base.apk"
    major_login.channel_type = 3
    major_login.cpu_type = 2
    major_login.cpu_architecture = "64"
    major_login.client_version_code = CLIENT_VERSION_CODE
    major_login.graphics_api = "OpenGLES2"
    major_login.supported_astc_bitset = 16383
    major_login.login_open_id_type = 4
    major_login.analytics_detail = b"FwQVTgUPX1UaUllDDwcWCRBpWA0FUgsvA1snWlBaO1kFYg=="
    major_login.loading_time = 13564
    major_login.release_channel = "android"
    major_login.extra_info = "KqsHTymw5/5GB23YGniUYN2/q47GATrq7eFeRatf0NkwLKEMQ0PK5BKEk72dPflAxUlEBir6Vtey83XqF593qsl8hwY="
    major_login.android_engine_init_flag = 110009
    major_login.if_push = 1
    major_login.is_vpn = 0
    major_login.origin_platform_type = "4"
    major_login.primary_platform_type = "4"
    return major_login


_MAJOR_LOGIN_TEMPLATE = _build_major_login_template()


def build_major_login_request(open_id, access_token):
    # Each login owns its message; credentials never enter the shared template.
    major_login = MajorLoginReq_pb2.MajorLogin()
    major_login.CopyFrom(_MAJOR_LOGIN_TEMPLATE)
    major_login.event_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    major_login.client_version = CLIENT_VERSION
    major_login.client_version_code = CLIENT_VERSION_CODE
    major_login.open_id = open_id
    major_login.access_token = access_token
    return major_login
