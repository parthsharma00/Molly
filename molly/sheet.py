"""The user's own spreadsheet of sales, read and never written. Also the date periods every business answer uses."""
from __future__ import annotations

import csv
import io
import math
import re
import threading
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .checks import SourceProblem
from .config import Config
from .store import iso
from .when import MONTHS, NUMBERS, friendly

BIGGEST = 50_000_000  # bytes
NONE = "-"  # an optional column the user said isn't there; empty means "use the guess"
ROLES = {  # headings that suggest each column, best first
    "date": (r"(?:order|sale|invoice|transaction|payment) ?date", r"date\b", r"\bday\b", r"(?:created|paid|ordered|sold)\b", r"\bdate"),
    "amount": (r"(?:grand|order|line|net|gross) ?total", r"total\b(?! (?:items|quantity|qty|units))", r"amount\b", r"revenue|sales\b|takings", r"\b(?:net|gross|paid|price|value)\b"),
    "product": (r"product(?: ?name| ?title)?$", r"product|\bitem(?: ?name)?$", r"\bitem|\bsku\b|service|description"),
    "order": (r"order ?(?:no|num|number|id|ref|#)", r"(?:invoice|receipt|transaction) ?(?:no|num|number|id|ref|#)", r"^(?:order|invoice)$"),
}


# Periods
@dataclass
class Period:
    label: str
    start: date
    end: date
    before: tuple[date, date]  # what it is compared with
    note: str = ""


def _shift_month(day: date, months: int) -> date:
    """The first of the month that many months away."""
    n = day.year * 12 + day.month - 1 + months
    return date(n // 12, n % 12 + 1, 1)


def last_days(n: int, end: date) -> Period:
    start = end - timedelta(days=n - 1)
    return Period(f"the last {n} days", start, end, (start - timedelta(days=n), start - timedelta(days=1)))


def period_of(text: str, today: date, include_today: bool = False) -> Period | None:
    """The period named in text. Unless include_today, only finished days count, except when today itself is asked for."""
    t, one = text.lower(), timedelta(days=1)
    last = today if include_today else today - one

    def plain(label: str, start: date, end: date, note: str = "") -> Period:
        days = (end - start).days + 1
        return Period(label, start, end, (start - timedelta(days=days), start - one), note)

    if re.search(r"\btoday\b", t):
        return plain("today", today, today)
    if re.search(r"\byesterday\b", t):
        return plain("yesterday", today - one, today - one)
    if m := re.search(rf"\b(?:last|past|previous)\s+(\d+|{'|'.join(map(re.escape, NUMBERS))})\s+(day|week|month)s?\b", t):
        n = int(float(m[1]) if m[1].isdigit() else NUMBERS[m[1]]) * {"day": 1, "week": 7, "month": 30}[m[2]]
        return last_days(n, last) if 0 < n <= 3660 else None
    if m := re.search(r"\bpast (week|month)\b", t):
        return last_days(7 if m[1] == "week" else 30, last)
    this, note = re.search(r"\bthis (week|month|year)\b", t), ""
    if this:  # so "compare last week with this week" is about this week
        unit = this[1]
        start = {"week": today - timedelta(days=today.weekday()), "month": today.replace(day=1), "year": date(today.year, 1, 1)}[unit]
        if start <= last:
            length = last - start
            earlier = {"week": start - timedelta(days=7), "month": _shift_month(start, -1), "year": date(start.year - 1, 1, 1)}[unit]
            return Period(f"this {unit} so far", start, last, (earlier, min(earlier + length, start - one)))
        note = f"This {unit} has no finished day yet, so this is last {unit}."
    named = re.search(rf"\b(?:in|for|during|of)\s+({'|'.join(MONTHS)})\b", t)
    unit = this[1] if this else m[1] if (m := re.search(r"\b(?:last|previous) (week|month|year)\b", t)) else ""
    if unit == "week":
        start = today - timedelta(days=today.weekday() + 7)
        return plain("last week", start, start + timedelta(days=6), note)
    if unit == "year":
        start = date(today.year - 1, 1, 1)
        return Period("last year", start, date(today.year - 1, 12, 31), (date(today.year - 2, 1, 1), date(today.year - 2, 12, 31)), note)
    if unit == "month" or named:
        start = _shift_month(today, -1)
        if named:
            month = MONTHS.index(named[1]) + 1
            start = date(today.year - (month > today.month), month, 1)
        end = min(_shift_month(start, 1) - one, last)
        if end < start:
            return None
        return plain("last month" if not named else f"{start:%B}", start, end, note)
    return None


def span(start: date, end: date) -> str:
    """18 to 24 Dec"""
    year = f" {end.year}" if end.year != date.today().year else ""
    if start == end:
        return f"{end.day} {end:%b}{year}"
    first = f"{start.day}" if (start.year, start.month) == (end.year, end.month) else f"{start.day} {start:%b}" + (f" {start.year}" if start.year != end.year else "")
    return f"{first} to {end.day} {end:%b}{year}"


def against(now: float, before: float, shown: str) -> str:
    """up 12% from SGD 50.00, where shown is how before is written"""
    percent = (now - before) / abs(before) * 100 if before else 0
    if now == before or (before and abs(percent) < 0.5):
        return f"about the same as {shown}"
    return f"{'up' if now > before else 'down'}{f' {abs(percent):,.0f}%' if before else ''} from {shown}"


def count(n: float, what: str) -> str:
    """3 orders, 1 order"""
    return f"{n:,.0f} {what[:-1] if n == 1 and what.endswith('s') else what}"


# Cells
def amount_of(value: Any) -> float | None:
    """A number, or text such as "$1,234.50", "1.234,50" or "(20.00)". None when it could mean two things."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    text = re.sub(r"[\s\u00a0\u202f]", "", str(value or ""))
    text = re.sub(r"^([(-]?)(?:[A-Za-z]{1,3}\$?|[$€£¥₹₩])|(?:[A-Za-z]{3}|[$€£¥₹₩])$", r"\1", text)
    negative = text.startswith(("-", "(")) and (text[0] == "-" or text.endswith(")"))
    text = text.strip("()").removeprefix("-")
    if re.fullmatch(r"\d+(?:\.(?:\d{1,2}|\d{4,}))?|\d{1,3}(?:,\d{3})+(?:\.\d+)?|0\.\d+", text):
        number = float(text.replace(",", ""))
    elif re.fullmatch(r"\d+,\d{1,2}|\d{1,3}(?:\.\d{3})+,\d+|\d{1,3}(?:\.\d{3}){2,}", text):
        number = float(text.replace(".", "").replace(",", "."))
    else:
        return None
    return -number if negative else number


_NUMERIC = re.compile(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})\b")


def month_first(values: Iterable[Any]) -> bool | None:
    """Whether dates like 12/25/2026 are used in this column. None if they never settle it."""
    pairs = [(int(m[1]), int(m[2])) for v in values if isinstance(v, str) and (m := _NUMERIC.match(v.strip()))]
    american, other = any(b > 12 for _, b in pairs), any(a > 12 for a, _ in pairs)
    return american if american != other else (None if pairs else False)


def day_of(value: Any, american: bool = False) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = re.sub(r"[T ,]+\d{1,2}:\d\d.*$", "", str(value or "").strip())
    try:
        if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text):
            return date(int(m[1]), int(m[2]), int(m[3]))
        if m := _NUMERIC.fullmatch(text):
            a, b, year = int(m[1]), int(m[2]), int(m[3])
            day, month = (b, a) if (american and a <= 12) or b > 12 else (a, b)
            return date(year + 2000 if year < 100 else year, month, day)
    except ValueError:
        return None
    text = re.sub(r"[\s,-]+", " ", re.sub(r"^[A-Za-z]+day,? ", "", text))
    for form in ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y", "%d %b %y"):
        try:
            return datetime.strptime(text, form).date()
        except ValueError:
            pass
    return None


# The file
@dataclass
class Table:
    changed: str  # when the file was last saved, in UTC
    tabs: list[str]
    tab: str
    headings: list[str]
    columns: dict[str, str]  # role -> heading, empty when there is none
    guessed: bool
    rows: list[tuple[date, float, str, str]] = field(default_factory=list)  # day, amount, product, order
    skipped: list[tuple[int, str]] = field(default_factory=list)  # row number, why
    notes: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return bool(self.columns["date"] and self.columns["amount"])


def _letter(i: int) -> str:
    return (_letter(i // 26 - 1) if i >= 26 else "") + chr(65 + i % 26)


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _heading_row(rows: list[list[Any]]) -> int:
    """The first row that looks like headings. Titles are often written above them."""
    texts = [[str(v) for v in r if isinstance(v, str) and v.strip()] for r in rows[:25]]
    for i, words in enumerate(texts):
        if len(words) > 1 and all(guess(words)[r] for r in ("date", "amount")):
            return i
    return next((i for i, words in enumerate(texts) if len(words) > 1), 0)


def guess(headings: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for role, patterns in ROLES.items():
        found[role] = next((h for p in patterns for h in headings if h not in found.values() and re.search(p, h, re.I)), "")
    return found


def _csv_rows(raw: bytes) -> list[list[Any]]:
    for encoding in ("utf-16",) if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise SourceProblem("I can't read the text in that file.")
    try:
        dialect: Any = csv.Sniffer().sniff(text[:20_000], ",;\t")
    except csv.Error:
        dialect = csv.excel
    try:
        return [list(r) for r in csv.reader(io.StringIO(text, newline=""), dialect)]
    except csv.Error:
        raise SourceProblem("That CSV file is damaged or isn't really a CSV file.") from None


def read(path: Path, tab: str = "", chosen: dict[str, str] | None = None) -> Table:
    """Read the whole file in one go and close it, so Excel can still save it. Raises SourceProblem."""
    chosen = chosen or {}
    try:
        if path.stat().st_size > BIGGEST:
            raise SourceProblem(f"{path.name} is too large for me to read.")
        saved = path.stat().st_mtime
        with open(path, "rb") as file:
            raw = file.read()
    except FileNotFoundError:
        raise SourceProblem(f"I can't find {path.name}. It may have been moved or renamed.") from None
    except PermissionError:
        raise SourceProblem(f"Another program is using {path.name}, so I can't read it right now.") from None
    except OSError:
        raise SourceProblem(f"I can't open {path.name} right now.") from None

    formulas = None
    if path.suffix.lower() == ".csv":
        tabs, tab, rows = [], "", _csv_rows(raw)
    else:
        import openpyxl

        def cells(values: bool) -> tuple[list[str], str, list[list[Any]]]:
            book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=values)
            try:
                sheets = {s.title: s for s in book.worksheets}
                if tab and tab not in sheets:
                    raise SourceProblem(f"{path.name} no longer has a sheet called “{tab}”. Choose it again on the Business page.")
                sheet = sheets[tab or next(iter(sheets))]
                sheet.reset_dimensions()  # some programs save the wrong size
                return list(sheets), sheet.title, [list(r) for r in sheet.iter_rows(values_only=True)]
            finally:
                book.close()
        try:
            tabs, tab, rows = cells(True)
            formulas = lambda: cells(False)[2]  # noqa: E731
        except SourceProblem:
            raise
        except (zipfile.BadZipFile, KeyError, ValueError, StopIteration, SyntaxError, TypeError, OSError):
            raise SourceProblem(f"I can't read {path.name}. It may be damaged, protected with a password, or not a real .xlsx file.") from None

    top = _heading_row(rows)
    head = rows[top] if rows else []
    width = max((len(r) for r in rows[top:]), default=0)
    headings: list[str] = []
    for i in range(width):
        name = " ".join(str(head[i]).split()) if i < len(head) and not _blank(head[i]) else f"Column {_letter(i)}"
        headings.append(f"{name} (column {_letter(i)})" if name in headings else name)
    columns, guesses = {}, guess(headings)
    for role in ROLES:
        want = chosen.get(role, "")
        if want and want != NONE and want not in headings:
            raise SourceProblem(f"{path.name} no longer has a column called “{want}”. Choose the columns again on the Business page.")
        columns[role] = "" if want == NONE else want or guesses[role]
    table = Table(iso(datetime.fromtimestamp(saved, timezone.utc)), tabs, tab, headings, columns, not any(chosen.values()))
    if table.ready:
        _fill(table, rows, top, formulas)
    return table


def _fill(table: Table, rows: list[list[Any]], top: int, formulas: Any) -> None:
    where = {role: table.headings.index(h) if h else -1 for role, h in table.columns.items()}

    def cell(row: list[Any], role: str) -> Any:
        return row[where[role]] if 0 <= where[role] < len(row) else None
    body = [(n, r) for n, r in enumerate(rows[top + 1:], top + 2) if not all(_blank(v) for v in r)]
    unsaved: set[tuple[int, str]] = set()
    if formulas:  # a formula with no saved result looks empty, and so does a whole row of them
        written = formulas()
        known = {n for n, _ in body}
        for n, row in enumerate(written[top + 1:], top + 2):
            for role in ("date", "amount"):
                if str(cell(row, role) or "").startswith("=") and _blank(cell(rows[n - 1], role) if n <= len(rows) else None):
                    unsaved.add((n, role))
                    if n not in known:
                        known.add(n)
                        body.append((n, []))
        body.sort(key=lambda b: b[0])
    american = month_first(cell(r, "date") for _, r in body)
    symbols = set()
    for n, row in body:
        when, amount = cell(row, "date"), cell(row, "amount")
        day, number = day_of(when, bool(american)), amount_of(amount)
        if (n, "date") in unsaved or (n, "amount") in unsaved:
            table.skipped.append((n, "a formula with no saved result"))
        elif _blank(when) or _blank(amount):
            table.skipped.append((n, "no date" if _blank(when) else "no amount"))
        elif day is None or number is None:
            table.skipped.append((n, "a date I can't read" if day is None else "an amount I can't read"))
        else:
            symbols |= set(re.findall(r"[$€£¥₹₩]|\b[A-Z]{3}\b", amount)) if isinstance(amount, str) else set()
            table.rows.append((day, number, *(" ".join(str(v).split()) if not _blank(v := cell(row, r)) else "" for r in ("product", "order"))))
    if american is None:
        table.notes.append("Dates like 03/04 were read as day first.")
    if len(symbols) > 1:
        table.notes.append(f"The amounts use more than one currency ({', '.join(sorted(symbols))}), and I added them up without converting.")


class Sheet:
    """The chosen file and what was last read from it."""

    def __init__(self, config: Config):
        self.config = config
        self.table: Table | None = None
        self.problem = ""
        self._seen: Any = None  # what the table was read from
        self._lock = threading.Lock()

    @property
    def path(self) -> Path | None:
        return Path(self.config.sheet_file) if self.config.sheet_file else None

    def _now(self) -> Any:
        c = self.config
        try:
            stat = Path(c.sheet_file).stat()
            size = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            size = None
        return c.sheet_file, size, c.sheet_tab, c.sheet_date, c.sheet_amount, c.sheet_product, c.sheet_order

    def changed(self) -> bool:
        return bool(self.path) and (self._seen != self._now() or self._seen[1] is None)

    def load(self) -> Table:
        """Read the file again if it changed. After a failure the last good table is still in self.table."""
        with self._lock:
            if not self.path:
                raise SourceProblem("No spreadsheet has been chosen.")
            now, c = self._now(), self.config
            if self.table and now == self._seen and now[1]:
                self.problem = ""
                return self.table
            try:
                table = read(self.path, c.sheet_tab, {"date": c.sheet_date, "amount": c.sheet_amount, "product": c.sheet_product, "order": c.sheet_order})
            except SourceProblem as exc:
                self.problem = str(exc)
                raise
            self.table, self._seen, self.problem = table, now, ""
            return table

    def choose(self, path: str) -> Table:
        """Start using another file, once it has been read successfully."""
        read(Path(path))
        self.setup(sheet_file=path, sheet_tab="", sheet_date="", sheet_amount="", sheet_product="", sheet_order="")
        self.table = None
        return self.load()

    def setup(self, **values: str) -> None:
        for name, value in values.items():
            setattr(self.config, name, value)
        self.config.save()

    def forget(self) -> None:
        """Stop using the file. The file itself is untouched."""
        self.setup(sheet_file="", sheet_tab="", sheet_date="", sheet_amount="", sheet_product="", sheet_order="")
        self.table, self.problem, self._seen = None, "", None

    # Answers
    def current(self, reread: bool = True) -> tuple[Table, str]:
        """The table, and a warning if it is older than the file. Without reread, whatever was read last is used."""
        try:
            table, warning = self.table if self.table and not reread else self.load(), ""
        except SourceProblem as exc:
            if not self.table or not self._seen or self._seen[0] != self.config.sheet_file:
                raise
            table, warning = self.table, f"{exc} These figures are from the last time I could."
        if not table.ready:
            raise SourceProblem("I can't tell which columns hold the date and the amount. Choose them on the Business page.")
        return table, warning

    def footer(self, table: Table, warning: str) -> list[str]:
        lines = [warning] if warning else []
        if table.skipped:
            reasons = Counter(why for _, why in table.skipped)
            numbers = ", ".join(str(n) for n, _ in table.skipped[:6]) + (" and more" if len(table.skipped) > 6 else "")
            lines.append(f"{count(len(table.skipped), 'rows')} could not be read and {'is' if len(table.skipped) == 1 else 'are'} not in any total "
                         f"({'row' if len(table.skipped) == 1 else 'rows'} {numbers}): {', '.join(f'{n} with {why}' for why, n in reasons.most_common())}.")
        lines += table.notes
        where = f", sheet “{table.tab}”" if len(table.tabs) > 1 else ""
        lines.append(f"From “{table.columns['date']}” and “{table.columns['amount']}” in {self.path.name if self.path else 'the file'}{where}, "
                     f"last changed {friendly(table.changed)}.")
        return lines

    def report(self, period: Period, reread: bool = True) -> str:
        table, warning = self.current(reread)
        rows = [r for r in table.rows if period.start <= r[0] <= period.end]
        old = [r for r in table.rows if period.before[0] <= r[0] <= period.before[1]]
        orders = {r[3] for r in rows if r[3]}
        lines = [period.note] if period.note else []
        first = f"Sales for {period.label} ({span(period.start, period.end)}): "
        if rows:
            total, was = sum(r[1] for r in rows), sum(r[1] for r in old)
            lines.append(f"{first}{total:,.2f} from {count(len(rows), 'rows')}" + (f" and {count(len(orders), 'orders')}." if orders else "."))
            if old:
                lines.append(f"That is {against(total, was, f'{was:,.2f}')} for {span(*period.before)}, which had {count(len(old), 'rows')}.")
            else:
                lines.append(f"There is nothing for {span(*period.before)} to compare it with.")
        else:
            latest = max((r[0] for r in table.rows), default=None)
            lines.append(f"{first}no rows." + (f" The latest one is from {span(latest, latest)}." if latest else ""))
        return "\n".join([*lines, "", *self.footer(table, warning)])

    def top(self, period: Period, reread: bool = True) -> str:
        table, warning = self.current(reread)
        if not table.columns["product"]:
            raise SourceProblem("I don't know which column holds the product. Choose it on the Business page.")
        totals: dict[str, list[float]] = {}
        for day, amount, product, _ in table.rows:
            if period.start <= day <= period.end:
                entry = totals.setdefault(product or "(no product given)", [0, 0])
                entry[0], entry[1] = entry[0] + amount, entry[1] + 1
        best = sorted(totals.items(), key=lambda t: -t[1][0])
        lines = [period.note] if period.note else []
        if not best:
            lines.append(f"No sales in {period.label} ({span(period.start, period.end)}).")
        else:
            lines.append(f"Top products for {period.label} ({span(period.start, period.end)}):")
            lines += [f"- {name}: {total:,.2f} from {count(n, 'rows')}" for name, (total, n) in best[:5]]
            if len(best) > 5:
                lines.append(f"- {len(best) - 5} more: {sum(t for _, (t, _) in best[5:]):,.2f}")
        return "\n".join([*lines, "", *self.footer(table, warning)])

    def details(self) -> str:
        table, warning = self.current()
        days = [r[0] for r in table.rows]
        return "\n".join([f"I can read {count(len(days), 'rows')}" + (f", from {span(min(days), max(days))}." if days else "."), *self.footer(table, warning)])
