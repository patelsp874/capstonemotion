import argparse
import hashlib
import os
from pathlib import Path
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
RUNTIME = "instance/hybrid-demo"
STORAGE = "instance/hybrid-workflow"
MINIMUM_PYTHON = (3, 12)
NEWEST_PYTHON = (3, 14)
FIRST_PORT = 8082
PORTS_TO_TRY = 20
STARTUP_SECONDS = 600


class CannotStart(Exception):
    pass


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
        return python
    return None


def create_environment(version=None):
    version = version or sys.version_info
    if not supported(version):
        raise CannotStart("The app needs %s, and this is Python %d.%d. Install Python %d.%d from https://www.python.org/downloads/ and start again."
                          % (supported_range(), version[0], version[1], *NEWEST_PYTHON))
    environment = ROOT / ".venv"
    print("Creating a Python %d.%d environment in %s..." % (version[0], version[1], environment), flush=True)
    venv.create(environment, with_pip=True)
    return environment_python(environment)


def requirements_digest():
    digest = hashlib.sha256()
    for path in REQUIREMENTS:
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def install_requirements(python):
    stamp = python.parent.parent / ".requirements-sha256"
    wanted = requirements_digest()
    if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == wanted:
        return
    print("Installing dependencies. The first time takes several minutes and needs internet...", flush=True)
    if subprocess.run([str(python), "-m", "pip", "install", "-r", str(REQUIREMENTS[-1])]).returncode:
        raise CannotStart("Installing dependencies failed. Read the pip message above, fix it, and start again.")
    stamp.write_text(wanted + "\n", encoding="utf-8")


def has_weights(*folders):
    return any((EXTRACTOR / folder / "model.safetensors").is_file() for folder in folders)


def fetch_weights(python):
    if has_weights("gloves/ner", "ner") and has_weights("bearings/ner"):
        return
    if subprocess.run([str(python), "-B", "scripts/fetch_weights.py"], cwd=APP, env=child_environment()).returncode:
        if not has_weights("gloves/ner", "ner"):
            raise CannotStart("The app can't start without the glove model weights.")
        print("Warning: no bearing model weights, so ball bearings use the catalog only.", flush=True)


def source_digest():
    digest = hashlib.sha256()
    files = [EXTRACTOR.parent / "config.json"] + [path for path in EXTRACTOR.rglob("*.json") if "ner" not in path.parts and "ner-reviewed" not in path.parts]
    for path in sorted(files):
        digest.update(path.relative_to(EXTRACTOR.parent).as_posix().encode("utf-8"))
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def build_runtime(python, stamp, wanted):
    print("Preparing the model runtime. This takes about a minute...", flush=True)
    if subprocess.run([str(python), "-B", "scripts/prepare_hybrid.py", "--output", RUNTIME], cwd=APP, env=child_environment()).returncode:
        raise CannotStart("Preparing the model runtime failed. Read the message above, fix it, and start again.")
    stamp.write_text(wanted + "\n", encoding="utf-8")


def prepare_runtime(python):
    runtime, stamp = APP / RUNTIME, APP / (RUNTIME + ".source")
    wanted = source_digest()
    if not (runtime / "runtime.json").is_file():
        return build_runtime(python, stamp, wanted)
    if stamp.is_file() and stamp.read_text(encoding="utf-8").strip() == wanted:
        return None
    print("The code changed since this runtime was built, so it needs rebuilding.", flush=True)
    previous = APP / (RUNTIME + "-previous")
    shutil.rmtree(previous, ignore_errors=True)
    try:
        runtime.rename(previous)
    except OSError as problem:
        raise CannotStart("Could not replace the old runtime (%s). Close any other copy of the app and start again." % problem)
    try:
        build_runtime(python, stamp, wanted)
    except CannotStart:
        previous.rename(runtime)
        raise
    shutil.rmtree(previous, ignore_errors=True)
    return None


def child_environment():
    return {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "TOKENIZERS_PARALLELISM": "false",
            "OMP_NUM_THREADS": "4", "MKL_NUM_THREADS": "4"}


def is_this_app(port, timeout=2):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/healthz" % port, timeout=timeout) as response:
            return response.read().strip() == b"ok"
    except (OSError, urllib.error.URLError):
        return False


def is_free(port):
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


def choose_port(first):
    for port in range(first, first + PORTS_TO_TRY):
        if is_free(port):
            return port
    raise CannotStart("Ports %d to %d are all in use." % (first, first + PORTS_TO_TRY - 1))


def page(port):
    return "http://127.0.0.1:%d/demo" % port


def open_when_ready(port, process):
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline and process.poll() is None:
        if is_this_app(port):
            print("Open %s in your browser. Press Control-C here to stop." % page(port), flush=True)
            webbrowser.open(page(port))
            return
        time.sleep(1)


def start(first_port, open_browser):
    if is_this_app(first_port):
        print("Already running at %s" % page(first_port), flush=True)
        if open_browser:
            webbrowser.open(page(first_port))
        return 0
    python = existing_python() or create_environment()
    install_requirements(python)
    fetch_weights(python)
    prepare_runtime(python)
    port = choose_port(first_port)
    print("Loading the models...", flush=True)
    process = subprocess.Popen([str(python), "-B", "start_demo.py", "--runtime-dir", RUNTIME, "--storage-dir", STORAGE, "--port", str(port)],
                               cwd=APP, env=child_environment())
    if open_browser:
        threading.Thread(target=open_when_ready, args=(port, process), daemon=True).start()
    try:
        return process.wait()
    except KeyboardInterrupt:
        process.terminate()
        return process.wait()


def main():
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
