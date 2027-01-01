"""Ads against a made-up Meta server, made-up spreadsheets, and spending changes. Nothing here contacts Meta."""
import json
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from openpyxl import Workbook

from molly import meta_ads, secrets
from molly.assistant import Assistant
from molly.checks import SourceProblem
from molly.config import Config
from molly.conversation import ConversationState, understand
from molly.meta_ads import differs, from_api, new_budget, offset, read_export
from molly.sheet import amount_of, day_of, month_first, period_of, read, span
from molly.store import Store
from molly.tools import ToolError

TOKEN = "EAAmadeup" + "x" * 40
TODAY = datetime.now(timezone.utc).date()  # the made-up account is on UTC


def ago(n):
    return TODAY - timedelta(days=n)


def local(n):  # a spreadsheet goes by this computer's own date
    return date.today() - timedelta(days=n)


class Meta:
    """Enough of the API: two campaigns, three ads, paging, errors, and writes that take effect."""

    def __init__(self):
        self.currency, self.error, self.status, self.garbled, self.deaf = "SGD", None, 400, False, False
        self.scopes, self.trouble, self.seen, self.writes = ["ads_read", "ads_management"], [], [], []
        self.nodes = {
            "11": dict(id="11", name="Launch", status="ACTIVE", effective_status="ACTIVE", daily_budget="2000", kind="campaigns"),
            "12": dict(id="12", name="Retarget", status="PAUSED", effective_status="PAUSED", kind="campaigns"),
            "13": dict(id="13", name="Forever", status="ACTIVE", effective_status="ACTIVE", lifetime_budget="90000", kind="campaigns"),
            "21": dict(id="21", name="Launch", status="ACTIVE", effective_status="ACTIVE", kind="adsets", campaign={"id": "11", "name": "Launch"}),
            "22": dict(id="22", name="Visitors", status="ACTIVE", effective_status="CAMPAIGN_PAUSED", daily_budget="1500", kind="adsets", campaign={"id": "12", "name": "Retarget"})}
        self.sales = lambda ad, n: {"a1": 6, "a2": 1, "a3": 3}[ad]  # results of an ad n days ago
        self.spend = lambda ad, n: 10.0

    def insights(self, q):
        span_ = json.loads(q["time_range"])
        since, until = date.fromisoformat(span_["since"]), date.fromisoformat(span_["until"])
        rows, ads = [], (("a1", "Blue mug", "11", "Launch"), ("a2", "Red mug", "11", "Launch"), ("a3", "Offer", "12", "Retarget"))
        if q["time_increment"] == "7":
            return [{"ad_id": a[0], "date_start": (since + timedelta(days=7 * i)).isoformat(), "frequency": str([1.6, 2.4][i] if a[0] == "a3" else 1.1)} for a in ads for i in (0, 1)]
        day = since
        while day <= until:
            n = (TODAY - day).days
            for ad, name, cid, cname in ads:
                sold = self.sales(ad, n)
                result = {"indicator": "actions:offsite_conversion.fb_pixel_purchase", **({"values": [{"value": str(sold), "attribution_windows": ["default"]}]} if sold else {})}
                rows.append({"date_start": day.isoformat(), "ad_id": ad, "ad_name": name, "campaign_id": cid, "campaign_name": cname, "adset_name": "Set", "spend": f"{self.spend(ad, n):.2f}",
                             "impressions": "1000", "clicks": "10" if ad == "a3" and n <= 7 else "30", "results": [result],
                             "action_values": [{"action_type": "purchase", "value": str(sold * 20)}, {"action_type": "omni_purchase", "value": str(sold * 20)}] if sold else []})
            day += timedelta(days=1)
        return rows

    def answer(self, path, q):
        if path == "me/permissions":
            return {"data": [{"permission": s, "status": "granted"} for s in self.scopes]}
        if path == "act_123456789":
            return {"name": "Mug Shop", "currency": self.currency, "timezone_offset_hours_utc": 0}
        if path in self.nodes:
            return {k: v for k, v in self.nodes[path].items() if k != "kind"}
        edge = path.split("/")[-1]
        rows = self.insights(q) if edge == "insights" else self.trouble if edge == "ads" else [n for n in self.nodes.values() if n["kind"] == edge]
        at, size = int(q.get("after", 0)), 50  # smaller pages than were asked for
        paging = {"cursors": {"after": str(at + size)}}
        if at + size < len(rows):
            paging["next"] = f"http://elsewhere.invalid/?access_token={TOKEN}&after={at + size}"
        return {"data": rows[at:at + size], "paging": paging}


@pytest.fixture
def meta(monkeypatch):
    meta = Meta()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): ...

        def reply(self, body, status=200):
            data = b"<html>oops" if meta.garbled else json.dumps(body).encode()
            self.send_response(status)
            if status == 302:
                self.send_header("Location", f"{meta_ads.API}/stolen")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_any(self, q, write):
            path = urlsplit(self.path).path.strip("/")
            meta.seen.append((self.command, self.path, self.headers["Authorization"]))
            if meta.error and (write or not meta.error.get("writes_only")):
                return self.reply({"error": meta.error}, meta.status)
            if write:
                meta.writes.append((path, q))
                if not meta.deaf:
                    meta.nodes[path].update(q)
                if meta.garbled:
                    self.reply({}, 500)
                    meta.garbled = False
                    return
                return self.reply({"success": True})
            self.reply(meta.answer(path, q))

        def do_GET(self):
            self.handle_any({k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}, False)

        def do_POST(self):
            self.handle_any({k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}, True)

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True).start()
    monkeypatch.setattr(meta_ads, "API", f"http://127.0.0.1:{http.server_port}")
    yield meta
    http.shutdown()
    http.server_close()


@pytest.fixture
def molly(tmp_path, monkeypatch):
    """An assistant with its own data folder, and a stand-in for Windows Credential Manager."""
    kept = {}
    monkeypatch.setenv("MOLLY_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(secrets, "save", kept.__setitem__)
    monkeypatch.setattr(secrets, "load", kept.get)
    monkeypatch.setattr(secrets, "delete", lambda name: kept.pop(name, None))
    store, events = Store(tmp_path / "m.db"), []
    a = Assistant(store, Config(quiet_from="", quiet_to=""), lambda n, d: events.append((n, d)))
    a.kept, a.told = kept, lambda: [d["title"] for n, d in events if n == "notice_item"]
    yield a
    store.close()


@pytest.fixture
def ads(molly, meta):
    molly.business.connect_ads(TOKEN, "act_123456789")
    molly.checks.check("meta_ads")
    return molly


def ask(a, text):
    """What Molly answers without the language model."""
    route = understand(text, ConversationState(), a.services).route
    assert route, f"not recognised: {text}"
    return route.reply or a.actions.run(route.tool, route.args, None, "typed")[1]


# Meta Ads
def test_connecting_and_the_report(ads, meta):
    text = ask(ads, "How are my ads doing?")
    assert "- Spend: SGD 210.00, about the same as SGD 210.00" in text
    assert "- Purchases: 70, about the same as 70" in text and "- Cost per purchase: SGD 3.00" in text
    assert "- Return on ad spend (ROAS): 6.67" in text  # the overlapping purchase values are not added together
    assert "still incomplete" in text and "The last successful check was today" in text
    assert f"({span(ago(7), ago(1))}), against {span(ago(14), ago(8))}" in text
    assert len(ads.business.ads.data["rows"]) == 3 * 91  # every page of every part
    assert "last 7 days" in ask(ads, "how did my ads do last 7 days") and "yesterday" in ask(ads, "how did my ads do yesterday")
    assert "- Spend" in ask(ads, "how much did I spend on ads last week")
    assert "last week" in ask(ads, "compare last week with the week before")


def test_the_token_goes_nowhere_but_the_header(ads, meta, tmp_path, caplog):
    assert ads.kept == {"meta_ads": TOKEN} and all(auth == f"Bearer {TOKEN}" for _, _, auth in meta.seen)
    assert not any("EAA" in path for _, path, _ in meta.seen)
    meta.error = {"code": 100, "message": f"Bad value {TOKEN}"}
    ads.checks.check("meta_ads")
    assert "Meta refused: Bad value [token]" in ads.checks.freshness("meta_ads")
    ads.config.save()
    for file in tmp_path.rglob("*"):
        assert not file.is_file() or TOKEN.encode() not in file.read_bytes(), file
    assert TOKEN not in caplog.text
    before = len(meta.seen)
    meta.error, meta.status = {"code": 1}, 302
    with pytest.raises(SourceProblem):
        meta_ads.call(TOKEN, "me")
    assert len(meta.seen) == before + 1  # a redirect is not followed


@pytest.mark.parametrize("error, words", [
    ({"code": 190, "error_subcode": 463}, "no longer accepts the access token"), ({"code": 200}, "ads_read"), ({"code": 10}, "isn't allowed"),
    ({"code": 80004}, "limiting how often"), ({"code": 17}, "limiting how often"), ({"code": 100, "error_subcode": 33}, "ad account number"), ({"code": 2635}, "needs an update")])
def test_problems_in_plain_words_keep_the_last_figures(ads, meta, error, words):
    meta.error = error
    ads.checks.check("meta_ads")
    text = ask(ads, "how are my ads doing")
    assert words in text and "SGD 210.00" in text and "The latest try failed" in text


def test_no_network_and_nonsense(molly, meta, monkeypatch):
    meta.garbled = True
    with pytest.raises(SourceProblem, match="don't understand|couldn't reach"):
        molly.business.connect_ads(TOKEN, "123456789")
    monkeypatch.setattr(meta_ads, "API", "http://127.0.0.1:9")
    with pytest.raises(SourceProblem, match="couldn't reach Meta"):
        molly.business.connect_ads(TOKEN, "123456789")
    for token, account in ((TOKEN, "my shop"), ("short", "123456789"), (TOKEN + "\r\nX: y", "123456789")):
        with pytest.raises(SourceProblem):
            molly.business.connect_ads(token, account)
    assert not molly.kept and not molly.config.meta_account
    assert "isn't connected yet" in ask(molly, "check my meta ads")


def test_later_checks_only_refresh_recent_days(ads, meta):
    meta.spend = lambda ad, n: 20.0
    ads.checks.check("meta_ads")
    rows = ads.business.ads.data["rows"]
    assert len(rows) == 3 * 91 and {r["spend"] for r in rows if r["day"] >= ago(28).isoformat()} == {20.0}
    assert {r["spend"] for r in rows if r["day"] < ago(28).isoformat()} == {10.0}


def test_a_few_results_are_not_judged(ads, meta):
    meta.sales = lambda ad, n: ad == "a1" and n % 5 == 0
    ads.business.disconnect_ads()
    ads.business.connect_ads(TOKEN, "123456789")
    ads.checks.check("meta_ads")
    text = ask(ads, "how are my ads doing")
    assert "too few to judge by" in text and "Suggestion" not in text
    assert "Suggestion: consider giving" not in ask(ads, "which is my best ad") and "Suggestion: consider pausing" not in ask(ads, "review my ads")


def test_review_names_best_weakest_and_tired_ads(ads):
    text = ask(ads, "which of my ads is best")
    assert "Best for purchases: “Blue mug” in Launch: SGD 1.67 per purchase, from SGD 280.00 and 168 purchases, clearly better than the others (SGD 5.00)" in text
    assert "Weakest for purchases: “Red mug” in Launch: SGD 10.00 per purchase" in text and "pausing or replacing “Red mug”" in text
    assert "fresh version of “Offer”" in text and "1.6 to 2.4 times" in text and "3.00% to 1.00%" in text
    assert "last 7 days are left out" in text


def test_different_kinds_of_results_are_not_added_together():
    rows = [{"day": "2026-12-01", "ad_id": i, "campaign_id": i, "type": t, "results": n, "spend": 10, "impressions": 1, "clicks": 1, "value": 0} for i, t, n in
            (("1", "leads", 2), ("2", "purchases", 1), ("1", "", 0))]
    meta_ads.fill_types(rows)
    assert meta_ads.Totals.of(rows).types == {"leads": [20, 2], "purchases": [10, 1]}
    row = from_api({"date_start": "2026-12-01", "spend": "1.5", "results": [{"indicator": "actions:onsite_conversion.lead_grouped"}]})
    assert row["type"] == "leads" and row["results"] == 0
    assert not differs(5, 100, 4, 100) and differs(60, 100, 20, 100)


def test_only_unusual_things_interrupt(ads, meta):
    ads.checks.check("meta_ads")
    assert ads.told() == []
    meta.trouble = [{"id": "a2", "name": "Red mug", "effective_status": "DISAPPROVED"}, {"id": "a1", "name": "Blue mug", "effective_status": "ACTIVE"}]
    meta.sales = lambda ad, n: 0 if n <= 3 else {"a1": 6, "a2": 1, "a3": 3}[ad]
    meta.spend = lambda ad, n: 40.0 if n == 1 else 10.0
    ads.checks.check("meta_ads")
    assert set(ads.told()) <= {"The ad “Red mug” was rejected by Meta", "“Launch” is spending without results", "“Retarget” is spending without results",
                               "Ad spending jumped yesterday", "4 things changed"} and ads.told()
    told = len(ads.told())
    ads.checks.check("meta_ads")
    assert len(ads.told()) == told  # once is enough
    lines = ads.business.daily_lines()
    assert lines[0].startswith("Ads yesterday: SGD 120.00 spent") and "3 more ad alerts" in lines[1] and len(lines) <= 4


def test_disconnecting_removes_everything(ads, tmp_path):
    ads.business.disconnect_ads()
    assert not ads.kept and not ads.config.meta_account and not list((tmp_path / "data" / "business").iterdir())
    assert not ads.checks.state("meta_ads")["last_success"] and not ads.business.daily_lines()


# Export
def export(path, header="Day,Campaign name,Ad name,Amount spent (EUR),Impressions,Clicks (all),Results,Result indicator,Purchases conversion value", rows=None):
    rows = rows or [f"{ago(n)},Launch,Mug,\"1,010.50\",2000,40,4,actions:offsite_conversion.fb_pixel_purchase,80" for n in range(1, 11)]
    path.write_text("\ufeff" + "\n".join([header, *rows, ",,,99999,1,1,,,"]), encoding="utf-8")
    return str(path)


def test_an_export_is_read(molly, tmp_path):
    molly.business.ads.import_csv(export(tmp_path / "ads.csv"))
    text = ask(molly, "how are my ads doing")
    assert "EUR 7,073.50" in text and "Purchases: 28" in text and "ads.csv, saved today" in text
    assert "so I can't compare" in text and "99,999" not in text
    assert "export" in ask(molly, "review my ads")
    assert not molly.checks.sources["meta_ads"].ready()
    assert molly.actions.run("pause_ads", {"name": "Launch"}, None, "typed") == (False, "I can only change ads when Meta Ads is connected with an access token.")


def test_an_unusable_export_says_what_is_missing(tmp_path):
    with pytest.raises(SourceProblem, match=r"columns: Day, Impressions\."):
        read_export(tmp_path / export(tmp_path / "a.csv", "Ad name,Amount spent (EUR),Clicks (all)", ["Mug,1,1"]))
    with pytest.raises(SourceProblem, match="one row for several days"):
        read_export(tmp_path / export(tmp_path / "b.csv", "Reporting starts,Reporting ends,Ad name,Amount spent (EUR),Impressions,Link clicks", ["2026-12-01,2026-12-07,Mug,1,1,1"]))


# Changing spending
@pytest.fixture
def spending(ads):
    ads.business.ads.allow_changes(True)
    return ads


def approve(a):
    return a.actions.decide(a.actions.pending()[0]["id"], True)


def test_changes_are_off_until_allowed(ads, meta):
    assert "turned off" in ask(ads, "pause the Retarget campaign") and not ads.actions.pending()
    meta.scopes = ["ads_read"]
    with pytest.raises(SourceProblem, match="can only read"):
        ads.business.ads.allow_changes(True)
    assert not ads.config.meta_changes


def test_a_budget_change_is_shown_approved_made_and_read_back(spending, meta):
    text = ask(spending, "increase the budget for the Launch campaign by 25%")
    assert "Change the daily budget of the campaign “Launch” (ID 11) from SGD 20.00 to SGD 25.00, which is SGD 5.00 more a day." in text
    assert not meta.writes
    assert approve(spending) == (True, "Done. Meta now shows “Launch” as active, with a daily budget of SGD 25.00.")
    assert meta.writes == [("11", {"daily_budget": "2500"})] and not spending.actions.pending()


def test_a_change_is_refused_if_things_moved_since(spending, meta):
    ask(spending, "set the budget for the Launch campaign to 30")
    meta.nodes["11"]["daily_budget"] = "2200"
    ok, text = approve(spending)
    assert not ok and "Nothing was changed" in text and "from SGD 22.00 to SGD 30.00" in text and not meta.writes
    ask(spending, "pause the Launch campaign")
    spending.business.ads.allow_changes(False)
    assert "turned off" in approve(spending)[1] and not meta.writes


def test_pause_and_resume_say_what_they_cost(spending, meta):
    assert "Its daily budget is SGD 20.00, so up to SGD 20.00 less a day" in ask(spending, "pause the Launch campaign")
    assert approve(spending)[0] and meta.nodes["11"]["status"] == "PAUSED"
    assert "ad sets have daily budgets of SGD 15.00 in total, so up to SGD 15.00 more a day" in ask(spending, "resume the Retarget campaign")
    assert "already paused" in ask(spending, "pause the Launch campaign")


def test_unclear_or_impossible_changes(spending, meta):
    run = lambda tool, **args: spending.actions.run(tool, args, None, "typed")[1]  # noqa: E731
    assert "More than one" in run("pause_ads", name="Launch") and "ad set 21" in run("pause_ads", name="Launch")
    assert "set on its campaign" in run("set_ad_budget", name="Launch ad set", amount="5")
    assert "set on its ad sets" in run("set_ad_budget", name="Retarget", amount="5")
    assert "lifetime budget" in run("set_ad_budget", name="Forever", amount="5")
    assert "could not find" in run("pause_ads", name="Christmas") and not spending.actions.pending()


def test_failed_and_uncertain_changes_are_never_retried(spending, meta):
    ask(spending, "set the budget for the Launch campaign to 30")
    meta.error = {"code": 17, "error_subcode": 1885172, "writes_only": True}
    assert approve(spending)[1] == "Meta only allows a limited number of spending changes a day, and this account has reached it. Nothing was changed."
    meta.error = None
    ask(spending, "set the budget for the Launch campaign to 31")
    meta.deaf = True
    ok, text = approve(spending)
    assert not ok and "Meta doesn't show the change" in text and len(meta.writes) == 1
    with pytest.raises(ToolError, match="approval first"):
        spending.business.ads.apply("pause_ads", None, name="Forever")


def test_disconnecting_drops_requests(spending):
    ask(spending, "pause the Launch campaign")
    spending.business.disconnect_ads()
    assert not spending.actions.pending()


def test_budgets_in_each_currencys_smallest_unit():
    assert new_budget("50", 2000, "SGD") == 5000 and new_budget("5000", 2000, "JPY") == 5000 and offset("KRW") == 1
    assert new_budget("+20%", 2000, "SGD") == 2400 and new_budget("-10", 2000, "SGD") == 1000 and new_budget("$1,500.50 a day", 1, "USD") == 150050
    for text, currency in (("5.5", "JPY"), ("USD 5", "SGD"), ("20%", "SGD"), ("-100%", "SGD"), ("lots", "SGD"), ("5", "KWD"), ("1.234", "SGD"), ("12,50", "EUR")):
        with pytest.raises(ToolError):
            new_budget(text, 2000, currency)


# Periods and cells
def test_periods():
    day = date(2026, 12, 24)  # a Thursday
    p = period_of("compare this week with last week", day)
    assert (p.start, p.end, p.before) == (date(2026, 12, 21), date(2026, 12, 23), (date(2026, 12, 14), date(2026, 12, 16)))
    p = period_of("last month", day)
    assert (p.start, p.end) == (date(2026, 11, 1), date(2026, 11, 30))
    p = period_of("this month", date(2026, 3, 31), True)
    assert p.before == (date(2026, 2, 1), date(2026, 2, 28))
    p = period_of("this week", date(2026, 12, 21))
    assert p.start == date(2026, 12, 14) and "no finished day" in p.note
    assert period_of("last two weeks", day).start == date(2026, 12, 10) and period_of("in January", day).start == date(2026, 1, 1)
    assert period_of("how are things", day) is None and period_of("last 99999999 days", day) is None


def test_reading_dates_and_amounts():
    for text, number in (("$1,234.50", 1234.5), ("1.234,50", 1234.5), ("12,50 €", 12.5), ("(20.00)", -20), ("-S$5", -5), ("SGD 40", 40), ("1.234", None), ("n/a", None), (True, None)):
        assert amount_of(text) == number, text
    assert month_first(["12/25/2026", "01/02/2026"]) and not month_first(["25/12/2026"]) and month_first(["01/02/2026"]) is None
    assert day_of("01/02/2026", True) == date(2026, 1, 2) and day_of("01/02/2026") == date(2026, 2, 1)
    assert day_of("2026-12-24 10:00:00 +0800") == day_of("24 Dec 2026") == day_of("Dec 24, 2026") == date(2026, 12, 24) and day_of("31/02/2026") is None


# Spreadsheet
@pytest.fixture
def book(tmp_path):
    book = Workbook()
    book.active.title = "Notes"
    sheet = book.create_sheet("Sales")
    for row in (["Mug Shop sales"], [], ["Order date", "Order no", "Product", "Total"],
                [local(1), "1", "Blue mug", 40], [local(1), "1", "Red mug", "$20.00"], [local(2), "2", "Blue mug", 40.5],
                [local(9), "3", "Red mug", 50], ["soon", "4", "Red mug", 5], [local(1), "5", "Red mug", None], [], [local(1), "6", "Red mug", "=1+1"], ["Total", None, None, 155.5]):
        sheet.append(row)
    path = tmp_path / "books" / "sales.xlsx"
    path.parent.mkdir()
    book.save(path)
    return path


def test_a_spreadsheet_is_read_and_never_touched(molly, book):
    os.utime(book, (time.time() - (5000 if datetime.now().hour > 1 else 0),) * 2)
    before = book.read_bytes(), book.stat().st_mtime_ns, sorted(p.name for p in book.parent.iterdir())
    with open(book, "r+b"):  # as when Excel has it open
        molly.business.sheet.choose(str(book))
        molly.business.sheet.setup(sheet_tab="Sales")
        assert molly.business.sheet.load().columns == {"date": "Order date", "amount": "Total", "product": "Product", "order": "Order no"}
        text = ask(molly, "how much did I sell in the last 7 days")
        assert "100.50 from 3 rows and 2 orders" in text and "up 101% from 50.00 for" in text and "which had 1 row." in text
        assert "4 rows could not be read" in text and "(rows 8, 9, 11, 12)" in text and "1 with a formula with no saved result" in text and "2 with a date I can't read" in text and "1 with no amount" in text
        assert "last changed today at" in text
        assert "- Blue mug: 80.50 from 2 rows\n- Red mug: 20.00 from 1 row" in ask(molly, "what are my top products last 7 days")
        assert "last changed" in ask(molly, "when was my spreadsheet last updated")
        molly.checks.check("spreadsheet")
    assert (book.read_bytes(), book.stat().st_mtime_ns, sorted(p.name for p in book.parent.iterdir())) == before
    book.rename(book)  # nothing still holds it open
    assert molly.business.daily_lines()[0].startswith("Sales yesterday: 60.00 from 2 rows")


def test_a_saved_spreadsheet_is_read_again(molly, tmp_path):
    path = tmp_path / "s.csv"
    path.write_text(f"Date;Amount\n{local(0)};1,50\n", encoding="utf-8")
    source = molly.checks.sources["spreadsheet"]
    assert not source.ready()
    molly.business.sheet.choose(str(path))
    assert not source.ready() and "1.50 from 1 row" in ask(molly, "my sales today")
    path.write_text(f"Date;Amount\n{local(0)};10,50\n{local(0)};3\n", encoding="utf-8")
    assert source.ready() and "13.50 from 2 rows" in ask(molly, "compare this month with last month")
    path.unlink()
    text = ask(molly, "my sales today")
    assert "can't find s.csv" in text and "13.50" in text


def test_spreadsheet_problems(molly, tmp_path):
    fake = tmp_path / "fake.xlsx"
    fake.write_bytes(b"not a workbook")
    for path, words in ((fake, "protected with a password"), (tmp_path / "gone.xlsx", "can't find")):
        with pytest.raises(SourceProblem, match=words):
            molly.business.sheet.choose(str(path))
    assert not molly.config.sheet_file
    odd = tmp_path / "odd.csv"
    odd.write_text("Colour,Shape\nred,round\n")
    molly.business.sheet.choose(str(odd))
    assert "can't tell which columns" in ask(molly, "check my spreadsheet")
    with pytest.raises(SourceProblem, match="no longer has a column"):
        read(odd, "", {"date": "Day"})


def test_which_service_a_question_is_about(ads, book):
    ads.business.sheet.choose(str(book))
    ads.business.sheet.setup(sheet_tab="Sales")
    ads.business.sheet.load()
    compare = "compare this week with last week"
    assert "Your ads" in ask(ads, compare)
    ask(ads, "how were my sales yesterday")
    assert "Sales for" in ask(ads, compare)
    for text in ("write an ad for my mugs", "why are my ads doing badly", "add task check the ads", "what is CPC", "pause", "set the budget for food to 50"):
        route = understand(text, ConversationState(), ads.services).route
        assert not route or route.tool not in ("ads_report", "review_ads", "set_ad_budget", "pause_ads", "sales_report"), text
    assert "which platform" in ask(ads, "check my website")
    assert {"meta_ads", "spreadsheet"} <= ads.services.private()


# Page
@pytest.fixture
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def settle(qt, busy):
    end = time.time() + 10
    qt.processEvents()
    while busy() and time.time() < end:
        qt.processEvents()
        time.sleep(0.01)
    qt.processEvents()


def test_the_page_from_connecting_to_disconnecting(qt, molly, meta, book, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox, QPushButton
    from molly.ui.business import BusinessPage
    page = BusinessPage(molly)
    page.refresh()
    page.show()
    busy = lambda: page._busy or page.approvals._busy  # noqa: E731
    assert page.approvals.isHidden() and page.token.echoMode() == page.token.EchoMode.Password
    page.account.setText("123456789")
    page.token.setText(TOKEN)
    page.refresh()
    assert page.token.text() == TOKEN  # a refresh while typing changes nothing
    page.connect_ads()
    assert not page.token.text()
    settle(qt, busy)
    assert "Connected to Mug Shop" in page.ads_note.text() and page.setup.isHidden() and not page.review.isHidden()
    page.changes.click()
    settle(qt, busy)
    assert molly.config.meta_changes and page.changes.isChecked()
    ask(molly, "pause the Launch campaign")
    page.refresh()
    assert not page.approvals.isHidden()
    next(b for b in page.approvals.findChildren(QPushButton) if b.text() == "Approve").click()
    settle(qt, busy)
    assert meta.nodes["11"]["status"] == "PAUSED" and page.approvals.outcome.text().startswith("Done.")
    page.hide()
    page.show()
    page.refresh()
    assert page.approvals.isHidden()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(book), ""))
    page._pick_sheet()
    settle(qt, busy)
    page.columns["tab"].setCurrentText("Sales")
    page._choose_column("tab")
    settle(qt, busy)
    assert "100.50" in page.sales.text() and "Blue mug" in page.top.text()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    page._leave_ads()
    settle(qt, busy)
    assert not molly.kept and not page.setup.isHidden()
    page.forget_button.click()
    assert not molly.config.sheet_file and book.exists()
    page.hide()
    page.deleteLater()
    qt.processEvents()


def test_a_budget_is_an_ad_budget_when_it_names_a_campaign(ads):
    def understood(text):
        return understand(text, ConversationState(), ads.services)
    assert understood("set the budget for Launch to 30").route.tool == "set_ad_budget"
    assert understood("can we give Launch a bit more budget").topic == "meta_ads"
    assert understood("set the budget for my trip to 500").route is None and understood("pause the music").route is None
