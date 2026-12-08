import re
from base64 import b64encode
from contextlib import contextmanager
from datetime import datetime, timedelta
from http.cookiejar import MozillaCookieJar
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from mcp.server.fastmcp import FastMCP

from scu_mcp_common import CONFIG, ServiceError, credentials, guarded, private_write

server = FastMCP("chaoxing")
BASE = "https://i.chaoxing.com/base"
LOGIN = "https://passport2.chaoxing.com/fanyalogin"
COURSES = "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata"
SESSION_CHECK = "https://mooc1-api.chaoxing.com/mycourse/backclazzdata"
TODOS = "https://mooc1-api.chaoxing.com/mooc-ans/mooc2/work/all-task"
EXAMS = "https://mooc1-api.chaoxing.com/exam-ans/exam/test/examcode/examlist"
NOTICES = "https://notice.chaoxing.com/pc/notice/getNoticeList"
COOKIES = CONFIG / "chaoxing-cookies.txt"
TZ = ZoneInfo("Asia/Shanghai")


def encrypted(value):
    # 超星登录页面使用固定的 AES 参数编码表单字段。
    key = b"u2oh6Vu^HWe4_AES"
    padder = padding.PKCS7(128).padder()
    cipher = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    return b64encode(cipher.update(padder.update(value.encode()) + padder.finalize())
                     + cipher.finalize()).decode()


def allowed(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    return (parsed.scheme == "https" and not parsed.username and not parsed.password
            and parsed.port in (None, 443)
            and (host == "chaoxing.com" or host.endswith(".chaoxing.com")))


def get(session, url, **kwargs):
    for _ in range(8):
        if not allowed(url):
            raise ServiceError("只支持超星 HTTPS 页面。")
        response = session.get(url, timeout=15, allow_redirects=False, **kwargs)
        if not response.is_redirect:
            response.raise_for_status()
            if "antispider" in urlsplit(response.url).path.lower():
                raise ServiceError("超星页面要求人工验证。")
            return response
        url = urljoin(response.url, response.headers["Location"])
        kwargs = {}
    raise ServiceError("超星页面重定向次数过多。")


def logged_in(session):
    if not any(cookie.name == "_uid" and not cookie.is_expired() for cookie in session.cookies):
        return False
    response = get(session, SESSION_CHECK, params={"view": "json", "rss": 1})
    try:
        return response.json().get("result") == 1
    except ValueError:
        if urlsplit(response.url).hostname == "passport2.chaoxing.com":
            return False
        raise ServiceError("无法识别超星登录状态。") from None


@contextmanager
def authenticated():
    with requests.Session() as session:
        session.headers["User-Agent"] = "Mozilla/5.0 Chrome/130.0.0.0 Safari/537.36"
        session.headers["Referer"] = BASE
        jar = MozillaCookieJar(str(COOKIES))
        if COOKIES.is_file() and not COOKIES.stat().st_mode & 0o077:
            jar.load(ignore_discard=True)
        session.cookies = jar
        if not logged_in(session):
            session.cookies.clear()
            username, password = credentials("chaoxing", "CHAOXING")
            response = session.post(LOGIN, timeout=15, allow_redirects=False, data={
                "fid": "-1", "uname": encrypted(username), "password": encrypted(password),
                "refer": "https%3A%2F%2Fi.chaoxing.com", "t": "true", "forbidotherlogin": "0",
                "validate": "", "doubleFactorLogin": "0", "independentId": "0",
            })
            response.raise_for_status()
            result = response.json()
            if result.get("status") is not True:
                message = str(result.get("msg2") or result.get("msg") or "")
                if any(word in message for word in ("验证码", "验证", "风控", "短信")):
                    raise ServiceError("超星登录要求人工验证。")
                raise ServiceError("超星账号登录未获授权，请检查凭据或网页登录。")
            if not logged_in(session):
                raise ServiceError("超星登录后未建立有效会话。")
            private_write(COOKIES, lambda path: jar.save(path, ignore_discard=True))
        yield session


def soup(response):
    return BeautifulSoup(response.content, "html.parser")


def label(node):
    return (node.get("title") or node.get_text(" ", strip=True)) if node else None


def courses(session):
    page = soup(get(session, COURSES, params={
        "courseType": 1, "courseFid": 0,
        "courseTeacherid": 0, "courseOrderBy": 0,
    }))
    records = {}
    for link in page.select('a[href*="stucoursemiddle"]'):
        params = parse_qs(urlsplit(link["href"]).query)
        keys = ("courseid", "clazzid", "cpi")
        if not all(params.get(key) for key in keys):
            continue
        course_id, class_id, cpi = (params[key][0] for key in keys)
        card = next((parent for parent in link.parents if parent.select_one(".course-name")), link)
        records[course_id, class_id, cpi] = {
            "name": label(card.select_one(".course-name")),
            "teacher": label(card.select_one(".line2.color3, .overHidden2")),
            "course_id": course_id, "class_id": class_id, "cpi": cpi,
        }
    return list(records.values())


def timestamps(value):
    matches = re.finditer(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?\s+(\d{1,2}):(\d{2})(?::(\d{2}))?", value)
    return [datetime(*(int(part or 0) for part in match.groups()), tzinfo=TZ).isoformat()
            for match in matches]


@server.tool()
@guarded
def chaoxing_list_courses() -> dict[str, object]:
    """查询本人学习通课程、教师、课程和班级标识。"""
    with authenticated() as session:
        return {"items": courses(session)}


@server.tool()
@guarded
def chaoxing_list_todos() -> dict[str, object]:
    """查询未提交作业及截止时间。"""
    with authenticated() as session:
        items = []
        seen = set()
        page_number = 1
        while True:
            response = get(session, TODOS, params={"pageNum": page_number})
            observed_at = datetime.now(TZ)
            page = soup(response)
            if not page.select_one(".task-list"):
                raise ServiceError("未识别学习通作业列表。")
            rows = page.select(".task-list li[data]")
            for row in rows:
                state = label(row.select_one(".stuStatus"))
                if row["data"] in seen or state not in {"未提交", "待提交", "未完成"}:
                    continue
                seen.add(row["data"])
                remaining = label(row.select_one(".time"))
                deadline = estimated_deadline(remaining, observed_at)
                items.append({"title": label(row.select_one(".overHidden2")),
                              "course": label(row.select_one(".courseName")),
                              "deadline": deadline, "deadline_estimated": deadline is not None,
                              "status": state})
            total = re.search(r"\bpageNum\s*:\s*(\d+)", response.text)
            if not rows or not total or page_number >= int(total[1]):
                return {"items": items}
            page_number += 1


def estimated_deadline(remaining, observed_at):
    if not remaining or "剩余" not in remaining:
        return None
    units = dict((unit, int(value)) for value, unit in
                 re.findall(r"(\d+)\s*(天|小时|分钟|秒)", remaining))
    if not units:
        return None
    delay = timedelta(days=units.get("天", 0), hours=units.get("小时", 0),
                      minutes=units.get("分钟", 0), seconds=units.get("秒", 0))
    return (observed_at + delay).replace(second=0, microsecond=0).isoformat()


@server.tool()
@guarded
def chaoxing_list_exams() -> dict[str, object]:
    """查询学习通考试安排、起止时间和状态。"""
    with authenticated() as session:
        page = soup(get(session, EXAMS))
        if not page.select_one("table"):
            raise ServiceError("未识别学习通考试列表。")
        items = []
        for row in page.select("tr.dataTr"):
            cells = [cell.get_text(" ", strip=True) for cell in row.select("td")]
            if len(cells) < 6:
                continue
            dates = timestamps(cells[2])
            items.append({"title": cells[1], "course": None,
                          "starts_at": next(iter(dates), None),
                          "deadline": dates[1] if len(dates) > 1 else None,
                          "status": cells[4] or cells[5], "answer_status": cells[5]})
        return {"items": items}


@server.tool()
@guarded
def chaoxing_list_notifications(limit: int = 20) -> dict[str, object]:
    """查询学习通通知中心最近的通知。"""
    if not 1 <= limit <= 100:
        raise ServiceError("limit 必须介于 1 和 100 之间。")
    with authenticated() as session:
        items = []
        cursor = ""
        while len(items) < limit:
            response = session.post(NOTICES, timeout=15, allow_redirects=False, data={
                "type": 0, "notice_type": 0, "lastValue": cursor, "sort": 0,
                "folderUUID": "", "kw": "", "startTime": "", "endTime": "",
            })
            response.raise_for_status()
            result = response.json()
            if not result.get("status"):
                raise ServiceError("学习通通知查询失败。")
            page = result["notices"]
            batch = page.get("list") or []
            for item in batch:
                items.append({"title": label(BeautifulSoup(item.get("title") or "", "html.parser")),
                              "course": item.get("gName"), "deadline": None,
                              "status": "未读" if str(item.get("isread")) == "0" else "已读"})
            next_cursor = page.get("lastGetId")
            if not batch or page.get("lastPage") or not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return {"items": items[:limit]}


@server.tool()
@guarded
def chaoxing_get(url: str) -> dict[str, object]:
    """用已有登录会话读取超星 HTTPS 页面上的可见文本，最多 8,000 字。"""
    if not allowed(url) or urlsplit(url).hostname == "passport2.chaoxing.com":
        raise ServiceError("请输入超星业务页面的 HTTPS URL。")
    with authenticated() as session:
        page = soup(get(session, url))
        for node in page.select("script, style, template, [hidden]"):
            node.decompose()
        content = page.get_text("\n", strip=True)
        return {"text": content[:8000], "truncated": len(content) > 8000}


if __name__ == "__main__":
    server.run(transport="stdio")
