"""Updates, with made-up repositories and a made-up phone app."""
import base64
import hashlib
import json
import subprocess

import pytest

from molly.update import PhoneUpdate, Updater, UpdateProblem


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


def test_the_phone_app_is_offered_whole(tmp_path):
    build, app = tmp_path / "build", PhoneUpdate(tmp_path / "updates")
    assert app.about() is None
    build.mkdir()
    data = bytes(range(256)) * 9000
    (build / "arm.apk").write_bytes(data)
    (build / "output-metadata.json").write_text(json.dumps({"elements": [
        {"filters": [{"value": "x86_64"}], "versionCode": 7, "versionName": "0.2", "outputFile": "pc.apk"},
        {"filters": [{"value": "arm64-v8a"}], "versionCode": 7, "versionName": "0.2", "outputFile": "arm.apk"}]}))
    app.offer(build)
    about, got = app.about(), b""
    while len(got) < about["size"]:
        got += base64.b64decode(app.piece(len(got)))
    assert got == data and about["sha256"] == hashlib.sha256(data).hexdigest() and about["code"] == 7
    (app.folder / "molly-phone.apk").write_bytes(b"cut short")
    assert app.about() is None
