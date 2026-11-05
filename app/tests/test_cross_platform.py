import ast
from pathlib import Path
import socket
import subprocess
import threading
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


def opens_text(call, name):
    if name != "open":
        return False
    values = [argument for argument in call.args] + [keyword.value for keyword in call.keywords if keyword.arg == "mode"]
    values += [part for value in values if isinstance(value, ast.IfExp) for part in (value.body, value.orelse)]
    modes = [value.value for value in values if isinstance(value, ast.Constant) and isinstance(value.value, str)]
    if any("b" in mode for mode in modes):
        return False
    target = call.func.value if isinstance(call.func, ast.Attribute) else None
    return not (isinstance(target, ast.Name) and target.id in {"bundle", "tarfile", "zipfile", "archive", "os", "webbrowser"})


def test_all_text_files_are_read_and_written_as_utf8():
    for path in SOURCES:
        for call in calls(path):
            name = getattr(call.func, "attr", getattr(call.func, "id", ""))
            if name in {"read_text", "write_text"} or opens_text(call, name):
                encoding = [keyword for keyword in call.keywords if keyword.arg == "encoding"]
                assert encoding and getattr(encoding[0].value, "value", "") is not None, f"{path}:{call.lineno}"


def test_the_text_check_catches_a_plain_open():
    plain = ast.parse("open(path)\npath.open()\nopen(path, 'rb')\nbundle.open(name)").body
    found = [opens_text(line.value, getattr(line.value.func, "attr", getattr(line.value.func, "id", ""))) for line in plain]
    assert found == [True, True, False, False]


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
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: ("pip" in command and runs.append(command)) or ok())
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


class Fetcher:
    def __init__(self, *families):
        self.families = set(families)

    def model_file(self, family, derived=None):
        return Path("%s.safetensors" % family) if family in self.families else None


def ok(*args, **kwargs):
    return SimpleNamespace(returncode=0, stdout="", stderr="")


def failed(*args, **kwargs):
    return SimpleNamespace(returncode=1, stdout="", stderr="")


def test_the_weights_script_decides_what_to_download(monkeypatch):
    seen = []
    monkeypatch.setattr(subprocess, "run", lambda command, **kwargs: seen.append(command) or ok())
    launch.fetch_weights(Path("python"), Fetcher("gloves", "bearings"))
    assert seen[0][-1].endswith("fetch_weights.py")


def test_a_failed_fetch_stops_only_without_the_glove_model(monkeypatch, capsys):
    monkeypatch.setattr(subprocess, "run", failed)
    launch.fetch_weights(Path("python"), Fetcher("gloves"))
    assert "catalog only" in capsys.readouterr().out
    launch.fetch_weights(Path("python"), Fetcher("gloves", "bearings"))
    assert "already on this computer" in capsys.readouterr().out
    with pytest.raises(launch.CannotStart, match="glove model"):
        launch.fetch_weights(Path("python"), Fetcher())


def runtime_project(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "APP", tmp_path)
    derived = tmp_path / "ner" / "extractor/derived"
    (derived / "gloves/ner").mkdir(parents=True)
    monkeypatch.setattr(launch, "EXTRACTOR", derived)
    monkeypatch.setattr(launch, "BUILD_SCRIPT", tmp_path / "prepare_hybrid.py")
    (tmp_path / "prepare_hybrid.py").write_text("build", encoding="utf-8")
    (derived.parent / "config.json").write_text("{}", encoding="utf-8")
    (derived / "gloves/model.json").write_text("{}", encoding="utf-8")
    (derived / "gloves/ner/config.json").write_text("{}", encoding="utf-8")
    (derived / "gloves/ner/model.safetensors").write_bytes(b"weights")
    built = []

    def prepare(command, **kwargs):
        built.append(command)
        (tmp_path / launch.RUNTIME).mkdir(parents=True)
        (tmp_path / launch.RUNTIME / "runtime.json").write_text(str(len(built)), encoding="utf-8")
        return ok()
    monkeypatch.setattr(subprocess, "run", prepare)
    fetcher = SimpleNamespace(model_file=lambda family, root: next(iter((root / family / "ner").glob("model.safetensors")), None)
                              if (root / family / "ner").is_dir() else None)
    return derived, built, fetcher


def test_a_runtime_is_rebuilt_when_code_or_weights_change(tmp_path, monkeypatch):
    derived, built, fetcher = runtime_project(tmp_path, monkeypatch)

    def rebuild():
        launch.prepare_runtime(Path("python"), fetcher)
    rebuild()
    rebuild()
    assert len(built) == 1
    (derived / "gloves/ner/config.json").write_text("{\"changed\": 1}", encoding="utf-8")
    rebuild()
    assert len(built) == 1
    (derived / "gloves/model.json").write_bytes(b"{}\r\n")
    rebuild()
    assert len(built) == 2
    (tmp_path / "prepare_hybrid.py").write_text("build differently", encoding="utf-8")
    rebuild()
    assert len(built) == 3
    (derived / "bearings/ner").mkdir(parents=True)
    (derived / "bearings/ner/model.safetensors").write_bytes(b"new bearing weights")
    rebuild()
    assert len(built) == 4
    assert not (tmp_path / (launch.RUNTIME + "-previous")).exists()


def test_a_runtime_from_before_this_launcher_is_rebuilt(tmp_path, monkeypatch):
    derived, built, fetcher = runtime_project(tmp_path, monkeypatch)
    (tmp_path / launch.RUNTIME).mkdir(parents=True)
    (tmp_path / launch.RUNTIME / "runtime.json").write_text("old", encoding="utf-8")
    launch.prepare_runtime(Path("python"), fetcher)
    assert len(built) == 1 and (tmp_path / launch.RUNTIME / "runtime.json").read_text(encoding="utf-8") == "1"


@pytest.mark.parametrize("problem", [failed, KeyboardInterrupt])
def test_a_failed_or_interrupted_rebuild_keeps_the_old_runtime(tmp_path, monkeypatch, problem):
    derived, built, fetcher = runtime_project(tmp_path, monkeypatch)
    (tmp_path / launch.RUNTIME).mkdir(parents=True)
    (tmp_path / launch.RUNTIME / "runtime.json").write_text("old", encoding="utf-8")

    def run(*args, **kwargs):
        if problem is KeyboardInterrupt:
            raise KeyboardInterrupt
        return problem()
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises((launch.CannotStart, KeyboardInterrupt)):
        launch.prepare_runtime(Path("python"), fetcher)
    assert (tmp_path / launch.RUNTIME / "runtime.json").read_text(encoding="utf-8") == "old"


def test_a_busy_port_moves_to_the_next_one(monkeypatch):
    monkeypatch.setattr(launch, "is_free", lambda port: port == 8084)
    assert launch.choose_port(8082) == 8084
    monkeypatch.setattr(launch, "is_free", lambda port: False)
    with pytest.raises(launch.CannotStart, match="all in use"):
        launch.choose_port(8082)


def test_a_port_is_free_only_when_it_can_be_bound():
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert not launch.is_free(port)
    assert launch.is_free(port)


def serve_once(reply):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()

    def answer():
        connection, _ = server.accept()
        with connection:
            connection.recv(1024)
            connection.sendall(reply)
        server.close()
    threading.Thread(target=answer, daemon=True).start()
    return server.getsockname()[1]


def test_another_program_on_the_port_is_not_mistaken_for_this_app():
    assert not launch.is_this_app(serve_once(b"SSH-2.0-OpenSSH_9.0\r\n"))
    assert not launch.is_this_app(serve_once(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nok"))
    body = b'{"backend": "hybrid"}'
    assert launch.is_this_app(serve_once(b"HTTP/1.0 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body))


def test_a_running_copy_is_found_on_its_saved_port(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "APP", tmp_path)
    (tmp_path / "instance").mkdir()
    (tmp_path / launch.PORT_FILE).write_text("8085\n", encoding="utf-8")
    monkeypatch.setattr(launch, "is_this_app", lambda port: port == 8085)
    assert launch.running_port(8082) == 8085


def test_a_running_copy_is_opened_not_started_twice(monkeypatch):
    opened = []
    monkeypatch.setattr(launch, "running_port", lambda port: 8083)
    monkeypatch.setattr(launch.webbrowser, "open", opened.append)
    monkeypatch.setattr(launch, "existing_python", lambda: pytest.fail("should not set up"))
    assert launch.start(8082, True) == 0
    assert opened == ["http://127.0.0.1:8083/demo"]


@pytest.mark.parametrize("system, machine, mac, version, expected", [
    ("Darwin", "x86_64", (14, 0), (3, 13), "Intel Macs"),
    ("Darwin", "arm64", (13, 6), (3, 13), "macOS 14"),
    ("Darwin", "arm64", (15, 1), (3, 14), None),
    ("Windows", "ARM64", None, (3, 14), "Windows on ARM"),
    ("Windows", "ARM64", None, (3, 13), None),
    ("Windows", "AMD64", None, (3, 14), None),
    ("Linux", "x86_64", None, (3, 12), None),
])
def test_unsupported_computers_are_told_before_installing(system, machine, mac, version, expected):
    problem = launch.platform_problem(system, machine, mac, version)
    assert (problem is None) if expected is None else (expected in problem)


def test_a_failed_environment_is_removed_and_explained(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "ROOT", tmp_path)
    monkeypatch.setattr(launch, "check_platform", lambda version: None)

    def broken(environment, with_pip):
        environment.mkdir()
        raise subprocess.CalledProcessError(1, "ensurepip")
    monkeypatch.setattr(launch.venv, "create", broken)
    with pytest.raises(launch.CannotStart, match="python3-venv"):
        launch.create_environment(version=(3, 13))
    assert not (tmp_path / ".venv").exists()


def test_pytorch_that_cannot_load_on_windows_points_to_the_redistributable(monkeypatch):
    monkeypatch.setattr(subprocess, "run", failed)
    assert "vc_redist" in launch.torch_problem(Path("python"), windows=True)
    monkeypatch.setattr(subprocess, "run", ok)
    assert launch.torch_problem(Path("python"), windows=True) is None


def test_reserved_windows_names_get_a_safe_export_folder():
    from app.review_exports import folder_name
    assert folder_name("Con") == "con-category" and folder_name("Gloves") == "gloves"
