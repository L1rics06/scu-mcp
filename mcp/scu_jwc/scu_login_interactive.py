import argparse
import fcntl
import hashlib
import json
import os
import re
from base64 import b64encode
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import Error, sync_playwright

from scu_mcp_common import CONFIG, ServiceError, credentials, private_write

ENTRY = "http://zhjw.scu.edu.cn/login"
HOST = "zhjw.scu.edu.cn"
COOKIES = CONFIG / "scu-cookies.json"
LOCKED = "教务账号已被锁定。请等待解锁后再登录。"
CAPTCHA = urljoin(ENTRY, "/img/captcha.jpg")
SUBMIT = urljoin(ENTRY, "/j_spring_security_check")


def encode_password(password: str, token: str) -> str:
    def md5(text):
        return hashlib.md5(text.encode("utf-8"), usedforsecurity=False).hexdigest()

    salt = "{" + token + "}"
    return "*".join(md5(md5(password + suffix) + salt) for suffix in ("{Urp602019}", ""))


def check_lock(content: bytes) -> None:
    if not content:
        return
    message = "账号已被锁定"
    if any(message.encode(encoding) in content for encoding in ("utf-8", "gb18030")):
        raise ServiceError(LOCKED)
    if message in BeautifulSoup(content, "html.parser").get_text(strip=True):
        raise ServiceError(LOCKED)


def read_login_form(session):
    response = session.get(ENTRY, timeout=15, allow_redirects=False)
    check_lock(response.content)
    response.raise_for_status()
    page = BeautifulSoup(response.content, "html.parser")
    form = page.select_one('form[action="/j_spring_security_check"]')
    token = page.select_one('#tokenValue, [name="tokenValue"]')
    encoding = page.select_one('#loginEncodeType, [name="loginEncodeType"]')
    if response.is_redirect or not form or not token or not token.get("value"):
        raise ServiceError("未识别教务登录表单或缺少登录令牌。")
    if not encoding or encoding.get("value", "").lower() != "md5":
        raise ServiceError("教务系统返回了不支持的登录编码，请使用官方登录页。")
    fields = {field["name"]: field.get("value", "")
              for field in form.select('input[type="hidden"][name]')}
    fields["tokenValue"] = token["value"]
    return fields


def read_captcha(session) -> bytes:
    response = session.get(CAPTCHA, timeout=15, allow_redirects=False, headers={"Referer": ENTRY})
    response.raise_for_status()
    if not response.content.startswith(b"\xff\xd8\xff"):
        check_lock(response.content)
        raise ServiceError("教务系统未返回 JPEG 验证码。")
    return response.content


def captcha_page(captcha: bytes) -> str:
    image = b64encode(captcha).decode("ascii")
    return f"""<!doctype html>
    <html lang="zh-CN">
    <meta charset="utf-8">
    <title>四川大学教务登录</title>
    <style>
      body {{ font: 16px system-ui, sans-serif; padding: 2rem; max-width: 32rem; margin: auto; }}
      form {{ display: grid; gap: .8rem; justify-items: start; }}
      input, button {{ font: inherit; padding: .4rem .6rem; }}
    </style>
    <h1>四川大学教务登录</h1>
    <p>仅在账号已解锁时提交。每次运行只尝试一次。</p>
    <form id="challenge">
      <img alt="教务图形验证码" src="data:image/jpeg;base64,{image}">
      <label for="answer">验证码</label>
      <input id="answer" required pattern="[A-Za-z0-9]{{4}}" maxlength="4"
             autocomplete="off" spellcheck="false" autofocus>
      <button id="submit" type="submit">提交一次登录</button>
    </form>
    <script>
      document.getElementById("challenge").addEventListener("submit", event => {{
        event.preventDefault();
        if (window.captchaAnswer === undefined) {{
          window.captchaAnswer = document.getElementById("answer").value;
          document.getElementById("submit").disabled = true;
        }}
      }});
    </script>
    </html>"""


def ask_for_captcha(captcha: bytes) -> str:
    os.environ["TMPDIR"] = str(CONFIG)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=False)
        try:
            page = browser.new_page()
            page.set_content(captcha_page(captcha))
            handle = page.wait_for_function("window.captchaAnswer", timeout=180_000)
            answer = handle.json_value()
        finally:
            browser.close()
    if not isinstance(answer, str) or not re.fullmatch(r"[A-Za-z0-9]{4}", answer):
        raise ServiceError("验证码必须是四位字母或数字。")
    return answer


def submit_login(session, fields, username, password, captcha) -> None:
    response = session.post(SUBMIT, timeout=15, allow_redirects=False, headers={"Referer": ENTRY},
                            data={**fields, "j_username": username,
                                  "j_password": encode_password(password, fields["tokenValue"]),
                                  "j_captcha": captcha, "lang": "zh"})
    check_lock(response.content)
    response.raise_for_status()
    failure = "教务系统未确认登录成功，本次登录已结束。"
    try:
        redirect = urlsplit(urljoin(ENTRY, response.headers.get("Location", "")))
    except ValueError:
        raise ServiceError(failure) from None
    errors = parse_qs(redirect.query, keep_blank_values=True).get("errorCode")
    if (response.status_code == 302 and redirect.hostname == HOST
            and redirect.scheme in ("http", "https") and errors is None
            and (redirect.path in ("/index", "/student") or redirect.path.startswith("/student/"))):
        return
    messages = {"badCaptcha": "验证码未通过，本次登录已结束。",
                "badCredentials": "教务系统拒绝了账号或口令，本次登录已结束。"}
    raise ServiceError(messages.get(errors[0], failure) if errors else failure)


@contextmanager
def login_lock():
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(CONFIG / "scu-login.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ServiceError("已有教务登录或保活操作正在运行。") from None
        yield


def session_cookies(session):
    return [{"name": cookie.name, "value": cookie.value, "domain": cookie.domain,
             "path": cookie.path, "expires": cookie.expires, "secure": cookie.secure}
            for cookie in session.cookies if cookie.domain.lstrip(".") == HOST and not cookie.is_expired()]


def save_cookies(cookies):
    private_write(COOKIES, lambda path: Path(path).write_text(json.dumps(cookies)))


def import_cookies(cookies):
    from scu_jwc.server import authenticated, semesters

    selected = [cookie for cookie in cookies if cookie["domain"].lstrip(".") == HOST]
    if not selected:
        raise ServiceError("未找到本科教务系统 Cookie。")
    with login_lock(), authenticated(selected) as session:
        semesters(session)
        save_cookies(session_cookies(session))


def browser_login():
    from scu_jwc.server import semesters

    with login_lock(), requests.Session() as session:
        session.trust_env = False
        username, password = credentials("scu_jwc", "SCU_JWC")
        fields = read_login_form(session)
        captcha = ask_for_captcha(read_captcha(session))
        submit_login(session, fields, username, password, captcha)
        semesters(session)
        save_cookies(session_cookies(session))


def main():
    parser = argparse.ArgumentParser(description="人工登录本科教务系统并保存会话")
    parser.add_argument("--import-cookies", type=Path, help="导入保存在配置目录的浏览器 JSON Cookie")
    args = parser.parse_args()
    try:
        if args.import_cookies:
            source = args.import_cookies.resolve()
            if source.parent != CONFIG.resolve() or source.stat().st_mode & 0o077:
                raise ServiceError("Cookie 导出文件必须位于 ~/.config/scu-mcp/，权限为 600。")
            payload = json.loads(source.read_text())
            import_cookies(payload["cookies"] if isinstance(payload, dict) else payload)
        else:
            browser_login()
    except ServiceError as exc:
        parser.exit(1, f"{exc}\n")
    except requests.RequestException:
        parser.exit(1, "无法验证教务会话，请确认教务系统可访问。\n")
    except Error:
        parser.exit(1, "交互窗口无法完成验证码输入，未提交登录。\n")
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(1, "无法读取或保存教务登录所需的本地数据。\n")
    print("教务会话已验证。")


if __name__ == "__main__":
    main()
