import fcntl
import json
import os
import stat
from contextlib import contextmanager

import requests

from scu_mcp_common import CONFIG, ServiceError, credentials_setup, private_write

SESSION_FILE = CONFIG / "sso-session.json"
REAUTH = "请先用 sso_qrcode_new 扫码授权或调用 sso_login 登录统一认证。"
MISSING_TOKEN = "统一认证会话缺少 access_token，请重新执行 sso_login。"


@contextmanager
def config_lock(name):
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(CONFIG / f".{name}.lock", os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def read_private(path):
    with path.open() as source:
        if stat.S_IMODE(os.fstat(source.fileno()).st_mode) != 0o600:
            raise ServiceError(f"{path.name} 的文件权限须为 600。")
        return json.load(source)


def write_private(path, data):
    def write(temporary):
        with open(temporary, "w", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False)

    private_write(path, write)


def load_state():
    try:
        return read_private(SESSION_FILE)
    except FileNotFoundError:
        return {}


def save_state(state):
    write_private(SESSION_FILE, state)


def read_credentials():
    setup = credentials_setup("scu_sso") + "也可用微信扫码登录。"
    try:
        record = read_private(CONFIG / "credentials.json")["scu_sso"]
        username, password = record["username"], record["password"]
    except (OSError, KeyError, TypeError, ValueError, ServiceError):
        raise ServiceError(setup) from None
    if not (isinstance(username, str) and username.strip() and isinstance(password, str) and password):
        raise ServiceError(setup)
    return username.strip(), password


def save_cookies(session):
    return [
        {"name": cookie.name, "value": cookie.value, "domain": cookie.domain,
         "path": cookie.path, "secure": cookie.secure, "expires": cookie.expires}
        for cookie in session.cookies
        if not cookie.is_expired()
    ]


def new_session(cookies=()):
    session = requests.Session()
    session.trust_env = False
    session.headers["User-Agent"] = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
    for cookie in cookies:
        session.cookies.set(**cookie)
    return session
