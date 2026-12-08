from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from scu_mcp_common import CONFIG, ServiceError
from scu_sso.state import config_lock, read_private, write_private

HISTORY_FILE = CONFIG / "ele-history.json"
CAMPUS_TIMEZONE = ZoneInfo("Asia/Shanghai")
MAX_DAYS = 90


def load_history():
    try:
        return read_private(HISTORY_FILE)
    except FileNotFoundError:
        return []


def record_balances(balances):
    now = datetime.now(CAMPUS_TIMEZONE)
    earliest = (now.date() - timedelta(days=MAX_DAYS - 1)).isoformat()
    timestamp = now.isoformat(timespec="seconds")
    with config_lock("ele-history"):
        records = [row for row in load_history() if row["read_at"][:10] >= earliest]
        for circuit, data in balances.items():
            if not data or data["balance_kwh"] is None or not data["room"]["room_no"]:
                continue
            records = [row for row in records if not (
                row["read_at"][:10] == timestamp[:10] and row["circuit"] == circuit and row["room"] == data["room"]
            )]
            records.append({"read_at": timestamp, "circuit": circuit, **data})
        write_private(HISTORY_FILE, records)


def get_history(days):
    if not 1 <= days <= MAX_DAYS:
        raise ServiceError(f"days 须介于 1 和 {MAX_DAYS}。")
    cutoff = (datetime.now(CAMPUS_TIMEZONE).date() - timedelta(days=days - 1)).isoformat()
    with config_lock("ele-history"):
        records = sorted((row for row in load_history() if row["read_at"][:10] >= cutoff),
                         key=lambda row: row["read_at"])
    previous = {}
    for row in records:
        key = (row["circuit"], tuple(row["room"][field] for field in ("campus", "building", "unit", "room_no")))
        earlier = previous.get(key)
        row["previous_read_at"] = earlier["read_at"] if earlier else None
        row["balance_drop_kwh"] = None
        if earlier and row["balance_kwh"] <= earlier["balance_kwh"]:
            row["balance_drop_kwh"] = round(earlier["balance_kwh"] - row["balance_kwh"], 4)
        previous[key] = row
    return {"source": "local_balance_snapshots", "days": days, "records": records}
