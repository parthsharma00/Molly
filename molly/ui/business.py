"""The Business page: approvals, Meta ads, the sales spreadsheet and the website."""
from __future__ import annotations

import logging
import threading
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QLineEdit, QMessageBox, QSizePolicy, QVBoxLayout, QWidget)

from ..assistant import Assistant
from ..checks import SourceProblem
from ..control import Stopped
from ..meta_ads import Report
from ..sheet import NONE
from ..tools import ToolError
from .approvals import Approvals
from .pages import Page, ScrollList, button, label

log = logging.getLogger(__name__)
PERIODS = ["Last 7 days", "Yesterday", "This week", "Last week", "Last 28 days", "This month", "Last month"]
STEPS = """To connect your ad account (this is free):
1. On developers.facebook.com, open My Apps and create an app for your business. Add the Marketing API to it.
2. Go to business.facebook.com, then Settings, Users, System users. Add a system user, choose Assign assets, and give it your ad account. View access is enough for reports.
3. Choose Generate new token, pick your app, and tick ads_read only. Tick ads_management as well only if you want Molly to be able to ask for budget changes.
4. Copy the token here. The ad account number is in Ads Manager's address, after act=.
Meta sometimes moves these buttons. A token can last 60 days or have no end date. The token is kept in Windows Credential Manager, not in Molly's files."""


def choices(items: list[str], name: str) -> QComboBox:
    box = QComboBox()
    box.addItems(items)
    box.setAccessibleName(name)
    box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    return box


class Figures(QWidget):
    """A report: what, how much, and against before. Then its notes."""

    def __init__(self):
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(4, 4, 0, 4)
        self.grid.setHorizontalSpacing(18)
        self.grid.setColumnStretch(2, 1)

    def show_report(self, report: Report, wide: bool = False) -> None:
        while self.grid.count():
            widget = self.grid.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self.grid.addWidget(label(report.title.rstrip(":"), wrap=True), 0, 0, 1, 3)
        for name, now, was in report.figures:
            row = self.grid.rowCount()
            self.grid.addWidget(label(name, "dim"), row, 0, Qt.AlignmentFlag.AlignTop)
            if wide:
                self.grid.addWidget(label(f"{now}{f', {was}' if was else ''}", wrap=True), row, 1, 1, 2)
            else:
                self.grid.addWidget(label(now), row, 1)
                self.grid.addWidget(label(was, "dim", wrap=True), row, 2)
        for note in report.notes:
            self.grid.addWidget(label(note, "" if note.startswith("Suggestion") else "dim", wrap=True), self.grid.rowCount(), 0, 1, 3)


class BusinessPage(Page):
    worked = Signal(object, bool, str)  # where to say it, whether it went well, what

    def __init__(self, assistant: Assistant):
        super().__init__(assistant)
        self.business = assistant.business
        self.ads, self.sheet = self.business.ads, self.business.sheet
        self._busy = False
        self.box.addWidget(label("Business", "title"))
        self.list = ScrollList(8)
        self.box.addWidget(self.list, 1)
        self.approvals = Approvals(assistant, self.refresh)
        self.list.add(self.approvals)
        self._build_ads()
        self._build_sheet()
        self._section("Website")
        self.list.add(label(self.assistant.services.get("website").status().detail, "dim", wrap=True))
        self.worked.connect(self._worked)

    # Building. Inputs stay in place, so a refresh never clears what is being typed
    def _section(self, text: str) -> None:
        widget = label(text, "section")
        widget.setContentsMargins(0, 14, 0, 0)
        self.list.add(widget)

    def _panel(self) -> tuple[QWidget, QVBoxLayout]:
        panel = QWidget()
        box = QVBoxLayout(panel)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.list.add(panel)
        return panel, box

    def _row(self, *widgets: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        for w in widgets:
            row.addWidget(w)
        row.addStretch()
        return row

    def _build_ads(self) -> None:
        self._section("Meta ads")
        self.ads_note = label("", "dim", wrap=True)
        self.list.add(self.ads_note)
        self.setup, box = self._panel()
        box.addWidget(label(STEPS, wrap=True))
        self.account = QLineEdit(placeholderText="Digits only", accessibleName="Ad account number")
        self.token = QLineEdit(echoMode=QLineEdit.EchoMode.Password, accessibleName="Access token")
        self.token.returnPressed.connect(self.connect_ads)
        form = QFormLayout()
        form.addRow("Ad account number", self.account)
        form.addRow("Access token", self.token)
        box.addLayout(form)
        self.connect_button = button("Connect", self.connect_ads, "primary")
        self.export_button = button("Use an Ads Manager export instead…", self._pick_export)
        box.addLayout(self._row(self.connect_button, self.export_button))
        box.addWidget(label("For an export: in Ads Manager choose Breakdown, By time, Day, then export the table as CSV.", "dim", wrap=True))
        self.results, box = self._panel()
        self.period = choices(PERIODS, "Period for ads")
        self.period.currentIndexChanged.connect(lambda: self.refresh())
        self.check_button = button("Check now", self._check)
        self.renew_button = button("Enter a new token…", lambda: self._renew(not self.renewing))
        self.replace_button = button("Choose a newer export…", self._pick_export)
        self.leave_button = button("Disconnect", self._leave_ads, "quiet")
        box.addLayout(self._row(self.period, self.check_button, self.renew_button, self.replace_button, self.leave_button))
        self.figures, self.review = Figures(), Figures()
        box.addWidget(self.figures)
        box.addWidget(self.review)
        self.changes = QCheckBox("Let Molly ask to change ad spending")
        self.changes.clicked.connect(self._switch)
        self.changes_note = label("Off, Molly can only read. On, she can ask to change a budget, pause or resume, and nothing happens until you approve it here.", "dim", wrap=True)
        box.addWidget(self.changes)
        box.addWidget(self.changes_note)
        self.renewing = False

    def _build_sheet(self) -> None:
        self._section("Sales spreadsheet")
        self.sheet_note = label("", "dim", wrap=True)
        self.list.add(self.sheet_note)
        self.pick_button = button("Choose a spreadsheet…", self._pick_sheet)
        self.forget_button = button("Stop using it", self._leave_sheet, "quiet")
        _, box = self._panel()
        box.addLayout(self._row(self.pick_button, self.forget_button))
        self.sheet_panel, box = self._panel()
        self.columns_note = label("", "dim", wrap=True)
        box.addWidget(self.columns_note)
        form = QFormLayout()
        self.columns: dict[str, QComboBox] = {}
        for role, text in (("tab", "Sheet"), ("date", "Date"), ("amount", "Amount"), ("product", "Product, if there is one"), ("order", "Order number, if there is one")):
            self.columns[role] = combo = choices([], text)
            combo.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            combo.activated.connect(lambda _, role=role: self._choose_column(role))
            form.addRow(text, combo)
        box.addLayout(form)
        self.sheet_period = choices(PERIODS, "Period for sales")
        self.sheet_period.currentIndexChanged.connect(lambda: self.refresh())
        box.addLayout(self._row(self.sheet_period))
        self.sales = label("", wrap=True)
        self.top = label("", wrap=True)
        box.addWidget(self.sales)
        box.addWidget(self.top)

    # Work that takes a moment
    def _work(self, note: QWidget, run: Callable[[], str | None]) -> None:
        if self._busy:
            return
        self._busy = True
        self._enable()
        note.setText("One moment…")

        def work() -> None:
            ok, message = True, ""
            try:
                message = run() or ""
            except (SourceProblem, ToolError) as exc:
                ok, message = False, str(exc)
            except Stopped:
                ok, message = False, "Stopped."
            except Exception:
                log.exception("The Business page could not finish something")
                ok, message = False, "Something went wrong. The Activity page or the log may say more."
            try:
                self.worked.emit(note, ok, message)
            except RuntimeError:
                pass  # the window has closed
        threading.Thread(target=work, name="business-page", daemon=True).start()

    def _worked(self, note: QWidget, ok: bool, message: str) -> None:
        self._busy = False
        if ok and note is self.ads_note:
            self.renewing = False
        self.refresh()
        if message:
            note.setText(message if not ok else f"{message} {note.text()}")

    def _enable(self) -> None:
        for b in (self.connect_button, self.export_button, self.check_button, self.renew_button, self.replace_button, self.leave_button, self.pick_button,
                  self.forget_button, self.changes, *self.columns.values()):
            b.setEnabled(not self._busy)

    # Ads
    def connect_ads(self) -> None:
        token, account = self.token.text(), self.account.text()
        if self._busy:
            return
        self.token.clear()  # never left on screen, whether or not it works

        def run() -> str:
            name = self.business.connect_ads(token, account)
            self.assistant.checks.check("meta_ads")
            return f"Connected to {name}."
        self._work(self.ads_note, run)

    def _check(self) -> None:
        self._work(self.ads_note, lambda: self.assistant.checks.check("meta_ads") and None)

    def _renew(self, on: bool) -> None:
        self.renewing = on
        self.account.setText(self.assistant.config.meta_account if on else "")
        self.token.clear()
        self.refresh()

    def _pick_export(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose an Ads Manager export", "", "CSV files (*.csv)")
        if path:
            self._work(self.ads_note, lambda: self.ads.import_csv(path))

    def _leave_ads(self) -> None:
        what = "This removes the access token and every figure Molly has stored." if self.ads.connected else "This removes the figures Molly read. The export itself is not touched."
        if QMessageBox.question(self, "Meta ads", f"{what} Your ads are not affected. Continue?") == QMessageBox.StandardButton.Yes:
            self.token.clear()
            self.account.clear()
            self._work(self.ads_note, self.business.disconnect_ads)

    def _switch(self, on: bool) -> None:
        self._work(self.changes_note, lambda: self.ads.allow_changes(on))

    # Spreadsheet
    def _pick_sheet(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Choose your sales spreadsheet", "", "Spreadsheets (*.xlsx *.xlsm *.csv)")
        if path:
            self._work(self.sheet_note, lambda: self.sheet.choose(path) and None)

    def _choose_column(self, role: str) -> None:
        if role == "tab":  # another sheet has other columns
            values = dict(sheet_tab=self.columns["tab"].currentText(), sheet_date="", sheet_amount="", sheet_product="", sheet_order="")
        else:  # what is shown for the others becomes the user's choice too
            values = {f"sheet_{r}": c.currentData() for r, c in self.columns.items() if r != "tab"}
        self.sheet.setup(**values)
        self._work(self.sheet_note, lambda: self.sheet.load() and None)

    def _leave_sheet(self) -> None:
        self.business.forget_sheet()
        self.refresh()

    # Contents
    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self.sheet.path and not self._busy:
            self._work(self.sheet_note, lambda: self.sheet.load() and None)

    def refresh(self) -> None:
        self.approvals.refresh()
        self._enable()
        if self._busy:  # its note says so, and the result comes with a refresh
            return
        self._show_ads()
        self._show_sheet()

    def _show_ads(self) -> None:
        service, connected, rows = self.business.meta_ads, self.ads.connected, self.ads.data.get("rows")
        there = connected or rows is not None
        self.setup.setVisible(not there or self.renewing)
        self.export_button.setVisible(not connected)
        self.results.setVisible(there)
        self.leave_button.setText("Disconnect" if connected else "Remove these figures")
        self.check_button.setVisible(connected)
        self.renew_button.setText("Keep the old token" if self.renewing else "Enter a new token…")
        self.renew_button.setVisible(connected)
        self.replace_button.setVisible(not connected)
        self.changes.setVisible(connected)
        self.changes_note.setVisible(connected)
        self.changes.setChecked(self.assistant.config.meta_changes)
        self.changes_note.setText("Molly can ask to change a budget, pause or resume. Nothing happens until you approve it here." if self.assistant.config.meta_changes
                                  else "Off. Molly can only read. If you turn it on, nothing happens until you approve it here.")
        self.ads_note.setText("Not connected. Nothing is read until you set it up." if not there else
                              f"{self.ads.data.get('name', 'Your ad account') if connected else 'From an export'}. {service.fresh()}")
        for part in (self.figures, self.review, self.period):
            part.setVisible(bool(rows))
        if rows:
            self.figures.show_report(self.ads.report(service.period(self.period.currentText())))
            self.review.show_report(self.ads.review(), wide=True)

    def _show_sheet(self) -> None:
        table, path = self.sheet.table, self.sheet.path
        self.forget_button.setVisible(bool(path))
        self.pick_button.setText("Choose another file…" if path else "Choose a spreadsheet…")
        self.sheet_panel.setVisible(bool(path and table))
        if not path:
            self.sheet_note.setText("Not set up. Molly only reads the file, and never changes it. It can stay open in Excel.")
        elif self.sheet.problem or not table:
            self.sheet_note.setText(self.sheet.problem or f"{path.name} hasn't been read yet.")
        else:
            self.sheet_note.setText(path.name)
        if not path or not table:
            return
        for role, combo in self.columns.items():
            optional = role in ("product", "order")
            options = [(h, h) for h in (table.tabs if role == "tab" else table.headings)]
            if role != "tab" and (optional or not table.columns[role]):
                options.insert(0, ("None", NONE) if optional else ("Choose…", ""))
            combo.clear()
            for text, data in options:
                combo.addItem(text, data)
            now = table.tab if role == "tab" else table.columns[role]
            combo.setCurrentIndex(max(0, combo.findData(now)))
        self.columns["tab"].setEnabled(len(table.tabs) > 1 and not self._busy)
        self.columns_note.setText("Molly guessed these columns from the headings. Change any that are wrong." if table.guessed and table.ready else
                                  "Choose which columns hold the date and the amount." if not table.ready else "These are the columns you chose.")
        for part in (self.sheet_period, self.sales, self.top):
            part.setVisible(table.ready)
        if table.ready:
            period = self.business.spreadsheet.period(self.sheet_period.currentText())
            self.sales.setText(self.sheet.report(period, reread=False))
            self.top.setVisible(bool(table.columns["product"]))
            if table.columns["product"]:
                self.top.setText(self.sheet.top(period, reread=False).split("\n\n")[0])
