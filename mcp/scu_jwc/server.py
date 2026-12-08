import json
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import requests
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP
from pydantic import AwareDatetime, BaseModel, Field

from scu_jwc.academic import (
    CAMPUSES, TZ, compare_grades, export_csv, export_ics, number, periods, points,
    resolve_day, summarize, teaching_weeks, LEVELS,
)
from scu_jwc.scu_login_interactive import COOKIES, ENTRY, HOST, login_lock, save_cookies, session_cookies
from scu_jwc.todos import list_todos, update_todos
from scu_mcp_common import ServiceError, guarded

server = FastMCP("scu_jwc")
BASE = ENTRY.removesuffix("/login")
CALENDAR = "/student/courseSelect/calendarSemesterCurriculum/index"
SCHEDULE = "/student/courseSelect/thisSemesterCurriculum/ajaxStudentSchedule/callback"
EXAMS = "/student/examinationManagement/examPlan/index"
GRADES = "/student/integratedQuery/scoreQuery/allTermScores/index"
WEEKLY = "/student/personalSenate/giveLessonInfo/thisSemesterSchedule/weekLySchedule"
ROOMS = "/student/teachingResources/classroomUseStatus"
PROGRAM = "/student/comprehensiveQuery/search/trainProgram"
PLAN = "/student/integratedQuery/planCompletion"
RELOGIN = "会话已过期，请运行交互式登录（scu_login_interactive）。"
NO_SESSION = "未找到可用会话，请运行交互式登录（scu_login_interactive）。"
NO_EXAMS = "还没有和你相关的考试信息"


class LoginRequired(ServiceError):
    pass


@contextmanager
def authenticated(cookies=None):
    if cookies is None:
        if not COOKIES.is_file() or COOKIES.stat().st_mode & 0o077:
            raise LoginRequired(NO_SESSION)
        try:
            cookies = json.loads(COOKIES.read_text())
        except ValueError:
            raise LoginRequired(NO_SESSION) from None
    with requests.Session() as session:
        session.trust_env = False
        for item in cookies:
            domain = item["domain"].lower()
            expires = int(item.get("expires", item.get("expirationDate", -1)) or -1)
            if domain.lstrip(".") != HOST or (expires > 0 and expires <= time.time()):
                continue
            session.cookies.set(item["name"], item["value"], domain=domain,
                                path=item.get("path", "/"), secure=item.get("secure", False),
                                expires=expires if expires > 0 else None)
        if not len(session.cookies):
            raise LoginRequired(RELOGIN)
        yield session


def request(session, path, *, data=None, params=None, referer="/", timeout=15):
    response = session.request("GET" if data is None else "POST", BASE + path,
                               timeout=timeout, allow_redirects=False, data=data, params=params, headers={
                                   "Referer": BASE + referer,
                                   "X-Requested-With": "XMLHttpRequest",
                               })
    redirect = urlsplit(response.headers.get("Location", ""))
    if (response.status_code == 401 or
            (response.is_redirect and ("login" in redirect.path.lower() or redirect.hostname == "id.scu.edu.cn")) or
            "j_spring_security_check" in response.text):
        raise LoginRequired(RELOGIN)
    response.raise_for_status()
    if response.is_redirect or not response.text.strip():
        raise ServiceError("教务系统返回了意外跳转或空响应。")
    if "请勿频繁刷新" in response.text:
        raise ServiceError("教务系统请求过于频繁，请稍后重试。")
    return response


def semesters(session):
    page = BeautifulSoup(request(session, CALENDAR).content, "html.parser")
    options = [option for option in page.select("option[value]")
               if re.fullmatch(r"\d{4}-\d{4}-\d+-\d+", option["value"])]
    if not options:
        raise ServiceError("教务学期列表格式异常。")
    current = (next((row for row in options if "当前" in row.get_text()), None)
               or next((row for row in options if row.has_attr("selected")), options[0]))
    return {row["value"]: row.get_text(" ", strip=True) for row in options}, current["value"]


@server.tool()
@guarded
def scu_login_status() -> dict[str, object]:
    """检查保存的本科教务会话是否有效。"""
    try:
        with authenticated() as session:
            _, current = semesters(session)
        return {"authenticated": True, "current_term": current}
    except LoginRequired as exc:
        return {"authenticated": False, "message": str(exc)}


@server.tool()
@guarded
def scu_keep_alive() -> dict[str, object]:
    """通过教务首页检查并保持已有会话，过期时提示交互式登录。"""
    try:
        with login_lock(), authenticated() as session:
            before = session_cookies(session)
            response = request(session, "/index", timeout=8)
            page = BeautifulSoup(response.content, "html.parser")
            title = page.title.get_text(strip=True) if page.title else ""
            if title != "URP高校教学管理与服务平台（学生）" and not page.select_one('a[href*="logout"]'):
                raise ServiceError("教务状态探针收到未识别的页面。")
            after = session_cookies(session)
            if after != before:
                save_cookies(after)

        old_expiries = {(cookie["domain"], cookie["path"]): cookie["expires"]
                        for cookie in before if cookie["name"] == "JSESSIONID"
                        and cookie["expires"] is not None}
        extended = any(
            cookie["name"] == "JSESSIONID" and cookie["expires"] is not None
            and cookie["expires"] > old_expiries.get((cookie["domain"], cookie["path"]), cookie["expires"])
            for cookie in after
        )
        result = {"authenticated": True, "cookies_updated": after != before, "cookie_expiry_extended": extended}
        if not extended:
            result["message"] = "会话当前有效，平台未返回更晚的 JSESSIONID 到期时间，无法确认续期。"
        return result
    except LoginRequired as exc:
        return {"authenticated": False, "message": str(exc)}


@server.tool()
@guarded
def scu_list_schedule(term: str | None = None) -> dict[str, object]:
    """查询课表，term 使用教务学期编号（例 2026-2027-1-1），省略查询当前学期。"""
    with authenticated() as session:
        return fetch_schedule(session, term)


def first_monday_from_schedule(page, today):
    for node in page.select(".span_bbzx"):
        week = match_text(r"第\s*(\d+)\s*周", node.get_text(" ", strip=True))
        if week and 1 <= int(week) <= 53:
            return today - timedelta(days=today.weekday(), weeks=int(week) - 1)
    return None


def fetch_schedule(session, term=None):
    first_monday = None
    if term is None:
        weekly = BeautifulSoup(request(session, WEEKLY).content, "html.parser")
        first_monday = first_monday_from_schedule(weekly, resolve_day(None))
        selector = weekly.select_one('#soliderboxval, [name="soliderboxval"], .soliderboxval')
        term = selector.get("value") if selector else None
        if not term or not re.fullmatch(r"[\d-]+", term):
            raise ServiceError("未找到当前教务学期。")
        payload = request(session, f"{SCHEDULE.removesuffix('/callback')}/weekLySchedule/callback/{term}",
                          referer=WEEKLY).json()
        if "dateList" not in payload:
            raise ServiceError("未识别当前学期课表。")
        courses = [row for day in payload["dateList"] for row in day.get("selectCourseList", [])]
        for key in ("allCourseList", "otherCourseList", "notArrangementCourseList", "noScheduleList",
                    "selectCourseList"):
            courses.extend(payload.get(key) or [])
    else:
        options, _ = semesters(session)
        if term not in options:
            raise ServiceError("未找到指定教务学期。")
        data = request(session, SCHEDULE, data={"planCode": term}, referer=CALENDAR).json()
        courses = [course for group in data["xkxx"] for course in group.values()]

    items = {}
    for course in courses:
        name = course.get("courseName") or course.get("kcm")
        if not name:
            continue
        course_id = course.get("id") or {}
        code = (course_id.get("coureNumber") if isinstance(course_id, dict) else None) or course.get("courseNumber")
        for slot in course.get("timeAndPlaceList") or [course]:
            first = int(slot.get("classSessions") or slot.get("skjc") or 0)
            length = int(slot.get("continuingSession") or slot.get("cxjc") or 0)
            sections = list(range(first, first + length)) if 1 <= first <= first + length - 1 <= 12 else []
            weekday = int(slot.get("classDay") or slot.get("skxq") or 0)
            weekday = weekday if 1 <= weekday <= 7 else None
            campus = slot.get("campusName") or slot.get("campusCode") or slot.get("campusNumber")
            timetable = periods(campus)
            room = " ".join(str(value) for value in (
                slot.get("teachingBuildingName") or slot.get("jxlm"),
                slot.get("classroomName") or slot.get("jasm"),
            ) if value) or slot.get("customPlace") or slot.get("teachingPlace")
            weeks = slot.get("classWeek") or slot.get("weekDescription") or course.get("skzcs")
            row = {"course": name, "code": code, "teacher": course.get("attendClassTeacher"),
                   "credits": number(course.get("unit", course.get("xf"))),
                   "property": course.get("coursePropertiesName"), "weekday": weekday,
                   "weeks": weeks, "week_numbers": teaching_weeks(weeks), "sections": sections,
                   "classroom": room, "campus": campus,
                   "start_time": timetable[sections[0] - 1][0] if sections and timetable else None,
                   "end_time": timetable[sections[-1] - 1][1] if sections and timetable else None}
            items[(code, name, row["teacher"], weekday, tuple(sections), room, campus,
                   tuple(row["week_numbers"]))] = row
    scheduled = {(row["code"], row["course"]) for row in items.values() if row["sections"]}
    return {"term": term, "first_monday": first_monday.isoformat() if first_monday else None,
            "items": [row for row in items.values() if row["sections"] or
                      (row["code"], row["course"]) not in scheduled]}


def match_text(pattern, text):
    match = re.search(pattern, text)
    return match.group(1).strip() if match else None


@server.tool()
@guarded
def scu_list_exams(term: str | None = None) -> dict[str, object]:
    """查询当前学期考试安排，接受当前教务学期编号。"""
    with authenticated() as session:
        _, current = semesters(session)
        if term and term != current:
            raise ServiceError("考试安排页面仅提供当前学期。")
        return {"term": current, **fetch_exam_index(session)}


def fetch_exam_index(session):
    page = BeautifulSoup(request(session, EXAMS).content, "html.parser")
    items = []
    for card in page.select(".widget-box"):
        title = card.select_one(".widget-title")
        if title is None:
            continue
        text = card.get_text("\n", strip=True)
        items.append({"course": title.get_text(" ", strip=True),
                      "date": match_text(r"(\d{4}-\d{2}-\d{2})", text),
                      "time": match_text(r"(\d{2}:\d{2}\s*[-–]\s*\d{2}:\d{2})", text),
                      "location": match_text(r"地点\s*[:：]\s*([^\n]+)", text),
                      "seat": match_text(r"座位号\s*[:：]\s*([^\n]+)", text)})
    if items:
        return {"items": items}
    if any(NO_EXAMS in node.get_text(" ", strip=True) for node in page.select(".alert")):
        return {"items": [], "empty_reason": "教务考试安排页确认当前没有与你相关的考试。"}
    raise ServiceError("未识别教务考试安排页面，无法确认是否有考试。")


@server.tool()
@guarded
def scu_list_grades(term: str | None = None) -> dict[str, object]:
    """查询全量成绩，term 可用教务学期编号或学期名称。"""
    with authenticated() as session:
        return {"items": fetch_grades(session, term)}


def fetch_grades(session, term=None):
    html = request(session, GRADES).text
    callback = match_text(
        r"(/student/integratedQuery/scoreQuery/[\w-]+/allTermScores/data)", html)
    if not callback:
        raise ServiceError("未找到教务成绩查询接口。")
    labels = semesters(session)[0] if term else {}

    def term_key(value):
        return re.sub(r"\s+|[（(]当前[）)]", "", str(value or ""))

    page, page_size = 1, 1000
    items = []
    while True:
        payload = request(session, callback, data={"pageNum": page, "pageSize": page_size},
                          referer=GRADES).json()
        if isinstance(payload, dict):
            payload = payload.get("list", payload)
        rows = payload["records"] if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise ServiceError("教务成绩响应格式异常。")
        for row in rows:
            label = row.get("ZXJXJHM")
            code_term = row.get("ZXJXJH")
            accepted = {term_key(label), term_key(code_term)}
            if term and not accepted.intersection({term_key(term), term_key(labels.get(term, term))}):
                continue
            score = number(row.get("KCCJ"))
            if score is not None and not 0 <= score <= 100:
                score = None
            level = row.get("DJM")
            graded = str(row.get("CJLRFSDM")) == "002"
            grade_point = LEVELS.get(str(level).upper()) if graded or score is None else points(score)
            if grade_point is None:
                grade_point = points(score)
            items.append({"course": row.get("KCM"), "code": row.get("KCH"), "term": label or code_term,
                          "credits": number(row.get("XF")), "score": score,
                          "display_score": level if graded and level else row.get("KCCJ"),
                          "grade_level": level, "grade_points": grade_point,
                          "property": row.get("KCSXMC"), "required": row.get("KCSXMC") == "必修",
                          "pass_status": row.get("WTGYYSM")})
        if len(rows) < page_size:
            return items
        if page == 10:
            raise ServiceError("成绩列表超过可安全读取的分页范围。")
        page += 1


def plan_nodes(html):
    raw = match_text(r"(?s)var\s+zNodes\s*=\s*(\[.*?\]);", html)
    return json.loads(raw) if raw is not None else None


@server.tool()
@guarded
def scu_list_credits() -> dict[str, object]:
    """查询培养方案各类别的已修学分、要求学分及完成状态。"""
    with authenticated() as session:
        return {"items": fetch_credits(session)}


def fetch_credits(session):
    page = request(session, PLAN + "/index").text
    groups = {None: plan_nodes(page)}
    if groups[None] is None:
        ids = dict.fromkeys(re.findall(
            r"""getPyfaIndex(?:/|\(\s*(?:['"]|&#39;)?)(\d+)""", page))
        if not ids:
            raise ServiceError("未识别培养方案完成页面。")
        groups.clear()
        for plan_id in ids:
            if groups:
                time.sleep(0.6)
            groups[plan_id] = plan_nodes(request(
                session, f"{PLAN}/getPyfaIndex/{plan_id}", referer=PLAN + "/index").text)
    if any(rows is None for rows in groups.values()):
        raise ServiceError("培养方案完成数据格式异常。")
    return [{"plan_id": plan_id, "name": row.get("name"),
             "required_credits": row.get("zsxf"), "earned_credits": row.get("yxxf"),
             "completed": row.get("sfwc") == "是" if row.get("sfwc") else None}
            for plan_id, rows in groups.items() for row in rows]


def fetch_exams(session, start, end):
    if end < start:
        raise ServiceError("考试结束查询日期必须晚于或等于起始日期。")
    response = request(session, EXAMS.removesuffix("/index") + "/detail",
                       params={"start": start.isoformat(), "end": end.isoformat()}, referer=EXAMS)
    date_range = {"start_date": str(start), "end_date": str(end)}
    if response.content.strip() == b"]":
        index = fetch_exam_index(session)
        if index.get("empty_reason"):
            return {**date_range, **index, "source": "current_term_exam_index"}
        raise ServiceError("教务考试日历返回了无效数据，当前学期安排请用 scu_list_exams 查询。")
    try:
        data = response.json()
    except ValueError:
        raise ServiceError("教务考试日历返回了非 JSON 响应。") from None
    rows = data.get("list") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ServiceError("未识别教务考试列表。")
    items = []
    for row in rows:
        time_text = str(row.get("kssj") or "")
        day = match_text(r"(\d{4}-\d{2}-\d{2})", time_text)
        clocks = re.findall(r"\b\d{1,2}:\d{2}\b", time_text)
        values = [row.get("start"), row.get("end")]
        if day and len(clocks) >= 2:
            values = [value or f"{day}T{clock.zfill(5)}"
                      for value, clock in zip(values, clocks[:2], strict=True)]
        times = []
        for value in values:
            try:
                parsed = datetime.fromisoformat(str(value))
                times.append((parsed if parsed.tzinfo else parsed.replace(tzinfo=TZ)).isoformat())
            except ValueError:
                times.append(None)
        items.append({"course": row.get("kcm") or row.get("title"), "time": time_text or None,
                      "starts_at": times[0], "ends_at": times[1],
                      "location": row.get("ksdd") or row.get("place"),
                      "seat": row.get("zwh"), "status": row.get("status")})
    return {**date_range, "items": items}


@server.tool()
@guarded
def scu_get_schedule(term: str | None = None) -> dict[str, object]:
    """查询课表、教学周、上课节次及对应校区的分钟级起止。"""
    return scu_list_schedule(term)


@server.tool()
@guarded
def scu_get_grades(term: str | None = None, required_only: bool = False) -> dict[str, object]:
    """查询全量成绩和学分加权指标，可仅列出必修课程。"""
    with authenticated() as session:
        items = fetch_grades(session, term)
    required = [row for row in items if row["required"]]
    return {"items": required if required_only else items,
            "overall": summarize(items), "required": summarize(required)}


class GradeChange(BaseModel):
    course_code: str = Field(min_length=1)
    score: float = Field(ge=0, le=100)
    term: str | None = None
    credits: float | None = Field(default=None, gt=0)
    required: bool | None = None


@server.tool()
@guarded
def scu_simulate_gpa(changes: list[GradeChange]) -> dict[str, object]:
    """模拟替换成绩或新增预期课程，返回全科和必修的均分及 GPA 变化。"""
    with authenticated() as session:
        items = fetch_grades(session)
    return compare_grades(items, [change.model_dump() for change in changes])


@server.tool()
@guarded
def scu_get_exams(start_date: str | None = None, end_date: str | None = None) -> dict[str, object]:
    """按 YYYY-MM-DD 日期范围查询考试、起止时间、考场与座位。"""
    today = resolve_day(None)
    start = resolve_day(start_date) if start_date else today - timedelta(days=30)
    end = resolve_day(end_date) if end_date else today + timedelta(days=120)
    with authenticated() as session:
        return fetch_exams(session, start, end)


@server.tool()
@guarded
def scu_get_study_plan(major: str | None = None, cohort: int | None = None) -> dict[str, object]:
    """查询培养方案大纲、毕业学分要求与已修、在读、待修课程。"""
    with authenticated() as session:
        profile = BeautifulSoup(request(session, WEEKLY).content, "html.parser").get_text(" ", strip=True)
        major = major or match_text(r"专业\s*[:：]\s*([^\s]+)", profile)
        if cohort is None:
            year = match_text(r"(?:年级\s*[:：]\s*)(\d{4})", profile)
            cohort = int(year) if year else None
        if not major or cohort is None:
            raise ServiceError("未能从教务页面识别专业或年级，请显式提供 major 和 cohort。")
        records = request(session, PROGRAM + "/load", data={
            "pageNum": 1, "pageSize": 500, "nj": cohort, "lx": 1, "xdlx": "00001",
        }, referer=PROGRAM + "/index").json()["data"]["records"]
        matching = [record for record in records if record.get("FAJHH") and
                    (major == record.get("ZYM") or major in (record.get("FAMC") or ""))]
        exact = [record for record in matching if major in (record.get("ZYM"), record.get("FAMC"))]
        matching = exact or matching
        if len(matching) != 1:
            raise ServiceError("培养方案匹配结果不唯一，请提供更精确的专业和年级。")
        program = matching[0]
        detail = request(session, PROGRAM + "/detail", data={"fajhh": program["FAJHH"], "lx": "1"},
                         referer=PROGRAM + "/index").json()
        grades = fetch_grades(session)
        schedule = fetch_schedule(session)["items"]
        completion = fetch_credits(session)

    passed = {}
    for row in grades:
        if row["grade_points"] is not None and row["grade_points"] >= 1:
            passed[row["course"]] = row
    active = {row["course"]: row for row in schedule if row["course"] not in passed}
    tree = detail["treeList"]
    names = {str(node["id"]): BeautifulSoup(node.get("name") or "", "html.parser").get_text(" ", strip=True)
             for node in tree}
    items = []
    for node in tree:
        if "@" not in (node.get("urlPath") or ""):
            continue
        label = names[str(node["id"])]
        name = re.sub(r"\s*(必修|选修|限选|任选).*$", "", label).strip()
        source = passed.get(name) or active.get(name) or {}
        items.append({"course": name, "category": names.get(str(node.get("pId"))),
                      "status": "已修" if name in passed else "在读" if name in active else "待修",
                      "credits": number(node.get("xf")) if node.get("xf") is not None else source.get("credits")})
    required = number((detail.get("jhFajhb") or {}).get("yqzxf"))
    known_earned = [item["credits"] for item in items if item["status"] == "已修" and item["credits"] is not None]
    return {"program": program.get("FAMC"), "major": major, "cohort": cohort,
            "required_credits": required, "items": items, "completion": completion,
            "matched_earned_credits": round(sum(known_earned), 2) if known_earned else None}


def availability_flag(text, keywords):
    for keyword in keywords:
        if re.search(rf"(?:无|没有|未配备|不含)\s*{keyword}", text):
            return False
    return True if any(keyword in text for keyword in keywords) else None


@server.tool()
@guarded
def scu_get_free_classrooms(
    campus: str = "03", building: str | None = None, date: str | None = None,
    time: Literal["morning", "afternoon", "evening", "all"] = "all",
    period: int | None = None, min_capacity: int = 0, only_free: bool = True,
) -> dict[str, object]:
    """按校区、楼栋、日期和时段查询教室容量、设施与 1–12 节占用；省略楼栋时列出可选楼栋。"""
    if (period is not None and not 1 <= period <= 12) or min_capacity < 0:
        raise ServiceError("节次须在 1 至 12 之间，最小容量不能为负。")
    day = resolve_day(date)
    with authenticated() as session:
        catalog = BeautifulSoup(request(session, ROOMS + "/index").content, "html.parser")
        campus_input = catalog.select_one("#xqList")
        building_input = catalog.select_one("#jxlList")
        if campus_input is None or building_input is None:
            raise ServiceError("未识别教务校区与教学楼列表。")
        campus_options = json.loads(campus_input["value"])
        building_options = json.loads(building_input["value"])
        campus_row = next((row for row in campus_options if campus in (
            str(row["campusNumber"]), row["campusName"], row["campusName"].removesuffix("校区"),
        )), None)
        if campus_row is None:
            raise ServiceError("未找到指定校区。")
        campus_code = str(campus_row["campusNumber"])
        buildings = [{"code": str(row["id"]["teachingBuildingNumber"]), "name": row["teachingBuildingName"]}
                     for row in building_options if str(row["id"]["campusNumber"]) == campus_code]
        if not building:
            return {"campus": campus_row["campusName"], "buildings": buildings}
        selected = next((row for row in buildings if building in (row["name"], row["code"])), None)
        if selected is None:
            raise ServiceError("未找到该校区中的指定教学楼。")
        payload = request(session, ROOMS + "/jasInfo", data={
            "xqh": campus_code, "jxlh": selected["code"], "searchDate": str(day),
            "jslx": "", "jasm": "", "zwFrom": "", "zwTo": "",
        }, referer=ROOMS + "/index").json()

    rooms = {}
    for row in payload["classrooms"]:
        room_id = str(row["id"]["classroomNumber"])
        remark = row.get("remark") or ""
        capacity = number(row.get("placeNum"))
        rooms[room_id] = {"name": row.get("classroomName"), "room_number": room_id,
                          "capacity": int(capacity) if capacity is not None else None,
                          "remark": remark, "air_conditioner": availability_flag(remark, ("空调",)),
                          "seminar_table": availability_flag(remark, ("研讨桌", "讨论桌")),
                          "occupied": [False] * 12}
    for row in payload["classroomTime"]:
        room = rooms.get(str(row["id"]["classroomNumber"]))
        if room is None:
            continue
        first = int(row["id"]["sessionstart"])
        duration = max(1, int(row.get("continuingsession") or 1))
        for index in range(max(1, first) - 1, min(first + duration - 1, 12)):
            room["occupied"][index] = True
    times = {"morning": range(1, 5), "afternoon": range(5, 10),
             "evening": range(10, 13), "all": range(1, 13)}
    selected_periods = [period] if period is not None else list(times[time])
    items = []
    for row in rooms.values():
        row["free_for_selection"] = not any(row["occupied"][index - 1] for index in selected_periods)
        if (only_free and not row["free_for_selection"]) or (min_capacity and (row["capacity"] or 0) < min_capacity):
            continue
        items.append(row)
    timetable = periods(CAMPUSES.get(campus_code, campus_row["campusName"]))
    return {"campus": campus_row["campusName"], "building": selected, "date": str(day),
            "teaching_week": payload.get("jxzc"), "selected_periods": selected_periods,
            "timetable": [{"period": i, "start": start, "end": end}
                          for i, (start, end) in enumerate(timetable or [], 1)],
            "items": items}


class CalendarExam(BaseModel):
    course: str
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    location: str | None = None
    seat: str | int | None = None


@server.tool()
@guarded
def scu_export_calendar(first_monday: str | None = None, term: str | None = None,
                        include_exams: bool | None = None,
                        exam_items: list[CalendarExam] | None = None) -> dict[str, object]:
    """导出课表 ICS，从当前教学周自动推导首周周一。可传入已查询的考试条目。"""
    if include_exams and exam_items is None:
        raise ServiceError("请通过 exam_items 提供已经查询到的考试条目。")
    monday = resolve_day(first_monday) if first_monday else None
    if monday and monday.weekday():
        raise ServiceError("第一周日期必须是星期一。")
    with authenticated() as session:
        schedule = fetch_schedule(session, term if monday else None)
    if term and term != schedule["term"]:
        raise ServiceError("查询历史学期时须提供第一周周一。")
    if monday is None:
        if not schedule["first_monday"]:
            raise ServiceError("课表没有当前教学周信息，请提供第一周周一。")
        monday = resolve_day(schedule["first_monday"])
    exams = [exam.model_dump(mode="json") for exam in exam_items or []] if include_exams is not False else []
    return {"term": schedule["term"], "first_monday": monday.isoformat(),
            **export_ics(schedule["items"], exams, monday)}


@server.tool()
@guarded
def scu_export_grades_csv(term: str | None = None, required_only: bool = False) -> dict[str, object]:
    """导出成绩单 CSV 文本，可仅导出必修课程。"""
    with authenticated() as session:
        items = fetch_grades(session, term)
    if required_only:
        items = [row for row in items if row["required"]]
    return {"filename": "scu-grades.csv", "mime_type": "text/csv", "rows": len(items),
            "content": export_csv(items)}


@server.tool()
@guarded
def scu_todos_list(course: str | None = None, include_done: bool = True) -> dict[str, object]:
    """列出本地课程待办，可按课程筛选。"""
    return {"items": [row for row in list_todos()
                      if (course is None or row["course"] == course)
                      and (include_done or not row["done"])]}


@server.tool()
@guarded
def scu_todos_add(title: str, course: str | None = None, deadline: str | None = None,
                  confirm: bool = False) -> dict[str, object]:
    """添加本地待办，截止时间使用 ISO 8601。写入须显式开启并确认。"""
    title = title.strip()
    if not title:
        raise ServiceError("待办标题不能为空。")
    if deadline:
        parsed = datetime.fromisoformat(deadline)
        deadline = (parsed if parsed.tzinfo else parsed.replace(tzinfo=TZ)).isoformat()
    with update_todos(confirm) as todos:
        row = {"id": uuid4().hex, "title": title, "course": course, "deadline": deadline, "done": False}
        todos.append(row)
    return row


@server.tool()
@guarded
def scu_todos_toggle(todo_id: str, done: bool, confirm: bool = False) -> dict[str, object]:
    """按待办 ID 设置完成状态。写入须显式开启并确认。"""
    with update_todos(confirm) as todos:
        row = next((item for item in todos if item["id"] == todo_id), None)
        if row is None:
            raise ServiceError("未找到待办。")
        row["done"] = done
    return row


if __name__ == "__main__":
    server.run(transport="stdio")
