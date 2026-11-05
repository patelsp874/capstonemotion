from datetime import datetime, timezone
from email.message import Message
import hashlib
from http.client import IncompleteRead
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from types import SimpleNamespace
import ssl
from urllib.error import HTTPError, URLError

import pytest

APP = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("fetch_weights", APP / "scripts/fetch_weights.py")
fetch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fetch)

KEYS = {fetch.KEY_NAMES[0]: "id", fetch.KEY_NAMES[1]: "secret"}
CONTENT = b"weights" * 1000
ENTRY = {"family": "gloves", "key": "gloves-ner.zip", "sha256": hashlib.sha256(CONTENT).hexdigest(), "bytes": len(CONTENT),
         "model_sha256": hashlib.sha256(b"model").hexdigest()}
MANIFEST = {"endpoint": "https://account.r2.cloudflarestorage.com", "bucket": "bucket", "region": "auto", "files": [ENTRY]}


class Response(io.BytesIO):
    def __init__(self, body, status=200):
        super().__init__(body)
        self.status = status
        self.headers = {"Content-Length": str(len(body))}


def quiet(*args, **kwargs):
    pass


def test_signature_matches_the_published_aws_example():
    now = datetime(2013, 5, 24, tzinfo=timezone.utc)
    headers = fetch.signed_headers("https://examplebucket.s3.amazonaws.com/test.txt", "AKIAIOSFODNN7EXAMPLE",
                                   "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "us-east-1", now, {"Range": "bytes=0-9"})
    assert headers["authorization"] == (
        "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")


def test_the_manifest_lists_every_family_with_a_checksum():
    manifest = json.loads((APP / "weights.json").read_text(encoding="utf-8"))
    assert {entry["family"] for entry in manifest["files"]} == {"gloves", "bearings"}
    assert all(len(entry["sha256"]) == 64 for entry in manifest["files"])
    assert manifest["endpoint"].startswith("https://")


@pytest.mark.skipif(shutil.which("git") is None or not (APP.parent / ".git").exists(), reason="needs a git checkout")
def test_the_key_file_is_ignored_by_git():
    assert subprocess.run(["git", "check-ignore", "-q", "app/.env"], cwd=APP.parent).returncode == 0


def test_keys_are_not_in_the_manifest():
    assert "SECRET" not in (APP / "weights.json").read_text(encoding="utf-8").upper()


def test_keys_come_from_the_environment_first(tmp_path, monkeypatch):
    monkeypatch.setenv(fetch.KEY_NAMES[0], "from-env")
    monkeypatch.setenv(fetch.KEY_NAMES[1], "secret-env")
    assert fetch.credentials(tmp_path / ".env", interactive=False)[fetch.KEY_NAMES[0]] == "from-env"


def test_keys_are_read_from_the_saved_file(tmp_path, monkeypatch):
    for name in fetch.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("# note\nOTHER=1\n%s=abc\n%s='def'\n" % fetch.KEY_NAMES, encoding="utf-8")
    assert fetch.credentials(env, interactive=False) == {fetch.KEY_NAMES[0]: "abc", fetch.KEY_NAMES[1]: "def"}


def test_a_missing_key_without_a_person_says_what_to_do(tmp_path, monkeypatch):
    for name in fetch.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(fetch.CannotFetch, match="read-only key"):
        fetch.credentials(tmp_path / ".env", interactive=False)


def test_a_prompted_key_is_saved_and_other_settings_kept(tmp_path, monkeypatch):
    for name in fetch.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("OTHER=1\n", encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda prompt: "typed-id")
    monkeypatch.setattr(fetch.getpass, "getpass", lambda prompt: "typed-secret")
    assert fetch.credentials(env, interactive=True)[fetch.KEY_NAMES[1]] == "typed-secret"
    saved = fetch.read_env_file(env)
    assert saved == {"OTHER": "1", fetch.KEY_NAMES[0]: "typed-id", fetch.KEY_NAMES[1]: "typed-secret"}


def test_a_download_is_verified_and_moved_into_place(tmp_path):
    target = fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, lambda *args, **kwargs: Response(CONTENT), quiet)
    assert target.read_bytes() == CONTENT and not (tmp_path / (ENTRY["sha256"] + ".part")).exists()


def test_a_dropped_connection_continues_where_it_stopped(tmp_path):
    requests = []

    def opener(request, **kwargs):
        requests.append(request.get_header("Range"))
        if len(requests) == 1:
            (tmp_path / (ENTRY["sha256"] + ".part")).write_bytes(CONTENT[:100])
            raise URLError("dropped")
        return Response(CONTENT[100:], 206)
    target = fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, opener, quiet, pause=quiet)
    assert requests == [None, "bytes=100-"] and target.read_bytes() == CONTENT


def test_a_server_that_ignores_resume_starts_over(tmp_path):
    (tmp_path / (ENTRY["sha256"] + ".part")).write_bytes(b"old")
    target = fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, lambda *args, **kwargs: Response(CONTENT, 200), quiet)
    assert target.read_bytes() == CONTENT


def test_a_finished_part_file_is_not_downloaded_again(tmp_path):
    (tmp_path / (ENTRY["sha256"] + ".part")).write_bytes(CONTENT)

    def complete(request, **kwargs):
        raise HTTPError(request.full_url, 416, "range", Message(), None)
    assert fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, complete, quiet).read_bytes() == CONTENT


def test_a_corrupt_download_is_removed(tmp_path):
    with pytest.raises(fetch.CannotFetch, match="checksum"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, lambda *args, **kwargs: Response(b"x" * len(CONTENT)), quiet)
    assert not list(tmp_path.iterdir())


def test_a_refused_key_says_so(tmp_path):
    def refused(request, **kwargs):
        raise HTTPError(request.full_url, 403, "no", Message(), None)
    with pytest.raises(fetch.CannotFetch, match="refused the key"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, refused, quiet)


def test_giving_up_keeps_the_partial_download(tmp_path):
    def down(request, **kwargs):
        (tmp_path / (ENTRY["sha256"] + ".part")).write_bytes(CONTENT[:10])
        raise URLError("offline")
    with pytest.raises(fetch.CannotFetch, match="continue where it stopped"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, down, quiet, pause=quiet)
    assert (tmp_path / (ENTRY["sha256"] + ".part")).exists()


def test_the_secret_never_reaches_the_request_or_messages(tmp_path):
    seen = []

    def opener(request, **kwargs):
        seen.append(json.dumps(dict(request.headers)))
        return Response(CONTENT)
    fetch.download(MANIFEST, ENTRY, {fetch.KEY_NAMES[0]: "id", fetch.KEY_NAMES[1]: "very-secret"}, tmp_path, opener, seen.append)
    assert "very-secret" not in " ".join(seen)


def test_installed_means_the_right_model_is_present(tmp_path):
    assert not fetch.is_installed(ENTRY, tmp_path)
    (tmp_path / "gloves/ner").mkdir(parents=True)
    (tmp_path / "gloves/ner/model.safetensors").write_bytes(b"older model")
    assert not fetch.is_installed(ENTRY, tmp_path)
    (tmp_path / "gloves/ner/model.safetensors").write_bytes(b"model")
    assert fetch.is_installed(ENTRY, tmp_path)


def test_the_older_glove_folder_counts_as_installed(tmp_path):
    (tmp_path / "ner").mkdir()
    (tmp_path / "ner/model.safetensors").write_bytes(b"model")
    assert fetch.is_installed(ENTRY, tmp_path)
    assert not fetch.is_installed({**ENTRY, "family": "bearings"}, tmp_path)


def test_only_missing_or_outdated_families_are_fetched(tmp_path, monkeypatch):
    manifest = tmp_path / "weights.json"
    manifest.write_text(json.dumps({**MANIFEST, "files": [ENTRY, {**ENTRY, "family": "bearings", "key": "bearings-ner.zip"}]}), encoding="utf-8")
    (tmp_path / "derived/gloves/ner").mkdir(parents=True)
    (tmp_path / "derived/gloves/ner/model.safetensors").write_bytes(b"model")
    monkeypatch.setattr(fetch, "MANIFEST", manifest)
    monkeypatch.setattr(fetch, "DERIVED", tmp_path / "derived")
    monkeypatch.setattr(fetch, "credentials", lambda: KEYS)
    monkeypatch.setattr(fetch, "download", lambda manifest, entry, keys: entry["family"])
    installed = []
    monkeypatch.setattr(fetch, "install", lambda entry, archive: installed.append(archive))
    fetch.fetch_missing()
    assert installed == ["bearings"]


def test_a_connection_cut_mid_file_is_retried(tmp_path):
    calls = []

    def opener(request, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise IncompleteRead(b"part")
        return Response(CONTENT)
    assert fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, opener, quiet, pause=quiet).read_bytes() == CONTENT


def test_a_busy_server_is_retried_but_a_refused_key_is_not(tmp_path):
    calls = []

    def busy_then_fine(request, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise HTTPError(request.full_url, 503, "busy", Message(), None)
        return Response(CONTENT)
    assert fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, busy_then_fine, quiet, pause=quiet).read_bytes() == CONTENT
    assert len(calls) == 2


def test_a_refused_key_mentions_the_clock(tmp_path):
    def refused(request, **kwargs):
        raise HTTPError(request.full_url, 403, "no", Message(), None)
    with pytest.raises(fetch.CannotFetch, match="date and time"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, refused, quiet, pause=quiet)


def test_missing_certificates_are_named_not_retried(tmp_path):
    calls = []

    def untrusted(request, **kwargs):
        calls.append(1)
        raise URLError(ssl.SSLCertVerificationError("unable to get local issuer certificate"))
    with pytest.raises(fetch.CannotFetch, match="secure certificate"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, untrusted, quiet, pause=quiet)
    assert len(calls) == 1


def test_no_typed_answer_gives_the_missing_key_message(tmp_path, monkeypatch):
    for name in fetch.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)

    def closed(prompt):
        raise EOFError
    monkeypatch.setattr("builtins.input", closed)
    with pytest.raises(fetch.CannotFetch, match="read-only key"):
        fetch.credentials(tmp_path / ".env", interactive=True)
    assert not (tmp_path / ".env").exists()


class ShortResponse(io.BytesIO):
    def __init__(self, body, claimed):
        super().__init__(body)
        self.status = 200
        self.headers = {"Content-Length": str(claimed)}


def test_a_download_that_ends_early_resumes_instead_of_starting_over(tmp_path):
    ranges = []

    def opener(request, **kwargs):
        ranges.append(request.get_header("Range"))
        if len(ranges) == 1:
            return ShortResponse(CONTENT[:40], len(CONTENT))
        response = Response(CONTENT[40:], 206)
        return response
    assert fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, opener, quiet, pause=quiet).read_bytes() == CONTENT
    assert ranges == [None, "bytes=40-"]


def test_a_checked_download_is_reused_after_a_failed_install(tmp_path):
    (tmp_path / "gloves-ner.zip").write_bytes(CONTENT)
    assert fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, lambda *args, **kwargs: pytest.fail("downloaded again"), quiet).read_bytes() == CONTENT


def test_a_partial_download_from_older_weights_is_not_resumed(tmp_path):
    (tmp_path / "gloves-ner.zip.part").write_bytes(b"old weights")
    assert fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, lambda *args, **kwargs: Response(CONTENT), quiet).read_bytes() == CONTENT


def test_missing_weights_in_the_bucket_say_so(tmp_path):
    def missing(request, **kwargs):
        raise HTTPError(request.full_url, 404, "missing", Message(), None)
    with pytest.raises(fetch.CannotFetch, match="not in the bucket"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, missing, quiet)


def test_too_little_disk_space_is_reported_before_downloading(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch.shutil, "disk_usage", lambda folder: SimpleNamespace(free=10))
    with pytest.raises(fetch.CannotFetch, match="free disk space"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, lambda *args, **kwargs: pytest.fail("downloaded"), quiet)


@pytest.mark.parametrize("content", [
    "\ufeffR2_ACCESS_KEY_ID=abc\nR2_SECRET_ACCESS_KEY=def\n",
    "export R2_ACCESS_KEY_ID=abc\nR2_SECRET_ACCESS_KEY=def # from a teammate\n",
    "R2_ACCESS_KEY_ID=\"abc\"\r\nR2_SECRET_ACCESS_KEY='def'\r\n",
])
def test_hand_written_key_files_are_understood(tmp_path, monkeypatch, content):
    for name in fetch.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_bytes(content.encode("utf-8"))
    assert fetch.credentials(env, interactive=False) == {fetch.KEY_NAMES[0]: "abc", fetch.KEY_NAMES[1]: "def"}


def test_a_key_file_saved_in_another_encoding_says_what_to_do(tmp_path):
    env = tmp_path / ".env"
    env.write_bytes("R2_ACCESS_KEY_ID=abc\n".encode("utf-16"))
    with pytest.raises(fetch.CannotFetch, match="plain UTF-8"):
        fetch.read_env_file(env)


def test_saving_keys_replaces_old_ones_and_keeps_the_rest(tmp_path):
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nexport R2_ACCESS_KEY_ID=old\n", encoding="utf-8")
    fetch.save_keys(env, {fetch.KEY_NAMES[0]: "new", fetch.KEY_NAMES[1]: "secret"})
    assert env.read_text(encoding="utf-8").count(fetch.KEY_NAMES[0]) == 1
    assert fetch.read_env_file(env) == {"OTHER": "1", fetch.KEY_NAMES[0]: "new", fetch.KEY_NAMES[1]: "secret"}
    assert [path.name for path in tmp_path.iterdir()] == [".env"]


@pytest.mark.skipif(os.name == "nt", reason="Windows has no Unix file modes")
def test_a_saved_key_file_is_private(tmp_path):
    env = tmp_path / ".env"
    fetch.save_keys(env, KEYS)
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_windows_downloads_use_the_system_certificates():
    assert isinstance(fetch.ssl_context(windows=True), ssl.SSLContext)
