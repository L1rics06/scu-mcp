import csv
import hashlib
import io
import math
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from scu_mcp_common import ServiceError

TZ = ZoneInfo("Asia/Shanghai")
CAMPUSES = {"01": "望江", "02": "华西", "03": "江安"}
PERIODS = {
    "江安": (
        ("08:15", "09:00"), ("09:10", "09:55"), ("10:15", "11:00"), ("11:10", "11:55"),
        ("13:50", "14:35"), ("14:45", "15:30"), ("15:40", "16:25"), ("16:45", "17:30"),
        ("17:40", "18:25"), ("19:20", "20:05"), ("20:15", "21:00"), ("21:10", "21:55"),
    ),
    "望江": (
        ("08:00", "08:45"), ("08:55", "09:40"), ("10:00", "10:45"), ("10:55", "11:40"),
        ("14:00", "14:45"), ("14:55", "15:40"), ("15:50", "16:35"), ("16:55", "17:40"),
        ("17:50", "18:35"), ("19:30", "20:15"), ("20:25", "21:10"), ("21:20", "22:05"),
    ),
}
LEVELS = {"优秀": 4.0, "良好": 3.3, "中等": 2.3, "及格": 1.0, "不及格": 0.0,
          "A": 4.0, "A-": 3.7, "B+": 3.3, "B": 3.0, "B-": 2.7, "C+": 2.3,
          "C": 2.0, "C-": 1.7, "D+": 1.3, "D": 1.0, "F": 0.0}
THRESHOLDS = ((90, 4.0), (85, 3.7), (82, 3.3), (78, 3.0), (75, 2.7),
              (72, 2.3), (68, 2.0), (64, 1.5), (60, 1.0))


def number(value):
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (ValueError, TypeError):
        return None


def points(score):
    if score is None:
        return None
    return next((gpa for threshold, gpa in THRESHOLDS if score >= threshold), 0.0)


def summarize(rows):
    def weighted(field):
        eligible = [(row[field], row["credits"]) for row in rows
                    if row[field] is not None and row["credits"]]
        credit = sum(weight for _, weight in eligible)
        return round(sum(value * weight for value, weight in eligible) / credit, 2) if credit else None

    return {"courses": len(rows), "credits": round(sum(row["credits"] or 0 for row in rows), 2),
            "weighted_average": weighted("score"), "gpa": weighted("grade_points")}


def compare_grades(rows, changes):
    before = {"overall": summarize(rows), "required": summarize([row for row in rows if row["required"]])}
    result = [row.copy() for row in rows]
    for change in changes:
        score = number(change["score"])
        if score is None or not 0 <= score <= 100:
            raise ServiceError("预期分数须在 0 至 100 之间。")
        matches = [row for row in result if row["code"] == change["course_code"]
                   and (change.get("term") is None or row["term"] == change["term"])]
        if len(matches) == 1:
            matches[0].update(score=score, grade_points=points(score))
        elif matches:
            raise ServiceError("同一课程有多条成绩，请为替换指定学期。")
        else:
            credit = number(change.get("credits"))
            if credit is None or credit <= 0 or change.get("required") is None:
                raise ServiceError("新增预期课程须提供正数学分和必修标记。")
            result.append({"code": change["course_code"], "term": change.get("term"),
                           "credits": credit, "required": change["required"],
                           "score": score, "grade_points": points(score)})
    after = {"overall": summarize(result), "required": summarize([row for row in result if row["required"]])}
    delta = {}
    for scope in before:
        delta[scope] = {key: round(after[scope][key] - before[scope][key], 2)
                        if after[scope][key] is not None and before[scope][key] is not None else None
                        for key in ("weighted_average", "gpa")}
    return {"baseline": before, "projected": after, "delta": delta}


def periods(campus):
    campus = CAMPUSES.get(str(campus), str(campus)).removesuffix("校区")
    if campus == "华西":
        campus = "望江"
    return PERIODS.get(campus)


def teaching_weeks(raw):
    text = str(raw or "").replace("（", "(").replace("）", ")")
    if re.fullmatch(r"[01]{8,}", text):
        return [index for index, value in enumerate(text, 1) if value == "1"]
    result = set()
    for first, last, parity in re.findall(r"(\d+)(?:\s*[-~至到]\s*(\d+))?\s*周?\s*(?:\(([单双])周?\))?", text):
        start, end = int(first), int(last or first)
        if 1 <= start <= end <= 53:
            result.update(week for week in range(start, end + 1)
                          if not parity or week % 2 == (parity == "单"))
    return sorted(result)


def export_csv(items):
    fields = ("course", "code", "term", "credits", "display_score", "score",
              "grade_level", "grade_points", "property")
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(fields)
    for row in items:
        writer.writerow([("'" + value if isinstance(value, str) and
                          value.lstrip().startswith(("=", "+", "-", "@")) else value)
                         for value in (row[field] for field in fields)])
    return "\ufeff" + output.getvalue()


def escape_ics(value):
    return (str(value or "").replace("\\", "\\\\").replace("\r\n", "\n")
            .replace("\r", "\n").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,"))


def fold_ics(line):
    parts = []
    current = ""
    size = 0
    for char in line:
        length = len(char.encode("utf-8"))
        if size + length > 75:
            parts.append(current)
            current, size = " ", 1
        current += char
        size += length
    return "\r\n".join([*parts, current])


def export_ics(schedule, exams, first_monday):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "CALSCALE:GREGORIAN", "PRODID:-//SCU MCP//Schedule//ZH"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    seen = set()

    def event(name, start, end, location, description):
        if end <= start or not name:
            return
        uid = hashlib.sha256(f"{name}|{start}|{end}|{location}".encode()).hexdigest()
        if uid in seen:
            return
        seen.add(uid)
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}@scu-mcp", f"DTSTAMP:{stamp}",
                      start.astimezone(timezone.utc).strftime("DTSTART:%Y%m%dT%H%M%SZ"),
                      end.astimezone(timezone.utc).strftime("DTEND:%Y%m%dT%H%M%SZ"),
                      f"SUMMARY:{escape_ics(name)}", f"LOCATION:{escape_ics(location)}",
                      f"DESCRIPTION:{escape_ics(description)}", "BEGIN:VALARM",
                      "TRIGGER:-PT15M", "ACTION:DISPLAY", f"DESCRIPTION:{escape_ics(name)}",
                      "END:VALARM", "END:VEVENT"])

    skipped = 0
    for row in schedule:
        if not all((row["week_numbers"], row["weekday"], row["start_time"], row["end_time"])):
            skipped += 1
            continue
        for week in row["week_numbers"]:
            day = first_monday + timedelta(weeks=week - 1, days=row["weekday"] - 1)
            start, end = (datetime.fromisoformat(f"{day}T{row[key]}").replace(tzinfo=TZ)
                          for key in ("start_time", "end_time"))
            event(row["course"], start, end, row["classroom"], row["teacher"])
    for row in exams:
        if not row["starts_at"] or not row["ends_at"]:
            skipped += 1
            continue
        event(row["course"], datetime.fromisoformat(row["starts_at"]),
              datetime.fromisoformat(row["ends_at"]), row["location"],
              f"座位号 {row['seat']}" if row["seat"] else "")
    lines.append("END:VCALENDAR")
    return {"filename": "scu-calendar.ics", "mime_type": "text/calendar",
            "events": len(seen), "skipped_entries": skipped,
            "content": "\r\n".join(fold_ics(line) for line in lines) + "\r\n"}


def resolve_day(value):
    return date.fromisoformat(value) if value else datetime.now(TZ).date()
