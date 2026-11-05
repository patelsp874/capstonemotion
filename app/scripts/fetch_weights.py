#!/usr/bin/env python3
import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import hmac
from http.client import HTTPException, IncompleteRead
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

APP = Path(__file__).resolve().parents[1]
MANIFEST = APP / "weights.json"
ENV_FILE = APP / ".env"
DOWNLOADS = APP / "instance" / "weights-download"
DERIVED = APP / "app" / "extractor" / "derived"
LEGACY_FOLDERS = {"gloves": "ner"}
KEY_NAMES = ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
CHUNK = 1 << 20
ATTEMPTS = 8
TIMEOUT_SECONDS = 60
RETRY_STATUSES = {429, 500, 502, 503, 504}


class CannotFetch(Exception):
    pass


def _hmac(key, text):
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def signing_key(secret, date, region, service):
    key = _hmac(("AWS4" + secret).encode("utf-8"), date)
    for part in (region, service, "aws4_request"):
        key = _hmac(key, part)
    return key


def signed_headers(url, access_key, secret, region, now, extra=None, service="s3"):
    parts = urlsplit(url)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    date = stamp[:8]
    headers = {"host": parts.netloc, "x-amz-content-sha256": EMPTY_SHA256, "x-amz-date": stamp}
    headers.update({name.lower(): value for name, value in (extra or {}).items()})
    names = sorted(headers)
    canonical = "\n".join(["GET", parts.path, parts.query, "".join("%s:%s\n" % (name, headers[name].strip()) for name in names),
                           ";".join(names), EMPTY_SHA256])
    scope = "%s/%s/%s/aws4_request" % (date, region, service)
    to_sign = "\n".join(["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode("utf-8")).hexdigest()])
    signature = hmac.new(signing_key(secret, date, region, service), to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["authorization"] = "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s" % (
        access_key, scope, ";".join(names), signature)
    return headers


def env_name(line):
    name = line.partition("=")[0].strip()
    return name[len("export "):].strip() if name.startswith("export ") else name


def read_env_file(path):
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise CannotFetch("%s is not saved as plain UTF-8 text. Delete it and start again to be asked for the key." % path)
    values = {}
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if not separator or name.lstrip().startswith("#"):
            continue
        value = value.split(" #")[0].strip()
        if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
            value = value[1:-1]
        values[env_name(line)] = value
    return values


def save_keys(path, keys):
    kept = [line for line in (path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else [])
            if env_name(line) not in KEY_NAMES]
    text = "\n".join(kept + ["%s=%s" % pair for pair in keys.items()]) + "\n"
    descriptor, temporary = tempfile.mkstemp(prefix=".env-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def credentials(env_file=ENV_FILE, interactive=None):
    saved = read_env_file(env_file)
    keys = {name: os.environ.get(name) or saved.get(name) for name in KEY_NAMES}
    if all(keys.values()):
        return keys
    missing = CannotFetch("The read-only key for the model weights is missing. Ask your team for it, then add %s and %s to %s."
                          % (KEY_NAMES[0], KEY_NAMES[1], env_file))
    if not (sys.stdin.isatty() if interactive is None else interactive):
        raise missing
    print("The model weights need the team's read-only Cloudflare key. Ask a teammate for it. It is saved only on this computer.", flush=True)
    try:
        keys = {KEY_NAMES[0]: input("Access Key ID: ").strip(), KEY_NAMES[1]: getpass.getpass("Secret Access Key (hidden): ").strip()}
    except EOFError:
        raise missing from None
    if not all(keys.values()):
        raise CannotFetch("Both parts of the key are needed.")
    save_keys(env_file, keys)
    return keys


def ssl_context(windows=os.name == "nt"):
    if windows:
        return ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def object_url(manifest, key):
    return "%s/%s/%s" % (manifest["endpoint"].rstrip("/"), quote(manifest["bucket"]), quote(key))


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def key_problem(status):
    if status in (401, 403):
        return ("Cloudflare refused the key (error %d). Check that this computer's date and time are set automatically, "
                "then check the key with a teammate and fix or delete %s." % (status, ENV_FILE))
    if status == 404:
        return "The weights are not in the bucket yet (error 404). Ask whoever published them to upload the file named in weights.json."
    return "Cloudflare returned error %d. Try again in a few minutes." % status


def connection_problem(error):
    if isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError):
        return ("This computer could not check Cloudflare's secure certificate (%s). A school or antivirus network filter can cause this. "
                "Try another network, or start the app with the launcher." % getattr(error, "reason", error))
    return ("The download keeps failing (%s). Check your internet and start again. It will continue where it stopped." % error)


def fetch_chunks(url, keys, region, partial, opener=urlopen, announce=print):
    offset = partial.stat().st_size if partial.exists() else 0
    extra = {"range": "bytes=%d-" % offset} if offset else {}
    headers = signed_headers(url, keys[KEY_NAMES[0]], keys[KEY_NAMES[1]], region, datetime.now(timezone.utc), extra)
    headers.pop("host")
    with opener(Request(url, headers=headers), timeout=TIMEOUT_SECONDS, context=ssl_context()) as response:
        if offset and response.status != 206:
            offset = 0
        length = response.headers.get("Content-Length")
        total = offset + int(length) if length else None
        last_report = time.monotonic()
        try:
            stream = partial.open("ab" if offset else "wb")
        except OSError as problem:
            raise CannotFetch("Could not save the download in %s (%s)." % (partial.parent, problem))
        with stream:
            for block in iter(lambda: response.read(CHUNK), b""):
                try:
                    stream.write(block)
                except OSError as problem:
                    raise CannotFetch("Could not save the download in %s (%s). Check that the disk has free space." % (partial.parent, problem))
                offset += len(block)
                if time.monotonic() - last_report > 5:
                    announce("  %d of %d MB" % (offset >> 20, (total or offset) >> 20), flush=True)
                    last_report = time.monotonic()
        if total is not None and offset < total:
            raise IncompleteRead(b"", total - offset)


def download(manifest, entry, keys, folder=DOWNLOADS, opener=urlopen, announce=print, pause=time.sleep):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / entry["key"]
    if target.is_file() and file_digest(target) == entry["sha256"]:
        return target
    partial = folder / (entry["sha256"] + ".part")
    if shutil.disk_usage(folder).free < entry["bytes"] * 2:
        raise CannotFetch("The %s weights need about %d MB of free disk space." % (entry["family"], entry["bytes"] * 2 >> 20))
    url = object_url(manifest, entry["key"])
    for attempt in range(1, ATTEMPTS + 1):
        try:
            fetch_chunks(url, keys, manifest["region"], partial, opener, announce)
            if partial.stat().st_size >= entry["bytes"]:
                break
            raise IncompleteRead(b"", entry["bytes"] - partial.stat().st_size)
        except HTTPError as error:
            if error.code == 416:
                break
            if error.code not in RETRY_STATUSES or attempt == ATTEMPTS:
                raise CannotFetch(key_problem(error.code))
            announce("  Cloudflare is busy (error %d). Retrying (%d of %d)..." % (error.code, attempt, ATTEMPTS - 1), flush=True)
            pause(min(30, 2 ** attempt))
        except (URLError, OSError, HTTPException) as error:
            if isinstance(getattr(error, "reason", None), ssl.SSLCertVerificationError) or attempt == ATTEMPTS:
                raise CannotFetch(connection_problem(error))
            announce("  Connection dropped. Retrying (%d of %d)..." % (attempt, ATTEMPTS - 1), flush=True)
            pause(min(30, 2 ** attempt))
    if file_digest(partial) != entry["sha256"]:
        partial.unlink()
        raise CannotFetch("%s did not match its checksum, so it was removed. Start again to download it fresh." % entry["key"])
    os.replace(partial, target)
    return target


def model_file(family, derived=None):
    derived = derived or DERIVED
    for folder in [family + "/ner"] + ([LEGACY_FOLDERS[family]] if family in LEGACY_FOLDERS else []):
        candidate = derived / folder / "model.safetensors"
        if candidate.is_file():
            return candidate
    return None


def is_installed(entry, derived=None):
    found = model_file(entry["family"], derived)
    return bool(found) and file_digest(found) == entry["model_sha256"]


def install(entry, archive):
    done = subprocess.run([sys.executable, "-m", "app.extractor.install_weights", str(archive), "--sha256", entry["sha256"],
                           "--family", entry["family"]], cwd=APP, env={**os.environ, "PYTHONUTF8": "1"})
    if done.returncode:
        raise CannotFetch("Installing the %s weights failed. Read the message above. The download is kept, so starting again won't download it twice." % entry["family"])
    archive.unlink()


def fetch_missing(families=None):
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    missing = [entry for entry in manifest["files"] if (not families or entry["family"] in families) and not is_installed(entry)]
    if not missing:
        print("The model weights are installed and up to date.", flush=True)
        return
    keys = credentials()
    for entry in missing:
        print("Downloading the %s weights..." % entry["family"], flush=True)
        install(entry, download(manifest, entry, keys))


def main():
    parser = argparse.ArgumentParser(description="Download any missing or outdated model weights from the team's Cloudflare storage.")
    parser.add_argument("--family", action="append")
    args = parser.parse_args()
    try:
        fetch_missing(args.family)
    except CannotFetch as problem:
        print("\n%s" % problem, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
