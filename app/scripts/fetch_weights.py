#!/usr/bin/env python3
import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import hmac
from http.client import HTTPException
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

APP = Path(__file__).resolve().parents[1]
MANIFEST = APP / "weights.json"
ENV_FILE = APP / ".env"
DOWNLOADS = APP / "instance" / "weights-download"
DERIVED = APP / "app" / "extractor" / "derived"
KEY_NAMES = ("R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
CHUNK = 1 << 20
ATTEMPTS = 8
TIMEOUT_SECONDS = 60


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


def read_env_file(path):
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            name, separator, value = line.partition("=")
            if separator and not name.lstrip().startswith("#"):
                values[name.strip()] = value.strip().strip("'\"")
    return values


def save_keys(path, keys):
    kept = [line for line in (path.read_text(encoding="utf-8").splitlines() if path.is_file() else [])
            if line.partition("=")[0].strip() not in KEY_NAMES]
    path.write_text("\n".join(kept + ["%s=%s" % pair for pair in keys.items()]) + "\n", encoding="utf-8")
    path.chmod(0o600)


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


def ssl_context():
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


RETRY_STATUSES = {429, 500, 502, 503, 504}


def key_problem(status):
    if status in (401, 403):
        return ("Cloudflare refused the key (error %d). Check that this computer's date and time are set automatically, "
                "then check the key with a teammate and fix or delete %s." % (status, ENV_FILE))
    return "Cloudflare returned error %d. Try again in a few minutes." % status


def connection_problem(error):
    if isinstance(getattr(error, "reason", error), ssl.SSLCertVerificationError):
        return ("The secure connection could not be checked because this Python has no certificate list. "
                "Start the app with the launcher, which uses its own, or on a Mac run Install Certificates in the Python folder.")
    return ("The download keeps failing (%s). Check your internet and start again. It will continue where it stopped." % error)


def fetch_chunks(url, keys, region, partial, opener=urlopen, announce=print):
    offset = partial.stat().st_size if partial.exists() else 0
    extra = {"range": "bytes=%d-" % offset} if offset else {}
    headers = signed_headers(url, keys[KEY_NAMES[0]], keys[KEY_NAMES[1]], region, datetime.now(timezone.utc), extra)
    headers.pop("host")
    with opener(Request(url, headers=headers), timeout=TIMEOUT_SECONDS, context=ssl_context()) as response:
        if offset and response.status != 206:
            offset = 0
        total = offset + int(response.headers.get("Content-Length") or 0)
        last_report = time.monotonic()
        with partial.open("ab" if offset else "wb") as stream:
            for block in iter(lambda: response.read(CHUNK), b""):
                stream.write(block)
                offset += len(block)
                if time.monotonic() - last_report > 5:
                    announce("  %d of %d MB" % (offset >> 20, total >> 20), flush=True)
                    last_report = time.monotonic()


def download(manifest, entry, keys, folder=DOWNLOADS, opener=urlopen, announce=print, pause=time.sleep):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / entry["key"]
    partial = folder / (entry["key"] + ".part")
    url = object_url(manifest, entry["key"])
    for attempt in range(1, ATTEMPTS + 1):
        try:
            fetch_chunks(url, keys, manifest["region"], partial, opener, announce)
            break
        except HTTPError as error:
            if error.code == 416:
                break
            if error.code not in RETRY_STATUSES or attempt == ATTEMPTS:
                raise CannotFetch(key_problem(error.code))
            announce("  Cloudflare is busy (error %d). Retrying (%d of %d)..." % (error.code, attempt, ATTEMPTS - 1), flush=True)
            pause(min(30, 2 ** attempt))
        except (URLError, OSError, HTTPException) as error:
            if isinstance(getattr(error, "reason", None), ssl.SSLCertVerificationError):
                raise CannotFetch(connection_problem(error))
            if attempt == ATTEMPTS:
                raise CannotFetch(connection_problem(error))
            announce("  Connection dropped. Retrying (%d of %d)..." % (attempt, ATTEMPTS - 1), flush=True)
            pause(min(30, 2 ** attempt))
    if file_digest(partial) != entry["sha256"]:
        partial.unlink()
        raise CannotFetch("%s did not match its checksum, so it was removed. Start again to download it fresh." % entry["key"])
    os.replace(partial, target)
    return target


def is_installed(family, derived=DERIVED):
    return (derived / family / "ner" / "model.safetensors").is_file()


def install(entry, archive):
    done = subprocess.run([sys.executable, "-m", "app.extractor.install_weights", str(archive), "--sha256", entry["sha256"],
                           "--family", entry["family"]], cwd=APP, env={**os.environ, "PYTHONUTF8": "1"})
    if done.returncode:
        raise CannotFetch("Installing the %s weights failed. Read the message above." % entry["family"])
    archive.unlink()


def fetch_missing(families=None):
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    missing = [entry for entry in manifest["files"] if (not families or entry["family"] in families) and not is_installed(entry["family"])]
    if not missing:
        print("The model weights are already installed.", flush=True)
        return
    keys = credentials()
    for entry in missing:
        print("Downloading the %s weights..." % entry["family"], flush=True)
        install(entry, download(manifest, entry, keys))


def main():
    parser = argparse.ArgumentParser(description="Download any missing model weights from the team's Cloudflare storage.")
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
