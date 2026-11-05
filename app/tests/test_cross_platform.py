import ast
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

import launch
from app import workflow_store
from app.workflow import detached_process_options

APP = Path(__file__).parents[1]
ROOT = APP.parent
SOURCES = [path for folder in ("app", "query_pipeline", "annotation_workbook_generator", "scripts", "tests")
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


@pytest.mark.parametrize("version", [(3, 9), (3, 11), (3, 15)])
def test_an_unsupported_python_gets_a_clear_message(version):
    with pytest.raises(launch.CannotStart, match="needs Python 3.12 to 3.14"):
        launch.create_environment(version=version)


def test_an_environment_made_with_an_unsupported_python_must_be_replaced(tmp_path, monkeypatch):
    (tmp_path / ".venv").mkdir()
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(launch, "python_version", lambda python: (3, 15))
    with pytest.raises(launch.CannotStart, match="made with Python 3.15"):
        launch.existing_python()


def test_the_python_version_is_read_from_the_environment():
    assert launch.python_version(Path(sys.executable)) == tuple(sys.version_info[:2])
    assert launch.python_version(Path("no-such-python")) is None


def test_the_windows_launcher_prefers_supported_pythons():
    text = (ROOT / "Start Hybrid Demo.bat").read_text(encoding="utf-8")
    assert text.index("3.13 3.12 3.14") < text.index("py -3 -c")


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


def weights_folder(tmp_path, monkeypatch, *families):
    derived = tmp_path / "derived"
    monkeypatch.setattr(launch, "EXTRACTOR", derived)
    for family in families:
        (derived / family / "ner").mkdir(parents=True)
        (derived / family / "ner/model.safetensors").write_bytes(b"x")


def test_weights_are_not_fetched_when_present(tmp_path, monkeypatch):
    weights_folder(tmp_path, monkeypatch, "gloves", "bearings")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("should not fetch"))
    launch.fetch_weights(Path("python"))


def test_missing_weights_are_fetched(tmp_path, monkeypatch):
    weights_folder(tmp_path, monkeypatch, "gloves")
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: seen.append(command) or SimpleNamespace(returncode=0))
    launch.fetch_weights(Path("python"))
    assert seen[0][-1] == "scripts/fetch_weights.py"


def test_a_failed_fetch_stops_only_without_the_glove_model(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    weights_folder(tmp_path, monkeypatch, "gloves")
    launch.fetch_weights(Path("python"))
    assert "catalog only" in capsys.readouterr().out
    shutil.rmtree(tmp_path / "derived")
    with pytest.raises(launch.CannotStart, match="glove model"):
        launch.fetch_weights(Path("python"))


def runtime_project(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "APP", tmp_path)
    derived = tmp_path / "extractor/derived"
    (derived / "gloves/ner").mkdir(parents=True)
    monkeypatch.setattr(launch, "EXTRACTOR", derived)
    (derived.parent / "config.json").write_text("{}", encoding="utf-8")
    (derived / "gloves/model.json").write_text("{}", encoding="utf-8")
    (derived / "gloves/ner/config.json").write_text("{}", encoding="utf-8")
    built = []

    def prepare(command, **kwargs):
        built.append(command)
        (tmp_path / launch.RUNTIME).mkdir(parents=True)
        (tmp_path / launch.RUNTIME / "runtime.json").write_text(str(len(built)), encoding="utf-8")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(subprocess, "run", prepare)
    return derived, built


def test_a_runtime_is_rebuilt_only_when_the_code_changes(tmp_path, monkeypatch):
    derived, built = runtime_project(tmp_path, monkeypatch)
    launch.prepare_runtime(Path("python"))
    launch.prepare_runtime(Path("python"))
    assert len(built) == 1
    (derived / "gloves/ner/config.json").write_text("{\"changed\": 1}", encoding="utf-8")
    launch.prepare_runtime(Path("python"))
    assert len(built) == 1
    (derived / "gloves/model.json").write_bytes(b"{}\r\n")
    launch.prepare_runtime(Path("python"))
    assert len(built) == 2
    assert not (tmp_path / (launch.RUNTIME + "-previous")).exists()


def test_a_runtime_from_before_this_launcher_is_rebuilt(tmp_path, monkeypatch):
    derived, built = runtime_project(tmp_path, monkeypatch)
    (tmp_path / launch.RUNTIME).mkdir(parents=True)
    (tmp_path / launch.RUNTIME / "runtime.json").write_text("old", encoding="utf-8")
    launch.prepare_runtime(Path("python"))
    assert len(built) == 1 and (tmp_path / launch.RUNTIME / "runtime.json").read_text(encoding="utf-8") == "1"


def test_a_failed_rebuild_keeps_the_old_runtime(tmp_path, monkeypatch):
    derived, built = runtime_project(tmp_path, monkeypatch)
    (tmp_path / launch.RUNTIME).mkdir(parents=True)
    (tmp_path / launch.RUNTIME / "runtime.json").write_text("old", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    with pytest.raises(launch.CannotStart):
        launch.prepare_runtime(Path("python"))
    assert (tmp_path / launch.RUNTIME / "runtime.json").read_text(encoding="utf-8") == "old"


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
