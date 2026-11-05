import ast
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

import launch
from app import workflow_store
from app.workflow import detached_process_options

APP = Path(__file__).parents[1]
ROOT = APP.parent
SOURCES = [path for folder in ("app", "query_pipeline", "annotation_workbook_generator", "scripts")
           for path in (APP / folder).rglob("*.py")] + [APP / "start_demo.py", APP / "launch.py"]


def calls(path):
    return [node for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(node, ast.Call)]


def test_the_app_starts_without_unix_only_modules():
    code = ("import subprocess, sys; sys.modules['fcntl'] = None; sys.modules['msvcrt'] = type(sys)('msvcrt');"
            "from app import create_app; assert create_app().test_client().get('/healthz').status_code == 200")
    subprocess.run([sys.executable, "-c", code], cwd=APP, check=True)


def test_all_text_files_are_read_and_written_as_utf8():
    for path in SOURCES:
        for call in calls(path):
            name = getattr(call.func, "attr", getattr(call.func, "id", ""))
            text_mode = (name == "open" and call.args and isinstance(call.args[-1], ast.Constant)
                         and isinstance(call.args[-1].value, str) and "b" not in call.args[-1].value)
            if name in {"read_text", "write_text"} or text_mode:
                assert any(keyword.arg == "encoding" for keyword in call.keywords), f"{path}:{call.lineno}"


def test_stored_paths_use_forward_slashes():
    for path in SOURCES:
        for call in calls(path):
            if getattr(call.func, "id", "") == "str" and call.args and isinstance(call.args[0], ast.Call):
                assert getattr(call.args[0].func, "attr", "") != "relative_to", f"{path}:{call.lineno}"


def test_no_personal_paths_in_launchers_or_instructions():
    files = ["Start Hybrid Demo.command", "Start Hybrid Demo.bat", "app/launch.py", "README.md",
             "docs/demo.md", "docs/management-review.md", "docs/hybrid/README.md", "docs/hybrid/workflow.md"]
    for name in files:
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "luketedford" not in text and "/Users/" not in text and "C:\\Users" not in text, name


def test_launchers_have_the_line_endings_their_system_needs():
    assert b"\r\n" not in (ROOT / "Start Hybrid Demo.command").read_bytes()
    assert (ROOT / "Start Hybrid Demo.bat").read_bytes().count(b"\n") == (ROOT / "Start Hybrid Demo.bat").read_bytes().count(b"\r\n")
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "*.command text eol=lf" in attributes and "*.bat text eol=crlf" in attributes


def test_a_file_lock_is_exclusive(tmp_path):
    path = tmp_path / "worker.lock"
    with path.open("ab") as first, path.open("ab") as second:
        assert workflow_store.try_lock(first)
        assert not workflow_store.try_lock(second)
    with path.open("ab") as third:
        assert workflow_store.try_lock(third)


def test_windows_locks_use_msvcrt(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(workflow_store, "fcntl", None)
    monkeypatch.setattr(workflow_store, "msvcrt", SimpleNamespace(LK_NBLCK=2, locking=lambda *args: seen.append(args[1:])), raising=False)
    with (tmp_path / "worker.lock").open("ab") as stream:
        assert workflow_store.try_lock(stream)
    assert seen == [(2, 1)]

    def refuse(*args):
        raise OSError("locked")
    monkeypatch.setattr(workflow_store, "msvcrt", SimpleNamespace(LK_NBLCK=2, locking=refuse), raising=False)
    with (tmp_path / "worker.lock").open("ab") as stream:
        assert not workflow_store.try_lock(stream)


def test_training_process_options_suit_each_system(monkeypatch):
    assert detached_process_options(windows=False) == {"start_new_session": True}
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 134217728, raising=False)
    assert detached_process_options(windows=True) == {"creationflags": 512 | 134217728}


def test_environment_python_differs_by_system():
    assert launch.environment_python(Path("venv"), windows=True) == Path("venv/Scripts/python.exe")
    assert launch.environment_python(Path("venv"), windows=False) == Path("venv/bin/python")


def test_old_python_gets_a_clear_message():
    with pytest.raises(launch.CannotStart, match="3.12 or newer"):
        launch.create_environment(version=(3, 9))


def test_a_broken_environment_is_reported_not_deleted(tmp_path, monkeypatch):
    (tmp_path / ".venv").mkdir()
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(launch, "APP", tmp_path / "app")
    with pytest.raises(launch.CannotStart, match="Delete that folder"):
        launch.existing_python()
    assert (tmp_path / ".venv").exists()


def test_requirements_install_only_when_they_change(tmp_path, monkeypatch):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("flask\n", encoding="utf-8")
    monkeypatch.setattr(launch, "REQUIREMENTS", (requirements,))
    runs = []
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: runs.append(args) or SimpleNamespace(returncode=0))
    python = launch.environment_python(tmp_path / "venv", windows=False)
    python.parent.mkdir(parents=True)
    launch.install_requirements(python)
    launch.install_requirements(python)
    assert len(runs) == 1
    requirements.write_bytes(b"flask\r\n")
    launch.install_requirements(python)
    assert len(runs) == 1
    requirements.write_text("flask\nspacy\n", encoding="utf-8")
    launch.install_requirements(python)
    assert len(runs) == 2


def test_missing_weights_say_how_to_get_them(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "APP", tmp_path)
    monkeypatch.setattr(launch, "EXTRACTOR", tmp_path / "derived")
    with pytest.raises(launch.CannotStart, match="install_weights"):
        launch.prepare_runtime(Path("python"))


def test_a_busy_port_moves_to_the_next_one(monkeypatch):
    monkeypatch.setattr(launch, "is_free", lambda port: port == 8084)
    assert launch.choose_port(8082) == 8084
    monkeypatch.setattr(launch, "is_free", lambda port: False)
    with pytest.raises(launch.CannotStart, match="all in use"):
        launch.choose_port(8082)


def test_a_running_copy_is_opened_not_started_twice(monkeypatch):
    opened = []
    monkeypatch.setattr(launch, "is_this_app", lambda port: True)
    monkeypatch.setattr(launch.webbrowser, "open", opened.append)
    monkeypatch.setattr(launch, "existing_python", lambda: pytest.fail("should not set up"))
    assert launch.start(8082, True) == 0
    assert opened == ["http://127.0.0.1:8082/demo"]
