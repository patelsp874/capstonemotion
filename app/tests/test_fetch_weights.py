from datetime import datetime, timezone
from email.message import Message
import hashlib
from http.client import IncompleteRead
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import ssl
from urllib.error import HTTPError, URLError

import pytest

APP = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("fetch_weights", APP / "scripts/fetch_weights.py")
fetch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fetch)

KEYS = {fetch.KEY_NAMES[0]: "id", fetch.KEY_NAMES[1]: "secret"}
CONTENT = b"weights" * 1000
ENTRY = {"family": "gloves", "key": "gloves-ner.zip", "sha256": hashlib.sha256(CONTENT).hexdigest()}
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


def test_the_key_file_is_ignored_by_git_and_keys_are_not_in_the_manifest():
    done = subprocess.run(["git", "check-ignore", "-q", "app/.env"], cwd=APP.parent)
    assert done.returncode == 0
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
    assert target.read_bytes() == CONTENT and not (tmp_path / "gloves-ner.zip.part").exists()


def test_a_dropped_connection_continues_where_it_stopped(tmp_path):
    requests = []

    def opener(request, **kwargs):
        requests.append(request.get_header("Range"))
        if len(requests) == 1:
            (tmp_path / "gloves-ner.zip.part").write_bytes(CONTENT[:100])
            raise URLError("dropped")
        return Response(CONTENT[100:], 206)
    target = fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, opener, quiet, pause=quiet)
    assert requests == [None, "bytes=100-"] and target.read_bytes() == CONTENT


def test_a_server_that_ignores_resume_starts_over(tmp_path):
    (tmp_path / "gloves-ner.zip.part").write_bytes(b"old")
    target = fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, lambda *args, **kwargs: Response(CONTENT, 200), quiet)
    assert target.read_bytes() == CONTENT


def test_a_finished_part_file_is_not_downloaded_again(tmp_path):
    (tmp_path / "gloves-ner.zip.part").write_bytes(CONTENT)

    def complete(request, **kwargs):
        raise HTTPError(request.full_url, 416, "range", Message(), None)
    assert fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, complete, quiet).read_bytes() == CONTENT


def test_a_corrupt_download_is_removed(tmp_path):
    with pytest.raises(fetch.CannotFetch, match="checksum"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, lambda *args, **kwargs: Response(b"wrong"), quiet)
    assert not list(tmp_path.iterdir())


def test_a_refused_key_says_so(tmp_path):
    def refused(request, **kwargs):
        raise HTTPError(request.full_url, 403, "no", Message(), None)
    with pytest.raises(fetch.CannotFetch, match="refused the key"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, refused, quiet)


def test_giving_up_keeps_the_partial_download(tmp_path):
    def down(request, **kwargs):
        (tmp_path / "gloves-ner.zip.part").write_bytes(CONTENT[:10])
        raise URLError("offline")
    with pytest.raises(fetch.CannotFetch, match="continue where it stopped"):
        fetch.download(MANIFEST, ENTRY, KEYS, tmp_path, down, quiet, pause=quiet)
    assert (tmp_path / "gloves-ner.zip.part").exists()


def test_the_secret_never_reaches_the_request_or_messages(tmp_path):
    seen = []

    def opener(request, **kwargs):
        seen.append(json.dumps(dict(request.headers)))
        return Response(CONTENT)
    fetch.download(MANIFEST, ENTRY, {fetch.KEY_NAMES[0]: "id", fetch.KEY_NAMES[1]: "very-secret"}, tmp_path, opener, seen.append)
    assert "very-secret" not in " ".join(seen)


def test_only_missing_families_are_fetched(tmp_path, monkeypatch):
    (tmp_path / "gloves/ner").mkdir(parents=True)
    (tmp_path / "gloves/ner/model.safetensors").write_bytes(b"x")
    manifest = tmp_path / "weights.json"
    manifest.write_text(json.dumps({**MANIFEST, "files": [ENTRY, {**ENTRY, "family": "bearings", "key": "bearings-ner.zip"}]}), encoding="utf-8")
    monkeypatch.setattr(fetch, "MANIFEST", manifest)
    monkeypatch.setattr(fetch, "is_installed", lambda family: family == "gloves")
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
    with pytest.raises(fetch.CannotFetch, match="certificate list"):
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
