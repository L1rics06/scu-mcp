import base64
import html
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit
from uuid import uuid4

import requests
from pyasn1.codec.der.decoder import decode

from scu_mcp_common import ServiceError
from scu_sso.cas import cache_service
from scu_sso.http import ID, ID_HEADERS, REDIRECTS, add_query, check_account_lock, require_https
from scu_sso.state import MISSING_TOKEN, REAUTH, config_lock, load_state, new_session, read_credentials, save_cookies, save_state

PUBLIC_API = f"{ID}/api/public/bff/v1.2"
WECHAT = "https://open.weixin.qq.com"
WECHAT_HEADERS = {"Referer": f"{WECHAT}/"}
CLIENT_ID = "1371cbeda563697537f28d99b4744a973uDKtgYqL5B"
CAPTCHA_PATTERN = r"[A-Za-z0-9]{4}"
CAPTCHA_TTL = 120
QR_TTL = 240
TOKEN_TTL = 7200


def response_json(response, *, accept_error=False):
    check_account_lock(response)
    if not accept_error or response.status_code >= 500:
        response.raise_for_status()
    try:
        return response.json()
    except requests.JSONDecodeError:
        response.raise_for_status()
        raise ServiceError("统一认证返回了无法解析的响应。") from None


def sm2_encrypt(public_key, password):
    point = base64.b64decode(public_key, validate=True)
    if len(point) != 65 or point[0] != 4:
        raise ServiceError("统一认证返回的 SM2 公钥格式无效。")
    # SubjectPublicKeyInfo for id-ecPublicKey with the SM2 named curve, followed by the point.
    spki_prefix = bytes.fromhex("3059301306072a8648ce3d020106082a811ccf5501822d034200")
    with tempfile.NamedTemporaryFile() as key_file:
        key_file.write(spki_prefix + point)
        key_file.flush()
        try:
            result = subprocess.run(
                ["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", key_file.name, "-keyform", "DER"],
                input=password.encode("utf-8"), capture_output=True, timeout=10, check=True,
            )
        except (OSError, subprocess.SubprocessError):
            raise ServiceError("SM2 加密失败，请确认已安装支持 SM2 的 OpenSSL 3。") from None
    # OpenSSL emits DER (X, Y, C3, C2). IDaaS takes uncompressed C1 followed by C2 and C3.
    sequence, remainder = decode(result.stdout)
    if remainder or len(sequence) != 4:
        raise ServiceError("SM2 密文格式无效。")
    x, y, c3, c2 = (sequence.getComponentByPosition(index) for index in range(4))
    c1 = b"\x04" + int(x).to_bytes(32, "big") + int(y).to_bytes(32, "big")
    return base64.b64encode(c1 + bytes(c2) + bytes(c3)).decode("ascii")


def captcha_ocr(image):
    # OCR runs separately so library banners cannot write into the MCP stdio protocol.
    try:
        result = subprocess.run(
            [sys.executable, "-c", "import sys, ddddocr; "
             "print(ddddocr.DdddOcr(show_ad=False).classification(sys.stdin.buffer.read()))"],
            input=base64.b64decode(image), capture_output=True, timeout=12, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    text = result.stdout.decode("utf-8", errors="replace").rstrip("\r\n")
    return text if re.fullmatch(CAPTCHA_PATTERN, text) else None


def identity_result(state):
    identity = state.get("identity", {})
    if not identity:
        return {"authenticated": False, "message": REAUTH}
    if not identity.get("token"):
        return {"authenticated": False, "status": "AUTH_PARTIAL", "stage": "access_token", "message": MISSING_TOKEN}
    if identity.get("expires_at", 0) <= time.time():
        return {"authenticated": False, "message": REAUTH}
    if not identity.get("cas_verified_at"):
        try:
            with new_session() as session:
                cache_service(state, session, "wfw")
        except ServiceError as exc:
            return {"authenticated": False, "status": "AUTH_PARTIAL", "stage": "cas_ticket", "message": str(exc)}
        except requests.RequestException:
            return {"authenticated": False, "status": "AUTH_PARTIAL", "stage": "cas_ticket",
                    "message": "已取得 access_token，但 CAS 或 WFW 请求失败。可通过 sso_status 复查票据。"}
    return {"authenticated": True, "method": identity["method"],
            "expires_at": identity["expires_at"], "verification": "cas", "verified_at": identity["cas_verified_at"]}


def record_identity(state, token, method, expires_in=TOKEN_TTL):
    state["identity"] = {"method": method, "expires_at": int(time.time()) + expires_in}
    if isinstance(token, str) and token.strip():
        state["identity"]["token"] = token
    state.pop("services", None)
    state.pop("captcha", None)
    if method != "wechat":
        state.pop("qr", None)


def submit_password(state, session, challenge, text, credentials):
    state.pop("captcha", None)
    save_state(state)
    key_response = response_json(session.post(
        f"{PUBLIC_API}/sm2_key", json={}, headers=ID_HEADERS, timeout=10, allow_redirects=False,
    ))
    if not key_response.get("success"):
        raise ServiceError("无法获取统一认证 SM2 公钥。")
    key = key_response["data"]
    username, password = credentials
    answer = response_json(session.post(
        f"{PUBLIC_API}/rest_token", headers=ID_HEADERS, timeout=12, allow_redirects=False,
        json={"client_id": CLIENT_ID, "grant_type": "password", "scope": "read", "username": username,
              "password": sm2_encrypt(key["publicKey"], password), "_enterprise_id": "scdx",
              "sm2_code": key["code"], "cap_code": challenge["code"], "cap_text": text, "deviceId": ""},
    ), accept_error=True)
    data = answer.get("data")
    if str(answer.get("code")) != "200":
        details = f"{answer.get('message', '')} {data}".lower()
        if "invalid_captcha" in details or "验证码" in details:
            raise ServiceError("统一认证拒绝了本次验证码。可开启新的人工验证码挑战或微信扫码。")
        if any(marker in details for marker in ("invalid_password", "bad credentials", "密码")):
            raise ServiceError("统一认证拒绝了本次账号或密码。可核对本地配置或使用微信扫码。")
        raise ServiceError("统一认证拒绝了本次密码登录。")
    if not isinstance(data, dict):
        data = {}
    record_identity(state, data.get("access_token"), "password", int(data.get("expires_in") or TOKEN_TTL))
    save_state(state)
    return identity_result(state)


def password_login(challenge_id=None, captcha=None, auto_ocr=True):
    with config_lock("sso"):
        state = load_state()
        if challenge_id is not None or captcha is not None:
            pending = state.get("captcha") or {}
            if not challenge_id or pending.get("id") != challenge_id or pending["expires_at"] <= time.time():
                raise ServiceError("验证码挑战已失效，请调用 sso_login(auto_ocr=false) 获取新图。")
            if not captcha or not re.fullmatch(CAPTCHA_PATTERN, captcha):
                raise ServiceError("验证码须为 4 位 ASCII 字母或数字。")
            credentials = read_credentials()
            with new_session(pending["cookies"]) as session:
                return submit_password(state, session, pending, captcha, credentials)

        credentials = read_credentials() if auto_ocr else None
        with new_session() as session:
            for _ in range(2 if auto_ocr else 1):
                answer = response_json(session.get(
                    f"{PUBLIC_API}/one_time_login/captcha", params={"enterpriseId": "scdx"},
                    headers=ID_HEADERS, timeout=10, allow_redirects=False,
                ))
                if not answer.get("success"):
                    raise ServiceError("无法获取统一认证验证码。")
                data = answer["data"]
                image = data["captcha"]
                base64.b64decode(image, validate=True)
                pending = {"id": uuid4().hex, "code": data["code"],
                           "expires_at": int(time.time()) + CAPTCHA_TTL, "cookies": save_cookies(session)}
                text = captcha_ocr(image) if auto_ocr else None
                if text:
                    return submit_password(state, session, pending, text, credentials)
        state["captcha"] = pending
        save_state(state)
        return {"authenticated": False, "status": "CAPTCHA_REQUIRED", "challenge_id": pending["id"],
                "image_base64": image, "image_mime_type": "image/png", "expires_at": pending["expires_at"]}


def qrcode_new():
    with config_lock("sso"), new_session() as identity, new_session() as wechat:
        state = load_state()
        config = response_json(identity.get(
            f"{PUBLIC_API}/authenticate/wechat/login_scdxwechat", headers=ID_HEADERS,
            timeout=10, allow_redirects=False,
        ))["data"]
        callback = config["redirectUrl"]
        require_https(callback, {"id.scu.edu.cn"})
        frontend = identity.get(f"{ID}/frontend/login", timeout=8, allow_redirects=False)
        frontend.raise_for_status()
        client = re.search(r"\bclient_id\s*:\s*['\"]([\w-]+)['\"]", frontend.text)
        enterprise = config.get("enterpriseAuthId") or "scdxwechat"
        enterprise_auth = f"{enterprise}__{client[1] if client else CLIENT_ID}"
        qr_page = wechat.get(
            f"{WECHAT}/connect/qrconnect", params={"appid": config["appId"], "scope": "snsapi_login",
                "redirect_uri": add_query(callback, enterpriseAuthId=enterprise_auth),
                "state": config["state"], "login_type": "jssdk", "self_redirect": "default"},
            headers={"Referer": f"{ID}/"}, timeout=12, allow_redirects=False,
        )
        qr_page.raise_for_status()
        qr = re.search(r"/connect/qrcode/([\w-]+)", qr_page.text)
        if not qr:
            raise ServiceError("微信开放平台未返回登录二维码。")
        image_url = f"{WECHAT}/connect/qrcode/{qr[1]}"
        image = wechat.get(image_url, headers=WECHAT_HEADERS, timeout=10, allow_redirects=False)
        image.raise_for_status()
        image_type = image.headers.get("Content-Type", "").split(";", 1)[0]
        if not image_type.startswith("image/") or not image.content:
            raise ServiceError("微信开放平台未返回可显示的二维码图片。")
        old_domain = re.search(r"usenewdomain\s*=\s*(?:false|0)\b", qr_page.text, re.I)
        expires_at = int(time.time()) + QR_TTL
        state["qr"] = {
            "id": uuid4().hex, "uuid": qr[1], "expires_at": expires_at, "status": "WAITING",
            "poll_domain": "long.open.weixin.qq.com" if old_domain else "lp.open.weixin.qq.com",
            "callback": callback, "enterprise_auth": enterprise_auth, "state": config["state"],
            "id_cookies": save_cookies(identity), "wx_cookies": save_cookies(wechat),
        }
        save_state(state)
        return {"code": state["qr"]["id"], "status": "WAITING", "image_url": image_url,
                "image_base64": base64.b64encode(image.content).decode("ascii"),
                "image_mime_type": image_type, "expires_at": expires_at}


def callback_params(url):
    parts = urlsplit(html.unescape(url))
    return dict(parse_qsl(parts.query) + parse_qsl(parts.fragment.partition("?")[2]))


def exchange_wechat(pending, wx_code):
    url = add_query(pending["callback"], enterpriseAuthId=pending["enterprise_auth"],
                    code=wx_code, state=pending["state"])
    with new_session(pending["id_cookies"]) as session:
        for _ in range(6):
            require_https(url, {"id.scu.edu.cn"})
            response = session.get(url, headers=WECHAT_HEADERS, timeout=12, allow_redirects=False)
            check_account_lock(response)
            response.raise_for_status()
            location = response.headers.get("Location")
            if location and response.status_code in REDIRECTS:
                url = urljoin(url, location)
                require_https(url, {"id.scu.edu.cn"})
                values = callback_params(url)
                if values.get("needBind") == "true" or re.search(r"(?:adapter|wechat)Bind", url):
                    raise ServiceError("微信账号需要先在川大统一认证官网绑定。")
                if values.get("authSuccess") == "false":
                    raise ServiceError("统一认证拒绝了微信扫码授权。")
                token = values.get("access_token") or values.get("accessToken")
                if token:
                    return token
                continue
            if "needBind=true" in response.text or "adapterBind" in response.text:
                raise ServiceError("微信账号需要先在川大统一认证官网绑定。")
            token = re.search(r"(?:access_token|accessToken)=([\w.%~+/=-]+)", response.text)
            if token:
                return unquote(token[1])
            break
    raise ServiceError("微信已确认，但统一认证未返回登录令牌。")


def qrcode_status(code):
    with config_lock("sso"):
        state = load_state()
        pending = state.get("qr") or {}
        if pending.get("id") != code:
            return {"status": "EXPIRED"}
        status = pending["status"]
        if status in {"SUCCESS", "EXPIRED", "CANCELLED", "ERROR"}:
            return {"status": status}
        if pending["expires_at"] <= time.time():
            state.pop("qr")
            save_state(state)
            return {"status": "EXPIRED"}
        params = {"uuid": pending["uuid"], "_": int(time.time() * 1000)}
        if status == "SCANNED":
            params["last"] = "404"
        with new_session(pending["wx_cookies"]) as session:
            try:
                response = session.get(
                    f"https://{pending['poll_domain']}/connect/l/qrconnect", params=params,
                    headers=WECHAT_HEADERS, timeout=(5, 5), allow_redirects=False,
                )
            except requests.ReadTimeout:
                return {"status": status}
            response.raise_for_status()
        result = re.search(r"\bwx_errcode\s*=\s*(\d+)", response.text)
        if not result:
            raise ServiceError("微信开放平台未返回扫码状态。")
        if result[1] == "405":
            auth_code = re.search(r"\bwx_code\s*=\s*['\"]([^'\"]+)['\"]", response.text)
            state["qr"] = {"id": code, "status": "ERROR"}
            save_state(state)
            if not auth_code:
                raise ServiceError("微信已确认，但未返回授权码。")
            record_identity(state, exchange_wechat(pending, auth_code[1]), "wechat")
            state["qr"]["status"] = "SUCCESS"
            save_state(state)
            return {"status": "SUCCESS"}
        updated = {"408": status, "404": "SCANNED", "403": "CANCELLED",
                   "402": "EXPIRED", "500": "EXPIRED"}.get(result[1], "ERROR")
        state["qr"] = (pending | {"status": updated} if updated in {"WAITING", "SCANNED"}
                       else {"id": code, "status": updated})
        save_state(state)
        return {"status": updated}
