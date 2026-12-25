from datetime import datetime

import pytest

from molly.when import next_occurrence, parse_repeat, parse_when

NOW = datetime(2026, 12, 25, 10, 30)  # a Friday


@pytest.mark.parametrize("text, at, has_time, rest", [
    ("call mum tomorrow at 5pm", "2026-12-26 17:00", True, "call mum"),
    ("stretch in 20 minutes", "2026-12-25 10:50", True, "stretch"),
    ("stretch in five minutes", "2026-12-25 10:35", True, "stretch"),
    ("leave in half an hour", "2026-12-25 11:00", True, "leave"),
    ("leave in 1 hour and 30 minutes", "2026-12-25 12:00", True, "leave"),
    ("leave in an hour", "2026-12-25 11:30", True, "leave"),
    ("pay rent in 3 days", "2026-12-28 00:00", False, "pay rent"),
    ("submit lab report by monday", "2026-12-28 00:00", False, "submit lab report"),
    ("submit lab report by Monday 11:59 pm", "2026-12-28 23:59", True, "submit lab report"),
    ("gym next friday at 7", "2027-01-01 19:00", True, "gym"),
    ("lunch at 1", "2026-12-25 13:00", True, "lunch"),
    ("standup at 9", "2026-12-25 21:00", True, "standup"),
    ("standup at 9am", "2026-12-26 09:00", True, "standup"),
    ("standup tomorrow at 9", "2026-12-26 09:00", True, "standup"),
    ("call at 5.30pm", "2026-12-25 17:30", True, "call"),
    ("call at 5 p.m.", "2026-12-25 17:00", True, "call"),
    ("report on 3 January", "2027-01-03 00:00", False, "report"),
    ("report on January 3rd, 2027 at 14:00", "2027-01-03 14:00", True, "report"),
    ("report 28/12", "2026-12-28 00:00", False, "report"),
    ("2026-12-28T17:00:00", "2026-12-28 17:00", True, ""),
    ("read tonight", "2026-12-25 20:00", True, "read"),
    ("read tonight at 9", "2026-12-25 21:00", True, "read"),
    ("run tomorrow morning", "2026-12-26 09:00", True, "run"),
    ("lunch at noon", "2026-12-25 12:00", True, "lunch"),
    ("pack on sat", "2026-12-26 00:00", False, "pack"),
    ("visit the day after tomorrow", "2026-12-27 00:00", False, "visit"),
])
def test_parse(text, at, has_time, rest):
    found = parse_when(text, NOW)
    assert (f"{found.at:%Y-%m-%d %H:%M}", found.has_time, found.rest) == (at, has_time, rest)


@pytest.mark.parametrize("text", [
    "buy milk", "email 3 friends", "I may go", "he sat down", "31 February", "at 25:00",
    "in 99999999999 days", "read chapter 5", "",
])
def test_no_date(text):
    assert parse_when(text, NOW) is None


def test_repeat():
    repeat, rest = parse_repeat("take vitamins every day at 9am")
    assert repeat == "daily" and parse_when(rest, NOW).rest == "take vitamins"
    repeat, rest = parse_repeat("review ads every monday at 10am")
    found = parse_when(rest, NOW)
    assert repeat == "weekly" and found.at == datetime(2026, 12, 28, 10)


def test_next_occurrence_skips_missed_days_and_weekends():
    due = datetime(2026, 12, 1, 9).astimezone()
    after = datetime(2026, 12, 25, 10).astimezone()
    assert next_occurrence(due, "daily", after) == datetime(2026, 12, 26, 9).astimezone()
    assert next_occurrence(due, "weekdays", after) == datetime(2026, 12, 28, 9).astimezone()
    assert next_occurrence(due, "weekly", after) == datetime(2026, 12, 29, 9).astimezone()
