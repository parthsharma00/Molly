"""Updates, with made-up repositories and a made-up phone app."""
import base64
import hashlib
import json
import subprocess
import threading

import pytest

from molly import update as update_module
from molly.update import PIECE, PhoneUpdate, Updater, UpdateProblem


def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
                   cwd=folder, check=True, capture_output=True)


def publish(folder, message, **files):
    for name, text in files.items():
        path = folder / "molly" / "ui" / f"{name}.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", message)


@pytest.fixture
def copies(tmp_path):
    """A published repository and an installed copy of it."""
    source, installed = tmp_path / "source", tmp_path / "installed"
    source.mkdir()
    git(source, "init", "-qb", "main")
    publish(source, "First", app="VERSION = 1\n", __init__="")
    git(tmp_path, "clone", "-q", str(source), str(installed))
    return source, installed


def version(installed):
    return (installed / "molly" / "ui" / "app.py").read_text()


def test_nothing_new_then_an_update_that_installs(copies):
    source, installed = copies
    updater = Updater(installed)
    assert updater.check() is None
    publish(source, "Add the ribbon", app="VERSION = 2\n")
    update = updater.check()
    assert update.changes == ["Add the ribbon"] and "1" in version(installed)  # looking installs nothing
    updater.install(update)
    assert "2" in version(installed) and updater.check() is None


def test_a_version_that_cannot_start_is_undone(copies):
    source, installed = copies
    publish(source, "Broken", app="raise RuntimeError('no')\n")
    updater = Updater(installed)
    with pytest.raises(UpdateProblem, match="kept the one you have"):
        updater.install(updater.check())
    assert "VERSION = 1" in version(installed)


def test_changed_files_and_separate_histories_are_left_alone(copies):
    source, installed = copies
    publish(source, "New", app="VERSION = 2\n")
    updater = Updater(installed)
    update = updater.check()
    (installed / "molly" / "ui" / "app.py").write_text("mine\n")
    with pytest.raises(UpdateProblem, match="nothing was updated"):
        updater.install(update)
    assert version(installed) == "mine\n"
    publish(installed, "My own work")
    with pytest.raises(UpdateProblem, match="changes of its own"):
        updater.check()


def test_no_repository_and_no_connection_are_explained(tmp_path, copies):
    with pytest.raises(UpdateProblem):
        Updater(tmp_path).check()
    source, installed = copies
    source.rename(tmp_path / "gone")
    with pytest.raises(UpdateProblem, match="couldn't reach GitHub"):
        Updater(installed).check()


def finished_build(folder, code, data):
    folder.mkdir(exist_ok=True)
    (folder / "arm.apk").write_bytes(data)
    (folder / "output-metadata.json").write_text(json.dumps({"elements": [
        {"filters": [{"value": "x86_64"}], "versionCode": code, "versionName": "0.2", "outputFile": "pc.apk"},
        {"filters": [{"value": "arm64-v8a"}], "versionCode": code, "versionName": "0.2", "outputFile": "arm.apk"}]}))
    return folder


def test_the_phone_app_is_offered_whole(tmp_path):
    app = PhoneUpdate(tmp_path / "updates")
    assert app.about() is None
    data = bytes(range(256)) * 9000
    app.offer(finished_build(tmp_path / "build", 7, data))
    about, got = app.about(), b""
    while len(got) < about["size"]:
        got += base64.b64decode(app.piece(about["sha256"], len(got)))
    assert got == data and about["sha256"] == hashlib.sha256(data).hexdigest() and about["code"] == 7
    (app.folder / "molly-phone.apk").write_bytes(b"cut short")
    assert app.about() is None
    assert app.piece(about["sha256"], 0) is None


def test_an_older_or_different_build_does_not_replace_the_offered_one(tmp_path):
    app, build = PhoneUpdate(tmp_path / "updates"), tmp_path / "build"
    offered = app.offer(finished_build(build, 7, b"seven"))
    assert app.offer(build) == offered  # the same build again is fine
    with pytest.raises(UpdateProblem, match="newer than build 6"):
        app.offer(finished_build(build, 6, b"six"))
    with pytest.raises(UpdateProblem, match="different build 7"):
        app.offer(finished_build(build, 7, b"other"))
    assert app.about() == offered and base64.b64decode(app.piece(offered["sha256"], 0)) == b"seven"
    assert not (app.folder / "molly-phone.new").exists()
    assert app.offer(finished_build(build, 8, b"eight"))["code"] == 8


def test_places_outside_the_file_are_refused(tmp_path):
    app = PhoneUpdate(tmp_path / "updates")
    about = app.offer(finished_build(tmp_path / "build", 7, b"seven"))
    for offset in (-1, 5, 10**12):
        with pytest.raises(ValueError):
            app.piece(about["sha256"], offset)


def test_a_build_replaced_while_it_is_read_is_never_mixed(tmp_path, monkeypatch):
    app, build = PhoneUpdate(tmp_path / "updates"), tmp_path / "build"
    old = app.offer(finished_build(build, 7, b"a" * (PIECE + 9)))
    finished_build(build, 8, b"b" * (PIECE + 9))
    look, looks = app.about, []

    def about():  # the new build arrives just after the first look
        found = look()
        looks.append(found)
        if len(looks) == 1:
            PhoneUpdate(app.folder).offer(build)
        return found
    monkeypatch.setattr(app, "about", about)
    assert app.piece(old["sha256"], PIECE) is None


def test_a_build_waits_for_the_phone_to_finish_a_piece(tmp_path, monkeypatch):
    app, build = PhoneUpdate(tmp_path / "updates"), tmp_path / "build"
    old = app.offer(finished_build(build, 7, b"seven"))
    finished_build(build, 8, b"eight")
    reading = open(app.folder / "molly-phone.apk", "rb")
    with monkeypatch.context() as quick:
        quick.setattr(update_module.time, "sleep", lambda s: None)
        with pytest.raises(UpdateProblem, match="in use"):
            app.offer(build)
    assert app.about() == old  # still offered, and still whole
    threading.Timer(0.3, reading.close).start()
    assert app.offer(build) == app.about() and app.about()["code"] == 8
