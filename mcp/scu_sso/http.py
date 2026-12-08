import re
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from scu_mcp_common import ServiceError

ID = "https://id.scu.edu.cn"
ID_HEADERS = {"Referer": f"{ID}/frontend/login", "Origin": ID}
REDIRECTS = {301, 302, 303, 307, 308}


def require_https(url, hosts):
    target = urlsplit(url)
    if (target.scheme != "https" or target.hostname not in hosts or target.port not in (None, 443)
            or target.username is not None or target.password is not None):
        raise ServiceError("统一认证返回了无法验证的跳转地址。")


def add_query(url, **params):
    parsed = urlsplit(url)
    query = parse_qsl(parsed.query, keep_blank_values=True) + list(params.items())
    return urlunsplit(parsed._replace(query=urlencode(query)))


def check_account_lock(response):
    content = f"{response.text} {unquote(response.headers.get('Location', ''))}".lower()
    if ("锁定" in content or r"\u9501\u5b9a" in content
            or re.search(r"\b(?:account_)?locked\b|login_failed_will_lock_", content)):
        raise ServiceError("统一认证报告账号锁定或即将锁定，已停止本次登录。")


def redirect_chain(session, url, hosts, *, headers=None):
    for _ in range(12):
        require_https(url, hosts)
        response = session.get(url, timeout=12, allow_redirects=False, headers=headers)
        if urlsplit(url).hostname == "id.scu.edu.cn":
            check_account_lock(response)
        if response.status_code not in REDIRECTS or not response.headers.get("Location"):
            return response
        url = urljoin(response.url, response.headers["Location"])
    raise ServiceError("统一认证跳转次数超限。")
