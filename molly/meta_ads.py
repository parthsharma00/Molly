"""Meta Ads: reading results, working out what they mean, and the few changes the user can approve.

All figures are worked out here, never by the language model. Rows are one ad on one day, kept in
<data dir>/business/ads.json. The access token is only ever in Windows Credential Manager.
API: https://developers.facebook.com/docs/marketing-api/insights (checked December 2026).
"""
from __future__ import annotations

import csv
import http.client
import io
import json
import math
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Iterator

from . import secrets
from .checks import Item, SourceProblem
from .config import Config, data_dir
from .sheet import Period, against, count, span
from .store import iso, now_iso
from .tools import ToolError, _find

API = "https://graph.facebook.com/v27.0"
SECRET = "meta_ads"
KEEP_DAYS = 90
REFRESH_DAYS = 28  # Meta can still correct a day's figures for this long
SETTLES = 7  # a sale counts for its ad up to this many days after the click
MIN_RESULTS = 30  # in a period, before its cost per result means much
MIN_EXPECTED = 10  # results an ad's spend should have brought before it is judged
# How budgets are counted, from https://developers.facebook.com/docs/marketing-api/currencies/
WHOLE = set("CLP COP CRC HUF ISK IDR JPY KRW PYG TWD VND".split())
HUNDREDTHS = set("""DZD ARS AUD BHD BDT BOB BGN BRL GBP CAD CNY HRK CZK DKK EGP EUR GTQ HNL HKD INR ILS JOD KES LVL LTL MOP MYR MXN NZD NIO
    NGN NOK PKR PEN PHP PLN QAR RON RUB SAR RSD SGD SKK ZAR SEK CHF THB TRY AED UAH USD UYU VEF VES""".split())
RESULT_NAMES = [("purchase", "purchases"), ("messaging_conversation_started", "conversations started"), ("landing_page_view", "landing page views"),
                ("link_click", "link clicks"), ("add_to_cart", "adds to cart"), ("lead", "leads"), ("registration", "registrations"),
                ("post_engagement", "post engagements"), ("app_install", "app installs"), ("thruplay", "video plays"), ("video_view", "video views"), ("reach", "people reached")]


# Talking to Meta
class Unsure(SourceProblem):
    """No clear answer came back, so a change may or may not have been made."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any) -> None:  # the token must never follow one to another address
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _problem(error: dict[str, Any], token: str) -> SourceProblem:
    code, sub = error.get("code"), error.get("error_subcode")
    number = code if isinstance(code, int) else 0
    if number in (190, 102):
        return SourceProblem("Meta no longer accepts the access token. It has expired or been withdrawn, so make a new one and connect again on the Business page.")
    if number in (3, 10) or 200 <= number <= 299:
        return SourceProblem("The access token isn't allowed to do that. Reading needs the ads_read permission, changes need ads_management, "
                             "and its owner needs access to this ad account.")
    if sub == 1885172:
        return SourceProblem("Meta only allows a limited number of spending changes a day, and this account has reached it.")
    if sub == 1487632:
        return SourceProblem("Meta has blocked budget changes on this ad set for an hour, because it was changed too often.")
    if number in (4, 17, 341, 613) or 80000 <= number <= 80014:
        return SourceProblem("Meta is limiting how often I can ask. Try again later.")
    if number == 2635:
        return SourceProblem("Meta has retired the version of its service that I use, so Molly needs an update.")
    if number == 100 and sub == 33:
        return SourceProblem("Meta can't find that, or the access token can't see it. Check the ad account number and who has access to it.")
    if number in (1, 2):
        return Unsure("Meta has a temporary problem.")
    text = " ".join(str(error.get("error_user_msg") or error.get("message") or "no reason given").split()).replace(token, "[token]")
    return SourceProblem(f"Meta refused: {text[:300]}")


def call(token: str, path: str, params: dict[str, Any] | None = None, send: dict[str, Any] | None = None) -> dict[str, Any]:
    """One request, never repeated. With send it makes a change. Errors never carry the token."""
    url = f"{API}/{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
    try:
        request = urllib.request.Request(url, data=urllib.parse.urlencode(send).encode() if send else None,
                                         headers={"Authorization": f"Bearer {token}", "User-Agent": "Molly"})
        with _opener.open(request, timeout=30) as reply:
            answer = json.loads(reply.read())
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read())["error"]
            problem = _problem(error, token) if isinstance(error, dict) else Unsure("Meta gave an answer I don't understand.")
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            problem = Unsure("Meta gave an answer I don't understand.")
        raise problem from None
    except (OSError, ValueError, http.client.HTTPException):
        raise Unsure("I couldn't reach Meta. Check the internet connection.") from None
    if not isinstance(answer, dict):
        raise Unsure("Meta gave an answer I don't understand.")
    if isinstance(answer.get("error"), dict):
        raise _problem(answer["error"], token)
    return answer


def pages(token: str, path: str, params: dict[str, Any], check: Callable[[], None] = lambda: None) -> Iterator[dict[str, Any]]:
    after = None
    for _ in range(300):
        check()
        answer = call(token, path, {**params, **({"after": after} if after else {})})
        yield from answer.get("data") or []
        paging = answer.get("paging") or {}
        last, after = after, (paging.get("cursors") or {}).get("after")
        if not paging.get("next"):  # its address holds the token, so only the cursor is used
            return
        if not after or after == last:
            break
    raise SourceProblem("Meta sent more pages than I can follow, so I stopped.")


# Rows
def _number(value: Any) -> float:
    try:
        number = float(str(value).replace(",", ""))
        return number if math.isfinite(number) else 0.0
    except ValueError:
        return 0.0


def result_name(kind: str) -> str:
    """The plain name of a result type such as actions:offsite_conversion.fb_pixel_purchase."""
    for part, name in RESULT_NAMES:
        if part in kind.lower():
            return name
    return re.sub(r"[_.]+", " ", kind.split(":")[-1].split(".")[-1]).strip().lower() or "results"


def _one(name: str) -> str:
    return {"people reached": "person reached", "adds to cart": "add to cart", "conversations started": "conversation started"}.get(name, name.removesuffix("s"))


def from_api(row: dict[str, Any]) -> dict[str, Any]:
    result = next(iter(row.get("results") or []), {})
    values = {a.get("action_type"): _number(a.get("value")) for a in row.get("action_values") or []}
    return {
        "day": row["date_start"], "ad_id": row.get("ad_id", ""), "ad": row.get("ad_name", ""), "adset": row.get("adset_name", ""),
        "campaign_id": row.get("campaign_id", ""), "campaign": row.get("campaign_name", ""), "spend": _number(row.get("spend", 0)),
        "impressions": _number(row.get("impressions", 0)), "clicks": _number(row.get("clicks", 0)),
        "type": result_name(result["indicator"]) if result.get("indicator") else "", "results": _number(next(iter(result.get("values") or []), {}).get("value", 0)),
        # These overlap, so only the widest is used
        "value": next((values[k] for k in ("omni_purchase", "purchase", "offsite_conversion.fb_pixel_purchase") if k in values), 0.0)}


def fill_types(rows: list[dict[str, Any]]) -> None:
    """A day with no results may not say what they would have been. The ad's other days do, or else its campaign's."""
    for level in ("ad_id", "campaign_id"):
        known: dict[str, set[str]] = {}
        for r in rows:
            if r["type"]:
                known.setdefault(r[level], set()).add(r["type"])
        for r in rows:
            if not r["type"] and len(known.get(r[level], ())) == 1:
                r["type"] = next(iter(known[r[level]]))


COLUMNS = {  # field -> headings in an Ads Manager export, best first
    "day": ("day", "reporting starts"), "ends": ("reporting ends",), "ad": ("ad name",), "adset": ("ad set name",), "campaign": ("campaign name",),
    "ad_id": ("ad id",), "campaign_id": ("campaign id",), "impressions": ("impressions",), "clicks": ("clicks (all)", "link clicks", "clicks"),
    "results": ("results",), "type": ("result indicator", "result type"),
    "value": ("purchases conversion value", "purchase conversion value", "website purchases conversion value")}


def read_export(path: Path) -> dict[str, Any]:
    """The rows of an Ads Manager CSV export. Raises SourceProblem, naming any missing columns."""
    try:
        with open(path, "rb") as file:
            raw = file.read(50_000_001)
        saved = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
    except OSError:
        raise SourceProblem(f"I can't open {path.name}.") from None
    if len(raw) > 50_000_000:
        raise SourceProblem(f"{path.name} is too large for me to read.")
    try:
        text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
        lines = list(csv.reader(io.StringIO(text, newline="")))
    except (UnicodeDecodeError, csv.Error):
        raise SourceProblem(f"{path.name} isn't a CSV file I can read. In Ads Manager, choose CSV when you export.") from None
    head = [h.strip().lower() for h in lines[0]] if lines else []
    at = {name: next((head.index(h) for h in options if h in head), -1) for name, options in COLUMNS.items()}
    at["spend"] = next((i for i, h in enumerate(head) if h.startswith("amount spent")), -1)
    missing = [label for key, label in (("day", "Day"), ("spend", "Amount spent"), ("impressions", "Impressions"), ("clicks", "Clicks (all)")) if at[key] < 0]
    if at["ad"] < 0 and at["campaign"] < 0:
        missing.append("Ad name or Campaign name")
    if missing:
        raise SourceProblem(f"{path.name} doesn't have these columns: {', '.join(missing)}. Add them in Ads Manager under Columns, and choose Breakdown, "
                            "By time, Day. The headings need to be in English.")
    currency = re.search(r"\(([a-z]{3})\)", head[at["spend"]])
    rows, unread = [], 0
    for line in lines[1:]:
        cell = lambda name: line[at[name]].strip() if 0 <= at[name] < len(line) else ""  # noqa: E731,B023
        if not cell("ad") and not cell("campaign"):  # blank lines and the total
            continue
        if "day" not in head and cell("ends") and cell("day") != cell("ends"):
            raise SourceProblem(f"{path.name} has one row for several days. In Ads Manager, choose Breakdown, By time, Day, and export it again.")
        try:
            day = date.fromisoformat(cell("day")).isoformat()
        except ValueError:
            unread += 1
            continue
        campaign, ad = cell("campaign"), cell("ad") or cell("campaign")
        rows.append({"day": day, "ad_id": cell("ad_id") or "|".join((campaign, cell("adset"), ad)), "ad": ad, "adset": cell("adset"),
                     "campaign_id": cell("campaign_id") or campaign, "campaign": campaign, **{k: _number(cell(k)) for k in ("spend", "impressions", "clicks", "results", "value")},
                     "type": result_name(cell("type")) if cell("type") else "results" if cell("results") else ""})
    if not rows:
        raise SourceProblem(f"{path.name} has no rows I can read." + (" Its dates should look like 2026-12-24." if unread else ""))
    fill_types(rows)
    days = [r["day"] for r in rows]
    return {"origin": "csv", "file": path.name, "unread": unread, "currency": currency[1].upper() if currency else "", "clicks": head[at["clicks"]],
            "rows": rows, "from": min(days), "to": max(days), "asof": max(saved.date().isoformat(), max(days)), "saved": iso(saved), "fetched": now_iso()}


# Sums
@dataclass
class Totals:
    spend: float = 0
    impressions: float = 0
    clicks: float = 0
    value: float = 0
    types: dict[str, list[float]] = field(default_factory=dict)  # result type -> [spend, results]

    @classmethod
    def of(cls, rows: list[dict[str, Any]]) -> "Totals":
        t = cls()
        for r in rows:
            for name in ("spend", "impressions", "clicks", "value"):
                setattr(t, name, getattr(t, name) + r[name])
            if r["type"]:
                pair = t.types.setdefault(r["type"], [0, 0])
                pair[0], pair[1] = pair[0] + r["spend"], pair[1] + r["results"]
        return t

    @property
    def ctr(self) -> float | None:
        return self.clicks / self.impressions * 100 if self.impressions else None


def differs(hits: float, tries: float, other_hits: float, other_tries: float, sure: float = 2.0) -> bool:
    """Whether two rates differ by more than chance would explain (about 95% sure at 2, 99.7% at 3)."""
    n, tried = hits + other_hits, tries + other_tries
    if not n or tries <= 0 or other_tries <= 0:
        return False
    p = tries / tried
    return abs(hits - n * p) >= sure * math.sqrt(n * p * (1 - p))


@dataclass
class Report:
    title: str
    figures: list[tuple[str, str, str]]  # name, now, compared with before
    notes: list[str]

    def text(self) -> str:
        return "\n".join([self.title, *(f"- {n}: {now}{f', {was}' if was else ''}" for n, now, was in self.figures), "", *self.notes]).strip()


# Budgets
def offset(currency: str) -> int:
    if currency in WHOLE or currency in HUNDREDTHS:
        return 1 if currency in WHOLE else 100
    raise ToolError(f"I don't know how Meta counts budgets in {currency or 'this currency'}, so I won't change them.")


def new_budget(text: str, now: int, currency: str) -> int:
    """The wanted daily budget in the currency's smallest unit. text is "50", "SGD 50", "+20%" or "-10"."""
    per = offset(currency)
    cleaned = re.sub(r"\b(?:a|per|each) day\b|\bdaily\b|\s", "", text, flags=re.I).upper()
    m = re.fullmatch(r"([+-]?)([A-Z]{3}|[A-Z]{0,2}\$|[€£¥₹₩])?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(%|[A-Z]{3})?", cleaned)
    if not m:
        raise ToolError(f"I can't read “{text}” as a budget. Say an amount such as 50, or a change such as +20%.")
    for code in (m[2], m[5]):
        if code and code.isalpha() and code != currency:
            raise ToolError(f"This ad account uses {currency}, not {code}. Say the amount in {currency}.")
    amount = Decimal(m[3].replace(",", "") + (m[4] or ""))
    if m[5] == "%":
        if not m[1]:
            raise ToolError("Say whether to raise or lower it, for example +20% or -20%.")
        wanted = now + (now * amount / 100 * (1 if m[1] == "+" else -1)).quantize(Decimal(1), ROUND_HALF_UP)
    else:
        units = amount * per
        if units != units.to_integral_value():
            raise ToolError(f"{currency} budgets can't have that many decimal places.")
        wanted = now + units * (1 if m[1] == "+" else -1) if m[1] else units
    if wanted <= 0:
        raise ToolError("A daily budget has to be more than nothing. To stop the spending, ask me to pause it.")
    return int(wanted)


NODE = "id,name,status,effective_status,daily_budget,lifetime_budget"


class Ads:
    """The connected ad account, or the export the user picked, and every answer about it."""

    def __init__(self, config: Config, folder: Callable[[], Path] = lambda: data_dir() / "business"):
        self.config, self._folder = config, folder
        self._lock = threading.RLock()
        self._data: dict[str, Any] | None = None

    # What is stored
    @property
    def data(self) -> dict[str, Any]:
        with self._lock:
            if self._data is None:
                try:
                    self._data = json.loads((self._folder() / "ads.json").read_text(encoding="utf-8"))
                    if not isinstance(self._data, dict):
                        self._data = {}
                except (OSError, ValueError):
                    self._data = {}
            return self._data

    def _save(self, data: dict[str, Any]) -> None:
        with self._lock:
            folder = self._folder()
            folder.mkdir(parents=True, exist_ok=True)
            tmp = folder / "ads.tmp"
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(folder / "ads.json")
            self._data = data

    @property
    def connected(self) -> bool:
        return bool(self.config.meta_account)

    @property
    def token(self) -> str:
        token = secrets.load(SECRET) if self.connected else None
        if not token:
            raise SourceProblem("The access token is missing. Connect Meta Ads again on the Business page.")
        return token

    def connect(self, token: str, account: str) -> str:
        """Try the details, and keep them only if Meta accepts them. Returns the account's name."""
        token, account = token.strip(), re.sub(r"^act[_=]", "", account.strip())
        if not re.fullmatch(r"\d{5,25}", account):
            raise SourceProblem("The ad account number should be digits only. It is in Ads Manager's address, after act=.")
        if not re.fullmatch(r"[!-~]{20,}", token):
            raise SourceProblem("That doesn't look like a complete access token. Copy it again.")
        info = self._account(token, account)
        try:
            secrets.save(SECRET, token)
        except (OSError, ValueError):
            raise SourceProblem("Windows could not store the access token safely, so nothing was connected.") from None
        with self._lock:
            if self.data.get("account") != account:
                self._save({})
            self.config.meta_account, self.config.meta_changes = account, False
            self.config.save()
        return info["name"]

    def disconnect(self) -> None:
        """Remove the token and everything that was fetched or imported."""
        if self.connected:
            secrets.delete(SECRET)
        with self._lock:
            self.config.meta_account, self.config.meta_changes = "", False
            self.config.save()
            self._data = {}
            for name in ("ads.json", "ads.tmp"):
                (self._folder() / name).unlink(missing_ok=True)

    def import_csv(self, path: str) -> str:
        if self.connected:
            raise SourceProblem("Meta Ads is connected directly, so an export isn't needed. Disconnect it first to use one.")
        data = read_export(Path(path))
        self._save(data)
        return f"Read {count(len(data['rows']), 'rows')}, {span(self._day('from'), self._day('to'))}." + (
            f" {count(data['unread'], 'rows')} had a date I couldn't read." if data["unread"] else "")

    def _account(self, token: str, account: str) -> dict[str, Any]:
        info = call(token, f"act_{account}", {"fields": "name,currency,timezone_offset_hours_utc"})
        return {"account": account, "name": str(info.get("name") or account), "currency": str(info.get("currency") or ""),
                "offset": _number(info.get("timezone_offset_hours_utc", 0))}

    def fetch(self, check: Callable[[], None] = lambda: None) -> None:
        """Bring the stored rows up to date."""
        token, account = self.token, self.config.meta_account
        info, old = self._account(token, account), self.data
        today = (datetime.now(timezone.utc) + timedelta(hours=info["offset"])).date()  # days are in the account's own time zone
        first = today - timedelta(days=KEEP_DAYS)
        same = old.get("origin") == "api" and old.get("account") == account and old.get("currency") == info["currency"]
        since = max(first, date.fromisoformat(old["to"]) - timedelta(days=REFRESH_DAYS)) if same else first
        rows = [r for r in old["rows"] if first.isoformat() <= r["day"] < since.isoformat()] if same else []
        path, start = f"act_{account}/insights", since
        while start <= today:  # in parts, because Meta refuses very large answers
            end = min(start + timedelta(days=29), today)
            rows += map(from_api, pages(token, path, {
                "level": "ad", "time_increment": 1, "time_range": json.dumps({"since": start.isoformat(), "until": end.isoformat()}),
                "use_unified_attribution_setting": "true", "limit": 500,
                "fields": "campaign_id,campaign_name,adset_name,ad_id,ad_name,spend,impressions,clicks,results,action_values"}, check))
            start = end + timedelta(days=1)
        fill_types(rows)
        # Frequency can't be added up from days, so it is asked for by week
        weeks = [{"ad_id": w.get("ad_id", ""), "start": w["date_start"], "frequency": _number(w.get("frequency", 0))} for w in pages(token, path, {
            "level": "ad", "time_increment": 7, "limit": 500, "fields": "ad_id,frequency",
            "time_range": json.dumps({"since": (today - timedelta(days=14)).isoformat(), "until": (today - timedelta(days=1)).isoformat()})}, check)]
        trouble = [{"id": a["id"], "ad": a.get("name", ""), "status": a["effective_status"]} for a in pages(
            token, f"act_{account}/ads", {"fields": "id,name,effective_status", "limit": 200}, check) if a.get("effective_status") in ("DISAPPROVED", "WITH_ISSUES")]
        check()
        with self._lock:
            if self.config.meta_account == account:  # it may have been disconnected meanwhile
                self._save({**info, "origin": "api", "clicks": "clicks (all)", "rows": rows, "weeks": weeks, "trouble": trouble, "from": first.isoformat(),
                            "to": today.isoformat(), "asof": today.isoformat(), "fetched": now_iso()})

    # Dates
    def _day(self, name: str) -> date:
        return date.fromisoformat(self.data[name])

    def today(self) -> date:
        """Today where the ad account is."""
        return (datetime.now(timezone.utc) + timedelta(hours=self.data["offset"])).date() if "offset" in self.data else date.today()

    def newest(self) -> date:
        """The last finished day there are figures for."""
        return min(self.today() - timedelta(days=1), self._day("to"))

    def rows(self, start: date, end: date) -> list[dict[str, Any]]:
        return [r for r in self.data.get("rows", ()) if start.isoformat() <= r["day"] <= end.isoformat()]

    def money(self, amount: float) -> str:
        currency = self.data.get("currency", "")
        return f"{currency} {amount:,.{0 if currency in WHOLE else 2}f}".strip()

    # Answers
    def report(self, period: Period) -> Report:
        now, old = Totals.of(self.rows(period.start, period.end)), Totals.of(self.rows(*period.before))
        first, last, settled = self._day("from"), self._day("to"), self._day("asof") - timedelta(days=SETTLES + 1)
        whole = period.start >= first and period.end <= last
        compare = whole and period.before[0] >= first
        report = Report(f"Your ads for {period.label} ({span(period.start, period.end)})" + (f", against {span(*period.before)}:" if compare else ":"), [], [])
        if period.note:
            report.notes.append(period.note)

        def add(name: str, show: Callable[[float], str], value: float | None, was: float | None) -> None:
            if value is not None:
                report.figures.append((name, show(value), against(value, was, show(was)) if compare and was is not None else ""))
        plain = lambda n: f"{n:,.0f}"  # noqa: E731
        per = lambda total, n: total / n if n else None  # noqa: E731
        if not now.spend and not now.impressions:
            report.figures.append(("Spend", "nothing in this period", f"{self.money(old.spend)} before" if compare and old.spend else ""))
        else:
            link = self.data.get("clicks") == "link clicks"
            add("Spend", self.money, now.spend, old.spend)
            add("Impressions", plain, now.impressions, old.impressions)
            add("Link clicks" if link else "Clicks", plain, now.clicks, old.clicks)
            add("Click rate (CTR)", lambda n: f"{n:.2f}%", now.ctr, old.ctr)
            add("Cost per click (CPC)", self.money, per(now.spend, now.clicks), per(old.spend, old.clicks))
            add("Cost per 1,000 impressions (CPM)", self.money, per(now.spend * 1000, now.impressions), per(old.spend * 1000, old.impressions))
            for kind, (spend, results) in sorted(now.types.items(), key=lambda t: -t[1][0]):
                was = old.types.get(kind, [0, 0])
                add(kind.capitalize(), plain, results, was[1])
                add(f"Cost per {_one(kind)}", self.money, per(spend, results), per(*was))
            if not now.types:
                report.notes.append("There is no figure for results in this period.")
            if now.value:
                add("Return on ad spend (ROAS)", lambda n: f"{n:.2f}", per(now.value, now.spend), per(old.value, old.spend) if old.value else None)
        if not whole:
            report.notes.append(f"I only have figures from {span(first, last)}, so part of this period is missing and I haven't compared it.")
        elif not compare:
            report.notes.append(f"My figures start on {span(first, first)}, so I can't compare this with the period before.")
        if period.end >= self._day("asof"):
            report.notes.append("The last day isn't finished yet.")
        if now.types and period.end > settled:
            late = span(max(period.start, settled + timedelta(days=1)), period.end)
            report.notes.append(f"Results for {late} are still incomplete. They can arrive up to {SETTLES} days after a click, so results may rise and cost per result may fall.")
        for kind, (spend, results) in now.types.items():
            was = old.types.get(kind, [0, 0])
            fewest = min(results, was[1]) if compare else results
            if fewest < MIN_RESULTS:
                report.notes.append(f"{'Only ' if fewest else ''}{count(fewest, kind) if fewest else 'No ' + kind} in {'one of the periods' if compare else 'this period'} "
                                    "is too few to judge by, so I'm not recommending anything from it.")
            elif compare and period.end <= settled:
                report.notes.append(f"The change in cost per {_one(kind)} is " + (
                    "more than chance would explain." if differs(results, spend, was[1], was[0]) else "small enough to be chance, so I wouldn't act on it."))
        return report

    def _groups(self, rows: list[dict[str, Any]], key: str) -> dict[str, list[dict[str, Any]]]:
        found: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            found.setdefault(r[key], []).append(r)
        return found

    def review(self) -> Report:
        """Best and weakest ads by cost per result, and ads people are tiring of."""
        end = min(self._day("asof") - timedelta(days=SETTLES + 1), self._day("to"))
        start = max(end - timedelta(days=27), self._day("from"))
        report = Report(f"Ad review for {span(start, end)}:" if start <= end else "Ad review:", [], [])
        rows = self.rows(start, end)
        ads = {id: (r[-1], Totals.of(r)) for id, r in self._groups(rows, "ad_id").items()}
        for kind, (spend, results) in sorted(Totals.of(rows).types.items(), key=lambda t: -t[1][0]):
            if not results or not spend:
                continue
            judged = []
            for row, totals in ads.values():
                s, n = totals.types.get(kind, (0, 0))
                if s * results / spend >= MIN_EXPECTED:
                    judged.append((n / s, s, n, f"“{row['ad']}”" + (f" in {row['campaign']}" if row["campaign"] and row["campaign"] != row["ad"] else "")))
            if len(judged) < 2:
                report.notes.append(f"Fewer than two ads have enough {kind} to compare, so I'm not picking a best or weakest one.")
                continue
            judged.sort(reverse=True)
            for word, (rate, s, n, name) in (("Best", judged[0]), ("Weakest", judged[-1])):
                clear = differs(n, s, results - n, spend - s) and (rate > results / spend) == (word == "Best")
                each = f"{self.money(s / n)} per {_one(kind)}" if n else f"no {kind}"
                usual = self.money((spend - s) / (results - n)) if results > n else "no results"
                report.figures.append((f"{word} for {kind}", f"{name}: {each}, from {self.money(s)} and {count(n, kind)}",
                                       "clearly " + ("better" if word == "Best" else "worse") + f" than the others ({usual})" if clear else "but the difference could be chance"))
                if clear:
                    report.notes.append(f"Suggestion: consider {'giving more of the budget to' if word == 'Best' else 'pausing or replacing'} {name}. "
                                        f"It costs {each}, against {usual} for the others.")
        enough = bool(report.notes)
        tired = self._tired()
        report.notes += tired
        if self.data.get("origin") == "csv":
            report.notes.append("I can't check whether people are tiring of an ad from an export, because frequency can't be added up from days.")
        elif not tired:
            report.notes.append("No ad shows signs of people tiring of it.")
        if not report.figures and not enough:
            report.notes.insert(0, "There aren't enough finished results to compare ads yet.")
        report.notes.append(f"The last {SETTLES} days are left out of the cost per result, because their results are still arriving.")
        return report

    def _tired(self) -> list[str]:
        """Shown more often to the same people, and clicked less, over two full weeks."""
        weeks, found = self._groups(self.data.get("weeks", []), "ad_id"), []
        starts = sorted({w["start"] for w in self.data.get("weeks", [])})
        for id, pair in weeks.items():
            frequency = {w["start"]: w["frequency"] for w in pair}
            if len(starts) != 2 or len(frequency) != 2:
                continue
            days = [date.fromisoformat(s) for s in starts]
            rows = [[r for r in self.rows(d, d + timedelta(days=6)) if r["ad_id"] == id] for d in days]
            old, new = Totals.of(rows[0]), Totals.of(rows[1])
            before, after = (frequency[s] for s in starts)
            if min(old.impressions, new.impressions) >= 1000 and after >= 2 and after >= before * 1.2 and new.ctr <= (old.ctr or 0) * 0.8 \
                    and differs(new.clicks, new.impressions, old.clicks, old.impressions):
                found.append(f"Suggestion: consider a fresh version of “{rows[1][-1]['ad']}”. In a week people went from seeing it {before:.1f} to {after:.1f} times each, "
                             f"and its click rate fell from {old.ctr:.2f}% to {new.ctr:.2f}%.")
        return found

    def items(self) -> list[Item]:
        """For the scheduled check: ads with a problem, and figures well outside the usual."""
        items = [Item(t["id"], "ad", f"The ad “{t['ad']}” was rejected by Meta" if t["status"] == "DISAPPROVED" else f"Meta reports a problem with the ad “{t['ad']}”",
                      "Open Ads Manager to see why.", link=f"https://adsmanager.facebook.com/adsmanager/manage/ads?act={self.config.meta_account}")
                 for t in self.data.get("trouble", [])]
        asof, day = self._day("asof"), timedelta(days=1)
        recent, settled = self.rows(asof - 3 * day, asof - day), self.rows(asof - 35 * day, asof - 8 * day)
        usual = self._groups(settled, "campaign_id")
        for id, rows in self._groups(recent, "campaign_id").items():
            for kind, (spend, results) in Totals.of(rows).types.items():
                s, n = Totals.of(usual.get(id, [])).types.get(kind, (0, 0))
                if not results and n >= MIN_EXPECTED and spend * n / s >= 8:  # chance alone would do this less than once in 1,000
                    items.append(Item(f"none:{id}:{kind}", "alert", f"“{rows[-1]['campaign']}” is spending without results",
                                      f"{self.money(spend)} since {span(asof - 3 * day, asof - 3 * day)} and no {kind}. It usually gets one for {self.money(s / n)}."))
        spent = [sum(r["spend"] for r in self.rows(d, d)) for d in (asof - n * day for n in range(1, 16))]
        active = [s for s in spent[1:] if s]
        if len(active) >= 7 and spent[0] >= 2 * max(active):
            items.append(Item("spend", "alert", "Ad spending jumped yesterday", f"{self.money(spent[0])}, when the most in the two weeks before was {self.money(max(active))}."))
        now, old = (Totals.of(self.rows(asof - a * day, asof - b * day)).types for a, b in ((14, 8), (21, 15)))
        for kind, (spend, results) in now.items():
            s, n = old.get(kind, (0, 0))
            if min(results, n) >= MIN_RESULTS and differs(results, spend, n, s, 3) and not 0.75 < (spend / results) / (s / n) < 1.33:
                items.append(Item(f"cost:{kind}", "alert", f"Cost per {_one(kind)} is {'up' if spend / results > s / n else 'down'}",
                                  f"{self.money(spend / results)} for {span(asof - 14 * day, asof - 8 * day)}, {against(spend / results, s / n, self.money(s / n))} the week before. Both weeks have at least {MIN_RESULTS} {kind}."))
        return items

    # Changes. Every one of these goes through an approval first.
    def allow_changes(self, on: bool) -> None:
        if on:
            granted = {p.get("permission") for p in call(self.token, "me/permissions").get("data") or [] if p.get("status") == "granted"}
            if "ads_management" not in granted:
                raise SourceProblem("The access token can only read. To let Molly ask for changes, make a token that also has ads_management and connect again.")
        self.config.meta_changes = on
        self.config.save()

    def _may_change(self) -> str:
        if not self.connected:
            raise ToolError("I can only change ads when Meta Ads is connected with an access token.")
        if not self.config.meta_changes:
            raise ToolError("Changing ad spending is turned off, so nothing was changed. You can turn on “Let Molly ask to change ad spending” on the Business page.")
        return self.token

    def _target(self, token: str, name: str, budget: bool = False) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """The one campaign or ad set called name, as it is right now, and all of them."""
        account, rows = f"act_{self.config.meta_account}", []
        for kind, edge, more in (("campaign", "campaigns", ""), ("ad set", "adsets", ",campaign{id,name}")):
            rows += [{**r, "kind": kind} for r in pages(token, f"{account}/{edge}", {"fields": NODE + more, "limit": 200})]
        wanted = re.sub(r"^(?:the|my|our)\s+", "", name.strip(" “”\"'."), flags=re.I)
        kinds = {"campaign": "campaign", "ad set": "ad set", "adset": "ad set"}
        said = re.search(r"^(campaign|ad ?set)\s+|\s+(campaign|ad ?set)$", wanted, re.I)
        some = rows
        if said and not any(r["name"].lower() == wanted.lower() for r in rows):
            wanted, some = (wanted[:said.start()] + wanted[said.end():]).strip(), [r for r in rows if r["kind"] == kinds[(said[1] or said[2]).lower()]]
        if budget:  # a campaign and its ad set often share a name, but only one of them has the budget
            own = {r["name"].lower() for r in some if int(r.get("daily_budget") or 0)}
            some = [r for r in some if int(r.get("daily_budget") or 0) or r["name"].lower() not in own]
        names = [r["name"].lower() for r in some]
        for r in some:
            r["key"] = r["name"] if names.count(r["name"].lower()) == 1 else f"{r['name']} ({r['kind']} {r['id']})"
        return _find(some, "key", wanted, "campaign or ad set"), rows

    def _plan(self, tool: str, name: str, amount: str = "") -> tuple[str, str, dict[str, Any]]:
        """(target id, exactly what would change, what to send). The text is what the user approves, so any difference in it later stops the change."""
        token = self._may_change()
        target, rows = self._target(token, name, tool == "set_ad_budget")
        currency = self._account(token, self.config.meta_account)["currency"]
        per = offset(currency)
        show = lambda units: f"{currency} {units / per:,.{0 if per == 1 else 2}f}"  # noqa: E731
        units = lambda r, which="daily_budget": int(r.get(which) or 0)  # noqa: E731
        campaign = next((r for r in rows if r["id"] == (target.get("campaign") or {}).get("id")), None)
        what = f"the {target['kind']} “{target['name']}”" + (f" in {campaign['name']}" if campaign else "") + f" (ID {target['id']})"
        daily = units(target)
        if tool == "set_ad_budget":
            if not daily:
                if units(target, "lifetime_budget"):
                    raise ToolError(f"{target['name']} has a lifetime budget. I only change daily budgets.")
                raise ToolError(f"{target['name']} has no budget of its own. " + (f"It is set on its campaign, {campaign['name']}." if campaign else "It is set on its ad sets."))
            wanted = new_budget(amount, daily, currency)
            if wanted == daily:
                raise ToolError(f"The daily budget of {target['name']} is already {show(daily)}.")
            state = "" if target["status"] == "ACTIVE" else f" It is {target['status'].lower()} now."
            return target["id"], (f"Change the daily budget of {what} from {show(daily)} to {show(wanted)}, "
                                  f"which is {show(abs(wanted - daily))} {'more' if wanted > daily else 'less'} a day.{state}"), {"daily_budget": wanted}
        status, verb = ("PAUSED", "Pause") if tool == "pause_ads" else ("ACTIVE", "Resume")
        if target["status"] == status:
            raise ToolError(f"{target['name']} is already {status.lower()}.")
        if target["status"] not in ("ACTIVE", "PAUSED"):
            raise ToolError(f"{target['name']} is {target['status'].lower()}, so I can't {verb.lower()} it.")
        word = "less" if status == "PAUSED" else "more"
        if daily:
            effect = f"Its daily budget is {show(daily)}, so up to {show(daily)} {word} a day."
        elif units(target, "lifetime_budget"):
            effect = f"It has a lifetime budget of {show(units(target, 'lifetime_budget'))}, so the daily difference depends on its schedule."
        elif campaign:
            effect = f"It shares the budget of its campaign ({show(units(campaign))} a day), so the total may not change." if units(campaign) else "It shares the budget of its campaign, so the total may not change."
        else:
            sets = [r for r in rows if (r.get("campaign") or {}).get("id") == target["id"] and r["status"] == "ACTIVE"]
            effect = f"Its active ad sets have daily budgets of {show(sum(map(units, sets)))} in total, so up to {show(sum(map(units, sets)))} {word} a day."
            if any(units(r, "lifetime_budget") for r in sets):
                effect += " Some also have lifetime budgets."
        if status == "ACTIVE" and campaign and campaign["status"] != "ACTIVE":
            effect += " Its campaign is paused, so it won't run until that is resumed too."
        return target["id"], f"{verb} {what}. It is {target['status'].lower()} now. {effect}", {"status": status}

    def preview(self, tool: str, **args: str) -> str:
        try:
            return self._plan(tool, **args)[1]
        except SourceProblem as exc:
            raise ToolError(str(exc)) from None

    def apply(self, tool: str, approved: str | None, **args: str) -> str:
        """Make one approved change, once. approved is the text the user agreed to."""
        if not approved:
            raise ToolError("That needs your approval first, so nothing was changed.")
        try:
            id, text, send = self._plan(tool, **args)
        except SourceProblem as exc:
            raise ToolError(f"{exc} Nothing was changed.") from None
        if text != approved:
            raise ToolError(f"Nothing was changed, because things are no longer as they were when you were asked. Ask again if you still want it. It would now be: {text}")
        token, unsure = self.token, ""
        try:
            call(token, id, send=send)
        except Unsure as exc:
            unsure = str(exc)
        except SourceProblem as exc:
            raise ToolError(f"{exc} Nothing was changed.") from None
        try:
            now = call(token, id, {"fields": NODE})
        except SourceProblem:
            raise ToolError(f"{unsure or 'Meta accepted the change, but I could not read it back.'} Look in Ads Manager to see whether it was made. I won't try again by myself.") from None
        (name, wanted), = send.items()
        if str(now.get(name)) != str(wanted):
            raise ToolError(f"{unsure} Meta doesn't show the change. Look in Ads Manager before asking again.".strip())
        try:
            currency = self._account(token, self.config.meta_account)["currency"]
            budget = f", with a daily budget of {currency} {Decimal(now['daily_budget']) / offset(currency):,.{0 if currency in WHOLE else 2}f}" if int(now.get("daily_budget") or 0) else ""
        except (SourceProblem, ToolError, InvalidOperation):
            budget = ""
        return f"Done. Meta now shows “{now.get('name')}” as {str(now.get('status')).lower()}{budget}."
