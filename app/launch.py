import argparse
import hashlib
from http.client import HTTPException
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import venv
import webbrowser

APP = Path(__file__).resolve().parent
ROOT = APP.parent
REQUIREMENTS = (APP / "requirements.txt", APP / "requirements-hybrid.txt")
EXTRACTOR = APP / "app" / "extractor" / "derived"
BUILD_SCRIPT = APP / "scripts" / "prepare_hybrid.py"
FETCH_SCRIPT = APP / "scripts" / "fetch_weights.py"
RUNTIME = "instance/hybrid-demo"
STORAGE = "instance/hybrid-workflow"
PORT_FILE = "instance/demo-port"
MINIMUM_PYTHON = (3, 12)
NEWEST_PYTHON = (3, 14)
NEWEST_WINDOWS_ARM_PYTHON = (3, 13)
MINIMUM_MACOS = (14, 0)
FIRST_PORT = 8082
PORTS_TO_TRY = 20
STARTUP_SECONDS = 600
LONG_PATH_WARNING = 60
VISUAL_CPP_URL = "https://aka.ms/vs/17/release/vc_redist.%s.exe"


class CannotStart(Exception):
    pass


def load_fetcher():
    spec = importlib.util.spec_from_file_location("fetch_weights", FETCH_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def environment_python(environment, windows=os.name == "nt"):
    return environment / ("Scripts/python.exe" if windows else "bin/python")


def python_version(python):
    try:
        done = subprocess.run([str(python), "-c", "import sys; print('%d.%d' % sys.version_info[:2])"], capture_output=True, text=True)
    except OSError:
        return None
    if done.returncode:
        return None
    return tuple(int(part) for part in done.stdout.strip().split("."))


def supported(version):
    return MINIMUM_PYTHON <= tuple(version[:2]) <= NEWEST_PYTHON


def supported_range():
    return "Python %d.%d to %d.%d" % (*MINIMUM_PYTHON, *NEWEST_PYTHON)


def platform_problem(system, machine, mac_version, version):
    machine = machine.lower()
    if system == "Darwin" and machine != "arm64":
        return ("PyTorch no longer supports Intel Macs, so this app can't run here. On an Apple Silicon Mac running under Rosetta, "
                "install the Apple Silicon (universal) Python from https://www.python.org/downloads/ instead.")
    if system == "Darwin" and mac_version and mac_version < MINIMUM_MACOS:
        return "This app needs macOS %d or newer. Update macOS in System Settings, then start again." % MINIMUM_MACOS[0]
    if system == "Windows" and machine in ("arm64", "aarch64") and tuple(version[:2]) > NEWEST_WINDOWS_ARM_PYTHON:
        return ("PyTorch has no Python %d.%d build for Windows on ARM yet. Install Python %d.%d from https://www.python.org/downloads/ and start again."
                % (version[0], version[1], *NEWEST_WINDOWS_ARM_PYTHON))
    return None


def mac_version():
    release = platform.mac_ver()[0]
    return tuple(int(part) for part in release.split(".")[:2]) if release else None


def check_platform(version):
    problem = platform_problem(platform.system(), platform.machine(), mac_version(), version)
    if problem:
        raise CannotStart(problem)


def existing_python():
    for environment in (ROOT / ".venv", APP / ".venv"):
        if not environment.exists():
            continue
        python = environment_python(environment)
        version = python_version(python)
        if version is None:
            raise CannotStart("%s was made on another computer or is broken. Delete that folder and start again." % environment)
        if not supported(version):
            raise CannotStart("%s was made with Python %d.%d, but the app needs %s. Delete that folder and start again."
                              % (environment, version[0], version[1], supported_range()))
        check_platform(version)
        return python
    return None


def create_environment(version=None):
    version = version or sys.version_info
    if not supported(version):
        raise CannotStart("The app needs %s, and this is Python %d.%d. Install Python %d.%d from https://www.python.org/downloads/ and start again."
                          % (supported_range(), version[0], version[1], *NEWEST_PYTHON))
    check_platform(version)
    environment = ROOT / ".venv"
    print("Creating a Python %d.%d environment in %s..." % (version[0], version[1], environment), flush=True)
    try:
        venv.create(environment, with_pip=True)
    except (OSError, subprocess.CalledProcessError) as problem:
        shutil.rmtree(environment, ignore_errors=True)
        raise CannotStart("Creating the Python environment failed (%s). On Linux, install the python3-venv package. "
                          "Otherwise reinstall Python from https://www.python.org/downloads/ and start again." % problem)
    return environment_python(environment)


def requirements_digest():
    digest = hashlib.sha256()
    for path in REQUIREMENTS:
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def torch_problem(python, windows=os.name == "nt"):
    done = subprocess.run([str(python), "-c", "import torch"], capture_output=True, text=True)
    if not done.returncode:
        return None
    if windows:
        architecture = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
        return ("PyTorch installed but can't load. Install the Microsoft Visual C++ Redistributable from %s, then start again."
                % (VISUAL_CPP_URL % architecture))
    return "PyTorch installed but can't load:\n%s" % done.stderr.strip()[-600:]


def install_requirements(python):
    stamp = python.parent.parent / ".requirements-sha256"
    wanted = requirements_digest()
    if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == wanted:
        return
    print("Installing dependencies. The first time takes several minutes and needs internet...", flush=True)
    if subprocess.run([str(python), "-m", "pip", "install", "-r", str(REQUIREMENTS[-1])]).returncode:
        raise CannotStart("Installing dependencies failed. Read the pip message above, fix it, and start again.")
    problem = torch_problem(python)
    if problem:
        raise CannotStart(problem)
    stamp.write_text(wanted + "\n", encoding="utf-8")


def fetch_weights(python, fetcher):
    if subprocess.run([str(python), "-B", str(FETCH_SCRIPT)], cwd=APP, env=child_environment()).returncode:
        if not fetcher.model_file("gloves", EXTRACTOR):
            raise CannotStart("The app can't start without the glove model weights.")
        if not fetcher.model_file("bearings", EXTRACTOR):
            print("Warning: no bearing model weights, so ball bearings use the catalog only.", flush=True)
        else:
            print("Warning: the model weights could not be updated, so the copies already on this computer are used.", flush=True)


def source_digest(fetcher):
    digest = hashlib.sha256()
    files = [EXTRACTOR.parent / "config.json", BUILD_SCRIPT] + [
        path for path in EXTRACTOR.rglob("*.json") if not {"ner", "ner-reviewed"} & set(path.relative_to(EXTRACTOR).parts)]
    for path in sorted(files):
        digest.update(path.relative_to(APP).as_posix().encode("utf-8"))
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    for family in ("gloves", "bearings"):
        model = fetcher.model_file(family, EXTRACTOR)
        stat = model.stat() if model else None
        digest.update(("%s:%s:%s:%s" % (family, model and model.relative_to(EXTRACTOR).as_posix(),
                                        stat and stat.st_size, stat and stat.st_mtime_ns)).encode("utf-8"))
    return digest.hexdigest()


def build_runtime(python, stamp, wanted):
    print("Preparing the model runtime. This takes about a minute...", flush=True)
    if subprocess.run([str(python), "-B", "scripts/prepare_hybrid.py", "--output", RUNTIME], cwd=APP, env=child_environment()).returncode:
        raise CannotStart("Preparing the model runtime failed. Read the message above, fix it, and start again.")
    stamp.write_text(wanted + "\n", encoding="utf-8")


def prepare_runtime(python, fetcher):
    runtime, stamp = APP / RUNTIME, APP / (RUNTIME + ".source")
    wanted = source_digest(fetcher)
    if not (runtime / "runtime.json").is_file():
        return build_runtime(python, stamp, wanted)
    if stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == wanted:
        return None
    print("The code or model weights changed since this runtime was built, so it needs rebuilding.", flush=True)
    previous = APP / (RUNTIME + "-previous")
    shutil.rmtree(previous, ignore_errors=True)
    try:
        runtime.rename(previous)
    except OSError as problem:
        raise CannotStart("Could not replace the old runtime (%s). Close any other copy of the app and start again." % problem)
    try:
        build_runtime(python, stamp, wanted)
    except BaseException:
        if not runtime.exists():
            previous.rename(runtime)
        raise
    shutil.rmtree(previous, ignore_errors=True)
    return None


def child_environment():
    return {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "TOKENIZERS_PARALLELISM": "false",
            "OMP_NUM_THREADS": "4", "MKL_NUM_THREADS": "4"}


def is_this_app(port, timeout=2):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/extract/health" % port, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8")).get("backend") == "hybrid"
    except (OSError, urllib.error.URLError, HTTPException, ValueError, AttributeError):
        return False


def is_free(port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def choose_port(first):
    for port in range(first, first + PORTS_TO_TRY):
        if is_free(port):
            return port
    raise CannotStart("Ports %d to %d are all in use." % (first, first + PORTS_TO_TRY - 1))


def running_port(first):
    saved = APP / PORT_FILE
    candidates = [first]
    if saved.is_file() and saved.read_text(encoding="utf-8").strip().isdigit():
        candidates.insert(0, int(saved.read_text(encoding="utf-8").strip()))
    return next((port for port in candidates if is_this_app(port)), None)


def page(port):
    return "http://127.0.0.1:%d/demo" % port


def warn_about_long_paths(windows=os.name == "nt"):
    if not windows or len(str(APP)) <= LONG_PATH_WARNING:
        return
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            if winreg.QueryValueEx(key, "LongPathsEnabled")[0]:
                return
    except OSError:
        pass
    print("Warning: this folder's path is long, and Windows limits paths to 260 characters, so training a model may fail. "
          "Move the project closer to the drive, for example C:\\capstone, or turn on long paths in the Python installer.", flush=True)


def open_when_ready(port, process):
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline and process.poll() is None:
        if is_this_app(port):
            print("Open %s in your browser. Press Control-C here to stop." % page(port), flush=True)
            webbrowser.open(page(port))
            return
        time.sleep(1)


def start(first_port, open_browser):
    running = running_port(first_port)
    if running:
        print("Already running at %s" % page(running), flush=True)
        if open_browser:
            webbrowser.open(page(running))
        return 0
    warn_about_long_paths()
    python = existing_python() or create_environment()
    install_requirements(python)
    fetcher = load_fetcher()
    fetch_weights(python, fetcher)
    prepare_runtime(python, fetcher)
    port = choose_port(first_port)
    (APP / PORT_FILE).write_text("%d\n" % port, encoding="utf-8")
    print("Loading the models...", flush=True)
    process = subprocess.Popen([str(python), "-B", "start_demo.py", "--runtime-dir", RUNTIME, "--storage-dir", STORAGE, "--port", str(port)],
                               cwd=APP, env=child_environment())
    if open_browser:
        threading.Thread(target=open_when_ready, args=(port, process), daemon=True).start()
    try:
        return process.wait()
    except KeyboardInterrupt:
        try:
            process.wait(timeout=10)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            process.terminate()
        return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="Set up and start the attribute extractor on this computer.")
    parser.add_argument("--port", type=int, default=FIRST_PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        return start(args.port, not args.no_browser)
    except CannotStart as problem:
        print("\n%s" % problem, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
