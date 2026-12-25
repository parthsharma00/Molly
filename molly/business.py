"""Business: ads, the sales spreadsheet and the website. Nothing here changes ad spending without approval."""
from __future__ import annotations

import json
import logging
import re
from datetime import date
from typing import Callable

from .checks import Change, Checks, Item, Source, SourceProblem
from .config import Config
from .control import Token
from .integrations import Integration, Planned, State, Status
from .meta_ads import Ads, Totals
from .router import Route, clean
from .sheet import Period, Sheet, last_days, period_of, span
from .store import Store
from .tools import Tool, ToolError
from .when import friendly, parse_when

log = logging.getLogger(__name__)
_PERIOD = r"(?:(?:this|last|past|previous) )?(?:\w+ )?(?:today|yesterday|days?|weeks?|months?|years?)"
_COMPARE = re.compile(rf"compare {_PERIOD} (?:with|to|and|against|vs\.?) (?:the )?{_PERIOD}(?: before)?", re.I)
_MORE = re.compile(r"\b(?:why|because|remind|task|write|draft|should|explain|how (?:do|can|to))\b|\b(?:and|then) (?!last|this|the (?:last|week|month))", re.I)
_ADS = re.compile(r"\b(?:my|our|the) (?:(?:meta|facebook|instagram|best|worst|weakest|strongest|top) )?ads?\b(?! (?:for|copy|text)\b)|\bad (?:spend\w*|performance|results|campaigns?|sets?|account|budget)\b|\b(?:my|our) campaigns?\b"
                  r"|\bmeta ads\b|\b(?:spen[dt]\w*|cost\w*) on ads\b|\b(?:my|our) (?:roas|cpc|cpm|ctr|cost per (?:click|result|purchase|lead))\b", re.I)
_ASK_ADS = re.compile(r"\b(?:how (?:are|were|did|have|is|was)|how'?s|compare|show|report|summary|figures|numbers|results|performance|performing|doing|spen[dt]\w*|cost|roas|cpc|cpm|ctr)\b", re.I)
_REVIEW = re.compile(r"\b(?:best|worst|weakest|strongest|top|which)\b.*\b(?:ads?|creatives?)\b|\b(?:ads?|creatives?) (?:review|fatigue)\b|\breview (?:my |our |the )?(?:meta )?(?:ads?|creatives?)\b"
                     r"|\b(?:ads?|creatives?)\b.*\b(?:tired|tiring|fatigued?|best|worst|weakest)\b", re.I)
_BUDGET = re.compile(r"(?P<verb>set|change|make|put|raise|increase|lower|reduce|decrease|cut) (?:the |my )?(?:daily )?(?:ad )?budget (?:of|for|on) (?P<name>.+?) (?P<how>to|by) (?P<amount>\S+(?: \S+)?(?: (?:a|per) day)?)", re.I)
_SWITCH = re.compile(r"(?P<verb>pause|resume|unpause|restart) (?P<name>.*\b(?:campaign|ad ?set)\b.*)", re.I)
_SALES = re.compile(r"\b(?:my|our) (?:sales|revenue|takings|turnover|orders)\b|\bsales (?:today|yesterday|this|last|report|figures|numbers)\b"
                    r"|\bhow (?:much|many\b.*) (?:did|have) (?:i|we) (?:sell|sold|make|made|take|earn\w*)\b|\bbest[- ]?sell(?:ers?|ing)\b|\btop products?\b", re.I)
_TOP = re.compile(r"\btop\b.*\b(?:products?|items?|sellers?)\b|\bbest[- ]?sell(?:ers?|ing)\b|\b(?:products?|items?) (?:sell|sold|selling)\b", re.I)
_DETAILS = re.compile(r"\b(?:last (?:changed|updated|saved)|up to date|how (?:old|fresh)|(?:rows?|lines?)\b.*\b(?:read|skipped|missing))\b", re.I)
_WHEN = "The period in the user's own words, such as 'yesterday', 'last 7 days', 'this week' or 'last month'. Empty for the last 7 days"


def _plain(run: Callable[..., str]) -> Callable[..., str]:
    """A problem with the source becomes the answer."""
    def tool(source: str, **args: str) -> str:
        try:
            return run(**args)
        except SourceProblem as exc:
            raise ToolError(str(exc)) from None
    return tool


def _asked(text: str) -> str | None:
    """The period to look at. None when a date is given that these reports don't cover, which the model can deal with."""
    if period_of(text, date.today()):
        return text
    return None if parse_when(text) else ""


class MetaAds(Integration):
    id, private = "meta_ads", True
    can = "report on your ads and compare periods"
    connect = "Open the Business page and connect your ad account, or choose an export from Ads Manager."

    def __init__(self, business: "Business"):
        self.business, self.ads, self.store, self.checks = business, business.ads, business.store, business.checks

    def status(self) -> Status:
        if self.ads.data.get("rows") is not None:
            if not self.ads.connected:
                return Status(State.AVAILABLE, "I'm reading an export, so I can't see anything newer or change anything.")
            return Status(State.AVAILABLE, "I can also ask you to approve budget changes and pauses." if self.ads.config.meta_changes else "I can only read them. Changing them is off.")
        if not self.ads.connected:
            return Status(State.NOT_CONFIGURED)
        return Status(State.UNAVAILABLE, self.checks.state("meta_ads")["problem"] or "I'm still reading the first figures.")

    def about(self, text: str) -> bool:
        return bool(_ADS.search(text)) or (bool(re.search(r"\b(?:budget|pause|resume|spend\w*)\b", text, re.I)) and self._names_one(text))

    def _names_one(self, text: str) -> bool:
        """True if text has the name of one of the user's campaigns or ad sets."""
        names = {str(r.get(k) or "").lower() for r in self.ads.data.get("rows") or [] for k in ("campaign", "adset")} - {"set", "ads", "new", "the", "budget", "pause", "campaign", "ad set"}
        return any(len(n) > 2 and re.search(rf"\b{re.escape(n)}\b", text.lower()) for n in names)

    def match(self, text: str, named: bool) -> Route | None:
        if self.status().state is not State.AVAILABLE:
            return None
        t = clean(text)
        if _COMPARE.fullmatch(t):
            return Route("ads_report", {"period": t}) if named or self.business.compares == self.id or \
                self.business.spreadsheet.status().state is not State.AVAILABLE else None
        change = _BUDGET.fullmatch(t) or re.fullmatch(r"(?:pause|resume|unpause|restart) (?P<name>.+)", t, re.I)
        ours = named or (change and self._names_one(change["name"]))
        if not ours and not _ADS.search(t) and not re.search(r"\b(?:campaign|ad ?set)\b", t, re.I) and not (_REVIEW.search(t) and re.search(r"\b(?:my|our)\b.*\bads?\b", t, re.I)):
            return None
        if m := _BUDGET.fullmatch(t):
            down = m["verb"].lower() in ("lower", "reduce", "decrease", "cut")
            return Route("set_ad_budget", {"name": m["name"], "amount": (("-" if down else "+") if m["how"].lower() == "by" else "") + m["amount"]})
        if m := _SWITCH.fullmatch(t) or (ours and change):
            return Route("pause_ads" if m["verb"].lower() == "pause" else "resume_ads", {"name": m["name"]})
        if _MORE.search(t) or len(t.split()) > 16:
            return None
        if _REVIEW.search(t):
            return Route("review_ads")
        if _ASK_ADS.search(t) and (period := _asked(t)) is not None:
            return Route("ads_report", {"period": period})
        return None

    def period(self, text: str = "") -> Period:
        """Without a period, the last 7 days there are figures for."""
        if not text:
            return last_days(7, self.ads.newest())
        if not (found := (period_of(text, self.ads.today()) or period_of(f"last {text}", self.ads.today()))):
            raise ToolError(f"I can't tell which period “{text}” is. Try yesterday, last 7 days, this week or last month.")
        return found

    def fresh(self) -> str:
        data = self.ads.data
        if data.get("origin") == "csv":
            left = f" {data['unread']} rows had a date I couldn't read and are left out." if data["unread"] else ""
            return f"These figures are from {data['file']}, saved {friendly(data['saved'])}. It ends on {span(*[self.ads._day('to')] * 2)}.{left}"
        return self.checks.freshness("meta_ads")

    def _need(self) -> None:
        if not self.ads.data.get("rows"):
            raise ToolError(f"There are no ad figures yet. {self.fresh() if self.ads.data else self.connect}")

    def report(self, period: str = "") -> str:
        self._need()
        self.business.compares = self.id
        return f"{self.ads.report(self.period(period)).text()}\n\n{self.fresh()}"

    def review(self) -> str:
        self._need()
        self.business.compares = self.id
        return f"{self.ads.review().text()}\n\n{self.fresh()}"

    def _change(self, name: str, description: str, params: dict[str, str]) -> Tool:
        def run(source: str, **args: str) -> str:
            rows = self.store.query("SELECT arguments, summary FROM approval WHERE status='running' AND tool=? ORDER BY decided_at DESC", (name,))
            return self.ads.apply(name, next((r["summary"] for r in rows if json.loads(r["arguments"]) == args), None), **args)
        return Tool(name, f"{description} It only asks for the user's approval; nothing changes until they approve.", run, params, tuple(params),
                    needs_approval=True, preview=lambda **args: self.ads.preview(name, **args), direct=True)

    def tools(self) -> list[Tool]:
        which = {"name": "The campaign's or ad set's name, as the user said it"}
        return [
            Tool("ads_report", "Spend, clicks, results and cost of the user's Meta ads for a period, compared with the period before.", _plain(self.report),
                 {"period": _WHEN}, read_only=True, direct=True),
            Tool("review_ads", "The best and weakest of the user's ads, and ads people are tiring of.", _plain(self.review), read_only=True, direct=True),
            self._change("set_ad_budget", "Change the daily budget of a campaign or ad set.",
                         {**which, "amount": "The new daily budget such as '50', or the change such as '+20%' or '-10'. Do not calculate"}),
            self._change("pause_ads", "Pause a campaign or ad set.", which),
            self._change("resume_ads", "Resume a paused campaign or ad set.", which)]


class Spreadsheet(Integration):
    id, private = "spreadsheet", True
    can = "add up sales from your spreadsheet and list the top products"
    connect = "Open the Business page and choose the file."

    def __init__(self, business: "Business"):
        self.business, self.sheet = business, business.sheet

    def status(self) -> Status:
        sheet = self.sheet
        if not sheet.path:
            return Status(State.NOT_CONFIGURED)
        if sheet.table and not sheet.table.ready:
            return Status(State.NOT_CONFIGURED, "I can't tell which columns hold the date and the amount.")
        if sheet.problem and not sheet.table:
            return Status(State.UNAVAILABLE, sheet.problem)
        return Status(State.AVAILABLE, "I only read the file and never change it.")

    def about(self, text: str) -> bool:
        return bool(_SALES.search(text))

    def match(self, text: str, named: bool) -> Route | None:
        if self.status().state is not State.AVAILABLE:
            return None
        t = clean(text)
        if _COMPARE.fullmatch(t):
            return Route("sales_report", {"period": t})
        if (not named and not _SALES.search(t)) or _MORE.search(t) or len(t.split()) > 16:
            return None
        if named and _DETAILS.search(t):
            return Route("spreadsheet_details")
        if (period := _asked(t)) is None:
            return None
        if _TOP.search(t):
            return Route("top_products", {"period": period})
        if _SALES.search(t) or re.search(r"\b(?:sales|sold|sell|total|revenue|orders|compare)\b", t, re.I):
            return Route("sales_report", {"period": period})
        return None

    def period(self, text: str = "") -> Period:
        if not text:
            return last_days(7, date.today())
        if not (found := (period_of(text, date.today(), True) or period_of(f"last {text}", date.today(), True))):
            raise ToolError(f"I can't tell which period “{text}” is. Try yesterday, last 7 days, this week or last month.")
        return found

    def report(self, period: str = "") -> str:
        self.business.compares = self.id
        return self.sheet.report(self.period(period))

    def top(self, period: str = "") -> str:
        self.business.compares = self.id
        return self.sheet.top(self.period(period))

    def tools(self) -> list[Tool]:
        return [Tool("sales_report", "Total sales in the user's spreadsheet for a period, compared with the period before.", _plain(self.report),
                     {"period": _WHEN}, read_only=True, direct=True),
                Tool("top_products", "The products that brought in the most, from the user's spreadsheet.", _plain(self.top), {"period": _WHEN}, read_only=True, direct=True),
                Tool("spreadsheet_details", "When the user's spreadsheet last changed, what it covers and which rows can't be read.", _plain(self.sheet.details),
                     read_only=True, direct=True)]


class Website(Planned):
    def status(self) -> Status:
        return Status(State.NOT_IMPLEMENTED, "I don't know yet which platform your website runs on. Until then, I can read a sales export from it as your spreadsheet.")


class AdsSource(Source):
    id, label, every_min = "meta_ads", "Meta Ads", 180
    watched = ("title",)

    def __init__(self, ads: Ads):
        self.ads = ads

    def ready(self) -> bool:
        return self.ads.connected

    def fetch(self, token: Token) -> list[Item]:
        self.ads.fetch(token.check)
        return self.ads.items() if self.ads.data else []

    def announce(self, changes: list[Change]) -> list[tuple[str, str, str]]:
        return [(c.item["title"], c.item["detail"], c.item["link"]) for c in changes if c.what == "new" or "gone_at" in c.fields]


class SheetSource(Source):
    """Reads the file again soon after it is saved. It has no news of its own."""
    id, label, every_min = "spreadsheet", "Your spreadsheet", 1

    def __init__(self, sheet: Sheet):
        self.sheet = sheet

    def ready(self) -> bool:
        return self.sheet.changed()

    def fetch(self, token: Token) -> list[Item]:
        self.sheet.load()
        return []


class Business:
    def __init__(self, store: Store, config: Config, checks: Checks):
        self.store, self.config, self.checks = store, config, checks
        self.ads, self.sheet = Ads(config), Sheet(config)
        self.compares = "meta_ads"  # what a bare "compare this week with last week" is about: whichever was answered about last
        self.meta_ads, self.spreadsheet = MetaAds(self), Spreadsheet(self)
        checks.add(AdsSource(self.ads))
        checks.add(SheetSource(self.sheet))

    def services(self) -> list[Integration]:
        return [self.meta_ads, self.spreadsheet, Website("website", "report on your website's orders and visitors")]

    def connect_ads(self, token: str, account: str) -> str:
        name = self.ads.connect(token, account)
        if not self.ads.data:  # a different account
            self.checks.forget("meta_ads")
        return name

    def disconnect_ads(self) -> None:
        self.ads.disconnect()
        self.checks.forget("meta_ads")
        with self.store.transaction():  # nothing asked for on the old account may be approved later
            self.store.db.execute("UPDATE approval SET status='expired' WHERE status='pending' AND tool IN ('set_ad_budget','pause_ads','resume_ads')")

    def forget_sheet(self) -> None:
        self.sheet.forget()
        self.checks.forget("spreadsheet")

    def daily_lines(self) -> list[str]:
        """For the morning briefing. Empty when nothing is connected."""
        lines: list[str] = []
        for part in (self._ads_lines, self._sheet_lines):
            try:
                lines += part()
            except (SourceProblem, ToolError) as exc:
                lines.append(str(exc))
            except Exception:
                log.exception("A line of the briefing failed")
        return lines[:4]

    def _ads_lines(self) -> list[str]:
        ads = self.ads
        if not ads.connected:
            return []  # an export says nothing about yesterday
        lines, problem = [], self.checks.state("meta_ads")["problem"]
        if ads.data.get("rows") is not None and ads._day("to") >= ads.today():
            day = ads.newest()
            t = Totals.of(ads.rows(day, day))
            got = ", ".join(f"{n:,.0f} {kind}" for kind, (_, n) in t.types.items())
            lines.append(f"Ads yesterday: {ads.money(t.spend)} spent" + (f", {got} so far." if got else "."))
        if problem or not lines:
            lines.append(f"Meta Ads isn't up to date. {self.checks.freshness('meta_ads')}")
        alerts = self.checks.items("source='meta_ads'")
        lines += [f"{a['title']}." for a in alerts[:2 if len(alerts) == 2 else 1]]
        if len(alerts) > 2:
            lines[-1] += f" There are {len(alerts) - 1} more ad alerts on the Business page."
        return lines[:3]

    def _sheet_lines(self) -> list[str]:
        if not self.sheet.path:
            return []
        table, warning = self.sheet.current()
        day = self.spreadsheet.period("yesterday").start
        rows = [r[1] for r in table.rows if r[0] == day]
        said = f"{sum(rows):,.2f} from {len(rows)} row{'s' if len(rows) != 1 else ''}" if rows else "no rows"
        return [f"Sales yesterday: {said}. The spreadsheet was last changed {friendly(table.changed)}.{' ' + warning if warning else ''}"]
