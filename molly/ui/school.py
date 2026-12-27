"""The School page: connecting school services, and what they show."""
from __future__ import annotations

import threading
import webbrowser
from datetime import date, datetime, timedelta
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget)

from .. import mail, secrets
from ..assistant import Assistant
from ..checks import SourceProblem
from ..school import CALENDARS, describe_event
from ..store import iso
from ..tools import describe_task
from ..when import friendly
from .connect import Row
from .pages import Page, ScrollList, button, label

STEPS = {
    "edimension": "In eDimension, open Calendar, then its settings, and choose the option to share or get an external calendar link. Copy that link here. "
                  "It shows graded work with due dates, and new items can take up to a day to appear.",
    "myportal": "Molly can't sign in to MyPortal. If it lets you export your timetable, add that link or file here. A file doesn't update itself, so add it again when your timetable changes.",
    "calendar": "In Google Calendar on the web, open Settings, pick your calendar, and copy \"Secret address in iCal format\". With this link Molly can read your events but not change them.",
}
GOOGLE_STEPS = ("To let Molly add and move events, you need your own free Google Cloud project: turn on the Google Calendar API, create an OAuth client of type "
                "\"Desktop app\", and download its JSON file. While Google lists your project as \"Testing\", you'll have to sign in again every 7 days.")


class Dialog(QDialog):
    """A few fields, tried in the background, with any problem shown in place."""
    tried = Signal(str)

    def __init__(self, parent: QWidget, title: str, text: str):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        self.box = QVBoxLayout(self)
        self.box.addWidget(label(text, wrap=True))
        self.form = QFormLayout()
        self.box.addLayout(self.form)
        self.problem = label("", "overdue", wrap=True)
        self.problem.hide()
        self.box.addWidget(self.problem)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Connect")
        self.buttons.accepted.connect(self._try)
        self.buttons.rejected.connect(self.reject)
        self.box.addWidget(self.buttons)
        self.tried.connect(self._tried)

    def values(self) -> Any:
        raise NotImplementedError

    def connect_with(self, values: Any) -> None:
        """Off the UI thread. Raises SourceProblem."""
        raise NotImplementedError

    def _try(self) -> None:
        values = self.values()
        self.buttons.setEnabled(False)
        self._say("One moment…")

        def work() -> None:
            try:
                self.connect_with(values)
                problem = ""
            except SourceProblem as exc:
                problem = str(exc)
            except (OSError, ValueError):
                problem = "Windows couldn't store that. Nothing was connected."
            try:
                self.tried.emit(problem)
            except RuntimeError:  # closed meanwhile
                pass
        threading.Thread(target=work, name="connect", daemon=True).start()

    def _say(self, text: str) -> None:
        self.problem.setText(text)
        self.problem.setVisible(bool(text))

    def _tried(self, problem: str) -> None:
        self.buttons.setEnabled(True)
        self._say(problem)
        if not problem:
            self.accept()


class CalendarDialog(Dialog):
    def __init__(self, page: "SchoolPage", id: str):
        super().__init__(page, f"Connect {CALENDARS[id]}", STEPS[id] + "\n\nAnyone with the link can see this calendar, so Molly keeps it in Windows Credential Manager.")
        self.school, self.id = page.school, id
        self.link = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.link.setAccessibleName("Calendar link")
        row = QHBoxLayout()
        row.addWidget(self.link, 1)
        row.addWidget(button("Choose file…", self._choose))
        self.form.addRow("Link or file", row)

    def _choose(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Calendar file", "", "Calendars (*.ics)")
        if path:
            self.link.setText(path)

    def values(self) -> str:
        return self.link.text().strip()

    def connect_with(self, place: str) -> None:
        if not place:
            raise SourceProblem("Paste the link, or choose a file.")
        self.school.connect_calendar(self.id, place)


class EmailDialog(Dialog):
    HOWS = [("outlook", "Outlook (classic) on this computer"), ("imap", "Straight from the mail server")]

    def __init__(self, page: "SchoolPage"):
        super().__init__(page, "Connect school email", "Molly reads the last two weeks of mail from your school and never sends, moves or marks anything. "
                         "Subjects, senders and first lines stay on this computer.\n\nMicrosoft 365 schools usually need Outlook (classic), with your school account "
                         "added to it. The new Outlook can't be read by other programs. Reading from the mail server works with Gmail and an app password.")
        self.school, c = page.school, page.school.config
        self.how, self.address, self.server, self.password = QComboBox(), QLineEdit(c.school_address, placeholderText="name@mymail.school.edu.sg"), \
            QLineEdit(c.school_server or "imap.gmail.com"), QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        for id, text in self.HOWS:
            self.how.addItem(text, id)
        self.how.setCurrentIndex(1 if c.school_email == "imap" else 0)
        self.domains = QLineEdit(c.school_domains, placeholderText="Only if your address isn't from the school")
        for name, field in (("Read it from", self.how), ("Your school address", self.address), ("School's domain", self.domains), ("Mail server", self.server), ("App password", self.password)):
            self.form.addRow(name, field)
        self.how.currentIndexChanged.connect(self._show)
        self._show()

    def _show(self) -> None:
        for field in (self.server, self.password):
            self.form.setRowVisible(field, self.how.currentData() == "imap")

    def values(self) -> dict[str, str]:
        got = {"how": self.how.currentData(), "address": self.address.text().strip(), "server": self.server.text().strip(), "domains": self.domains.text().strip(), "password": self.password.text()}
        self.password.clear()
        return got

    def connect_with(self, v: dict[str, str]) -> None:
        if "@" not in v["address"]:
            raise SourceProblem("Enter your school email address.")
        domains, token = mail.domains_for(v["address"], v["domains"]), self.school.checks.control.token()
        if not domains:
            raise SourceProblem("Enter your school's domain too, such as school.edu.sg.")
        if v["how"] == "outlook":
            if not mail.outlook_ready():
                raise SourceProblem("Outlook (classic) has no account yet. Open \"Outlook (classic)\" from the Start menu, add your school account, then try again.")
        else:
            if mail.provider(v["address"]) == "microsoft":
                raise SourceProblem("This address is with Microsoft 365, which doesn't allow this way of signing in. Use Outlook (classic) instead.")
            if not v["password"]:
                raise SourceProblem("Enter the app password.")
            mail.imap(v["server"], v["address"], v["password"], ["nothing.invalid"], token)  # only to try the sign-in
            secrets.save("email", v["password"])
        c = self.school.config
        c.school_email, c.school_address, c.school_server, c.school_domains = v["how"], v["address"], v["server"], v["domains"]
        c.save()
        self.school.checks.soon()


class SchoolPage(Page):
    signed_in = Signal(str)

    def __init__(self, assistant: Assistant):
        super().__init__(assistant)
        self.school, self.checks = assistant.school, assistant.checks
        top = QHBoxLayout()
        top.addWidget(label("School", "title"))
        top.addStretch()
        self.check_button = button("Check now", self._check)
        top.addWidget(self.check_button)
        self.box.addLayout(top)
        self.note = label("", "dim", wrap=True)
        self.note.hide()
        self.box.addWidget(self.note)
        self.list = ScrollList(6)
        self.box.addWidget(self.list, 1)
        self.signed_in.connect(self._signed_in)

    # Actions
    def _check(self) -> None:
        self.check_button.setEnabled(False)
        self._say("Checking…")

        def work() -> None:
            try:
                for id in self.school.connected():
                    self.checks.check(id)
                self.signed_in.emit("")
            except Exception:  # stopped
                self.signed_in.emit("Molly is paused, so nothing was checked.")
        threading.Thread(target=work, name="school-check", daemon=True).start()

    def _say(self, text: str) -> None:
        self.note.setText(text)
        self.note.setVisible(bool(text))

    def _connect(self, id: str) -> None:
        dialog = EmailDialog(self) if id == "email" else CalendarDialog(self, id)
        dialog.exec()
        dialog.deleteLater()
        self.refresh()

    def _google(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "The client file from Google", "", "JSON (*.json)")
        if not path:
            return
        self._say("Finish signing in to Google in your browser.")

        def work() -> None:
            try:
                self.school.google.sign_in(path)
                self.checks.soon()
                self.signed_in.emit("")
            except SourceProblem as exc:
                self.signed_in.emit(str(exc))
        threading.Thread(target=work, name="google", daemon=True).start()

    def _signed_in(self, problem: str) -> None:
        self.check_button.setEnabled(True)
        self._say(problem)
        self.refresh()

    def _disconnect(self, id: str) -> None:
        self.school.disconnect(id)
        self.refresh()

    # Contents
    def refresh(self) -> None:
        place = self.list.verticalScrollBar().value()
        self.list.clear()
        on = self.school.connected()
        self.check_button.setVisible(bool(on))
        if on:
            self._work()
        self._heading("Connections")
        for id in ("edimension", "email", "myportal", "calendar"):
            self._connection(id, id in on)
        self.list.add(label(f"Times are shown in this computer's time zone ({datetime.now().astimezone():UTC%z}).", "dim", wrap=True))
        self.list.verticalScrollBar().setValue(place)

    def _heading(self, text: str) -> None:
        self.list.add(label(text, "section"))

    def _connection(self, id: str, on: bool) -> None:
        source, state = self.checks.sources[id], self.checks.state(id)
        lines, actions = [], []
        if on:
            lines.append((self.checks.freshness(id) if state["last_try"] else "Connected. The first check is on its way.", "overdue" if state["problem"] else "dim"))
            actions.append(button("Disconnect", lambda: self._disconnect(id)))
        else:
            lines.append((self.school.service(id).connect if id == "myportal" else "Not connected.", "dim"))
            actions.append(button("Connect…", lambda: self._connect(id)))
        if id == "calendar" and not self.school.google.signed_in:
            lines.append((GOOGLE_STEPS, "dim"))
            actions.insert(0, button("Sign in to Google…", self._google))
        self.list.add(Row(source.label, lines, actions))

    def _work(self) -> None:
        tasks = [t for t in self.store.tasks() if t["source"] in CALENDARS]
        self._heading("Assignments")
        for t in tasks:
            row = self.store.query("SELECT * FROM source_item WHERE task_id=?", (t["id"],))
            actions = [button("Done", lambda id=t["id"]: (self.store.set_task_done(id, True), self.assistant.emit("changed", {})))]
            if row and row[0]["link"]:
                actions.insert(0, button("Open", lambda url=row[0]["link"]: webbrowser.open(url)))
            self.list.add(Row(describe_task(t), [(row[0]["grp"] if row else "", "dim")], actions))
        if not tasks:
            self.list.add(label("No unfinished assignments.", "dim"))
        week = self.school.events(date.today(), date.today() + timedelta(days=6))
        if week:
            self._heading("Next 7 days")
            for e in week[:30]:
                self.list.add(Row(describe_event(e, True), []))
        notices = [n for n in self.checks.notices(datetime.now().astimezone() - timedelta(days=14)) if n["source"] in (*CALENDARS, "email") and not n["title"].endswith("is connected")]
        if notices:
            self._heading("What changed")
            for n in notices[:15]:
                self.list.add(Row(n["title"], [(n["detail"], "dim"), (friendly(n["created_at"]), "dim")]))
        emails = self.checks.items("source='email' AND at>=?", iso(datetime.now().astimezone() - timedelta(days=14)))
        if emails:
            self._heading("School email")
            for e in sorted(emails, key=lambda e: e["at"], reverse=True)[:25]:
                quote = e["detail"].splitlines()[0] if e["due"] else ""
                self.list.add(Row(e["title"], [(f"{e['sender']}, {friendly(e['at'])}", "dim"), (quote, "")]))
