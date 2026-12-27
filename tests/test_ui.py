"""Builds the real window without showing it, and opens every page with some data in place."""
import os
import time
import zipfile

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QMessageBox  # noqa: E402

from made_up import instagram_zip  # noqa: E402
from test_instagram import FILES, THREADS  # noqa: E402
from test_persona import chat_of  # noqa: E402

from molly.config import Config  # noqa: E402
from molly.store import Store  # noqa: E402
from molly.ui import theme  # noqa: E402
from molly.ui.app import MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    return app


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setenv("MOLLY_DATA", str(tmp_path))
    store = Store(tmp_path / "molly.db")
    window = MainWindow(store, Config())
    window.assistant.claude._command = []
    yield window
    window.whatsapp.cancel()
    window.tray.hide()
    window.deleteLater()
    app.processEvents()
    store.close()


def test_every_page_opens_empty_and_with_data(window, app):
    for name in window.by_name:
        window.go(name)
        app.processEvents()
        assert window.pages.currentWidget() is window.by_name[name] and window.nav[name].isChecked()
    window.store.create("task", title="Essay", due="2020-01-01")
    window.store.create("reminder", text="Call", due_at="2030-01-01T00:00:00.000Z", repeat="weekly")
    window.store.create("memory", text="Likes tea")
    window.store.log("action", "Did something")
    for name in window.by_name:
        window.go(name)
        app.processEvents()


def test_memory_page_adds_searches_and_undoes(window, app):
    window.go("Memory")
    page = window.by_name["Memory"]
    page.input.setText("Studio is in building 2")
    page._add()
    memory = window.store.memories()[0]
    assert memory["text"] == "Studio is in building 2"
    page.search.setText("studio nothing")
    assert page.list.box.count() == 2  # a message and the stretch
    page.search.clear()
    page.delete("memory", memory, memory["text"])
    assert not window.store.memories()
    page._undo()
    assert window.store.memories()


def test_finished_claude_work_shows_in_chat_and_on_its_page(window, app):
    window.assistant.start()
    runner = window.assistant.claude.runner
    run = runner._create("work", "Build a page", str(window.store.path.parent), window.assistant.conversation_id)
    window.go("Claude")
    runner._finish(run["id"], "done", "Built it.")
    said = lambda: [m["text"] for m in window.store.messages(window.assistant.conversation_id)]
    end = time.time() + 5
    while not said() and time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    assert "Built it." in said()[-1]
    window.go("Claude")
    window.assistant.close()


def settle(window, app):
    """Wait for background work on the chats, and for its last event to arrive."""
    end = time.time() + 10
    while time.time() < end and (window.whatsapp.busy or window.chats_page.stop_button.isVisibleTo(window.chats_page)):
        app.processEvents()
        time.sleep(0.005)
    for _ in range(3):
        app.processEvents()


def words(page):
    from PySide6.QtWidgets import QLabel
    for _ in range(3):
        QApplication.processEvents()
    return " ".join(w.text() for w in page.list.findChildren(QLabel) if w.isVisibleTo(page))


def test_choosing_conversations_and_deleting_on_the_chats_page(window, app, tmp_path, monkeypatch):
    monkeypatch.setattr(window, "_hear_note", None)
    page = window.chats_page
    window.whatsapp._hear = lambda path, token: 1 / 0
    window.show(), window.go("Chats")
    page.start(str(instagram_zip(tmp_path / "e.zip", THREADS, files=FILES)))
    settle(window, app)
    boxes = [b for b in page.list.findChildren(QCheckBox) if not b.isHidden()]
    assert [b.text() for b in boxes] == ["Mei Lin", "Jonas Quokka"] and not page.import_button.isEnabled()
    boxes[0].click()
    assert page.import_button.text() == "Import 1 conversation"
    page._import_ticked()
    settle(window, app)
    assert [r["chat"] for r in window.whatsapp.imports()] == ["Mei Lin"]
    for view in range(4):
        page.show_view(view)
        app.processEvents()
    page.show_view(2)
    assert "1 image skipped" in words(page)
    window._on_event("show_whatsapp", {"query": "lantern"})
    page.refresh()
    assert window.pages.currentWidget() is page and "lantern" in words(page)
    assert "See the Imported chats page" in window._search_whatsapp("phone", "lantern")
    page.search.clear()
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    page._typing.stop()
    page._delete(None)
    settle(window, app)
    assert not window.whatsapp.imports() and not page.learned.isVisibleTo(page)
    window.hide()


def test_personality_page_from_permission_to_deletion(window, app, tmp_path, monkeypatch):
    path = tmp_path / "w.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("WhatsApp Chat with Mei.txt", chat_of())
        z.writestr("PTT-20261225-WA0001.opus", b"x")
    window.whatsapp._hear = lambda path, token: 1 / 0
    window.whatsapp.import_export(path, window.assistant.control.token())
    page, persona = window.personality, window.assistant.persona
    window.show(), window.go("Personality")
    page.show_view(2)
    assert "off until you confirm" in words(page)
    page.show_view(0)
    page.agreed.click()
    app.processEvents()
    pick = [c for c in page.list.findChildren(QComboBox) if not c.isHidden()][0]
    pick.setCurrentIndex(pick.findData("Mei"))
    pick.activated.emit(pick.currentIndex())
    app.processEvents()
    assert persona.permission and persona.chats()[0]["molly"] == "Mei" and "Voice notes (1)" == page.tabs[1].text()
    page.show_view(1)
    page._decide(persona.notes(False)[0]["id"], "molly")
    words(page)
    assert "(1)" in " ".join(b.text() for b in page.list.findChildren(type(page.tabs[0])) if "Transcribe" in b.text() and b.isVisibleTo(page))
    page.show_view(2)
    from molly.ui.personality import learn
    page._begin(learn(window.whatsapp, persona))
    settle(window, app)
    assert page.preview.text() == persona.text("casual")
    page.fields["tone"].setText("Very dry")
    page.fields["tone"].setModified(True)
    page._edit("tone", page.fields["tone"])
    app.processEvents()
    assert "Tone: Very dry." in page.preview.text() and "Changed by you" in words(page)
    page.own.setText("quite so")
    page._add_own()
    app.processEvents()
    assert "quite so" in page.preview.text()
    page._show_style("work")
    app.processEvents()
    assert page.preview.text() == persona.text("work")
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    window.go("Chats")
    window.chats_page._delete(None)
    settle(window, app)
    assert window.chats_page.learned.isVisibleTo(window.chats_page) and persona.profile
    window.go("Personality")
    page.show_view(3)
    assert "only her voice" in words(page)
    page._delete()
    app.processEvents()
    assert persona.profile is None
    window.hide()


def test_choosing_a_voice_clip(window, app, tmp_path, monkeypatch):
    from molly import reference
    from molly.ui.personality import ClipDialog
    from molly.voice import clone
    from test_persona import NOTE_CHAT, NOTES, speech
    with zipfile.ZipFile(tmp_path / "w.zip", "w") as z:
        z.writestr("WhatsApp Chat with Mei.txt", NOTE_CHAT)
        for name, data in NOTES.items():
            z.writestr(name, data)
    monkeypatch.setattr(reference, "read_file", lambda path, rate, limit: speech(12, rate)[:int(limit * rate)])
    window.whatsapp.import_export(tmp_path / "w.zip", window.assistant.control.token())
    page, persona = window.personality, window.assistant.persona
    persona.choose(persona.chats()[0]["id"], "Mei"), persona.permit(True)
    window.show(), window.go("Personality")
    page.show_view(3)
    page._judge()
    settle(window, app)
    assert "12 seconds. Clear" in words(page)
    dialog = ClipDialog(page, reference.candidates(persona)[0])
    dialog._save()
    assert "Write down" in dialog.problem.text() and clone.saved_voice() is None
    dialog.words.setPlainText("What she says"), dialog.start.setValue(2)
    dialog._save()
    assert clone.saved_voice()["text"] == "What she says"
    window.config.voice = "custom"
    page._permit(False)
    assert window.config.voice == window.config.fallback_voice and "Voice reference" in words(page)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    page._delete_voice()
    assert clone.saved_voice() is None
    window.hide()


def test_every_phrase_in_the_guide_is_understood_without_the_model(window, monkeypatch):
    from molly.business import MetaAds
    from molly.integrations import State, Status
    monkeypatch.setattr(MetaAds, "status", lambda self: Status(State.AVAILABLE))
    from molly.router import match
    from molly.ui.guide import SAY
    understood = lambda text: match(text) or any(i.match(text, False) for i in window.assistant.services.all.values())
    assert [p for _, phrases in SAY for p in phrases if not understood(p)] == []


def test_guide_and_examples_fill_the_box_without_sending(window, app):
    window.show(), window.go("Chat")
    assert window.chat.stack.currentIndex() == 2  # an empty chat shows the start screen
    window.by_name["Guide"].try_it("list my tasks")
    app.processEvents()
    assert window.pages.currentWidget() is window.chat and window.chat.input.toPlainText() == "list my tasks"
    assert not window.store.messages(window.assistant.conversation_id)


def test_a_finished_task_folds_away(window, app):
    task = window.store.create("task", title="Essay")
    window.show(), window.go("Tasks")
    app.processEvents()
    row = window.by_name["Tasks"].list.widget().findChild(QCheckBox)
    row.setChecked(True)
    assert window.store.tasks("done")
    end = time.time() + 3
    while time.time() < end and window.by_name["Tasks"].list.widget().findChild(QCheckBox):
        app.processEvents()
        time.sleep(0.01)
    assert not window.by_name["Tasks"].list.widget().findChild(QCheckBox)


def test_an_update_waits_for_the_user(window, app, monkeypatch):
    from molly.update import Update, UpdateProblem
    installed = []
    monkeypatch.setattr(window.updater, "check", lambda: Update("abc", ["New look"]))
    monkeypatch.setattr(window.updater, "install", installed.append)
    def settle():
        end = time.time() + 3
        while time.time() < end and window._update_busy:
            app.processEvents()
            time.sleep(0.01)
    window.check_updates(), settle()
    assert window.update_button.isVisibleTo(window) and not installed
    def fail():
        raise UpdateProblem("No internet")
    monkeypatch.setattr(window.updater, "check", fail)
    window.check_updates(), settle()
    assert window.notice.text() != "No internet"  # a daily check that fails says nothing
    window.check_updates(asked=True), settle()
    assert window.notice.text() == "No internet" and window.update_ready
