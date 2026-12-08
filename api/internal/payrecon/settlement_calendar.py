"""Versioned demonstration calendars. A snapshot embeds its terms for later review."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


PROFILE = "synthetic-business-days-v1"
CALENDARS = {
    "JadePay": {"closed":["2026-10-01","2026-10-02","2027-01-01"],"bank_days":1,"grace_minutes":60},
    "CedarPay": {"closed":["2026-12-25","2027-01-01"],"bank_days":2,"grace_minutes":120},
}
FIRST_DAY = "2026-01-01"
LAST_DAY = "2027-12-31"


def snapshot_profile(channel, name, rules):
    if name!=PROFILE or channel not in CALENDARS:
        raise ValueError("未发布该渠道的演示结算日历")
    return {"id":PROFILE, "channel":channel, "from":FIRST_DAY, "to":LAST_DAY,
            **CALENDARS[channel], "rules":[rule for rule in rules if rule["channel"]==channel]}


def _within(day, calendar):
    return calendar["from"]<=day.isoformat()<=calendar["to"]


def _working(day, calendar):
    return day.weekday()<5 and day.isoformat() not in calendar["closed"]


def _next_working(day, calendar):
    while _within(day,calendar):
        if _working(day,calendar):
            return day
        day+=timedelta(days=1)
    return None


def _advance(day, lag, calendar):
    if not _within(day,calendar):
        return None
    for _ in range(lag):
        day=_next_working(day+timedelta(days=1),calendar)
        if day is None:
            return None
    return day


def settlement_due(entry, rule, calendar):
    zone = ZoneInfo(rule["tz"])
    local = datetime.fromisoformat(entry.time).astimezone(zone)
    if not _within(local.date(),calendar):
        return None
    day = _next_working(local.date(),calendar)
    if day is None:
        return None
    if day==local.date() and local.hour>=rule["cutoff"]:
        day = _advance(day,1,calendar)
    due = _advance(day,rule["days"],calendar) if day else None
    return datetime.combine(due,time.fromisoformat(rule["end"]),zone) if due else None


def bank_due(entry, rule, calendar):
    zone = ZoneInfo(rule["tz"])
    local = datetime.fromisoformat(entry.time).astimezone(zone)
    due = _advance(local.date(),calendar["bank_days"],calendar)
    if due is None:
        return None
    grace = datetime.combine(due,local.timetz())+timedelta(minutes=calendar["grace_minutes"])
    if _within(grace.date(),calendar):
        return grace
    return None
