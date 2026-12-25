"""Builds the real window without showing it, and opens every page with some data in place."""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication  # noqa: E402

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
