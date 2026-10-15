"""Install the fine-tuned span-model weights next to this package.

The weights are ~265 MB, past GitHub's 100 MB per-file limit, so they are not in the
repository. They are passed around as a .zip or .tar.gz and installed by hand:

    python -m app.extractor.install_weights ~/Downloads/glove-ner-weights.zip

Pass --sha256 to verify the copy you were given arrived intact. The archive may hold
the `ner/` directory itself or its files directly; both work. An existing install is
replaced only once the new one is known good, so a bad archive leaves a working
deployment alone.
"""
import hashlib
import shutil
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

from .gold import ner_dir
from .train import cli_family, load_config

REQUIRED = ("config.json", "labels.json", "tokenizer.json")
CHUNK = 1 << 20


def _digest(path):
    sha = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            sha.update(block)
    return sha.hexdigest()


def _unpack(archive, into):
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(into)
    elif tarfile.is_tarfile(archive):
        with tarfile.open(archive) as bundle:
            bundle.extractall(into, filter="data")
    else:
        raise SystemExit("not a .zip or .tar.gz: %s" % archive)


def _model_root(unpacked):
    """The directory holding the model files, wherever the archive buried it."""
    for candidate in [unpacked, *(p for p in unpacked.rglob("*") if p.is_dir())]:
        if all((candidate / name).is_file() for name in REQUIRED):
            return candidate
    raise SystemExit("archive has no model directory (looked for %s)" % ", ".join(REQUIRED))


def install(archive, sha256=None, destination=None):
    archive = Path(archive).expanduser().resolve()
    if not archive.is_file():
        raise SystemExit("no such file: %s" % archive)
    if sha256:
        actual = _digest(archive)
        if actual != sha256.lower():
            raise SystemExit("checksum mismatch\n  expected %s\n  actual   %s"
                             % (sha256.lower(), actual))
        print("checksum ok")

    with tempfile.TemporaryDirectory() as scratch:
        unpacked = Path(scratch) / "unpacked"
        _unpack(archive, unpacked)
        root = _model_root(unpacked)

        destination = Path(destination or ner_dir(load_config()))
        destination.parent.mkdir(parents=True, exist_ok=True)
        staged = destination.with_name(destination.name + ".incoming")
        shutil.rmtree(staged, ignore_errors=True)
        shutil.move(str(root), str(staged))
        shutil.rmtree(destination, ignore_errors=True)
        staged.rename(destination)

    installed = sorted(p.name for p in destination.iterdir() if p.is_file())
    print("installed %d files into %s" % (len(installed), destination))
    for name in installed:
        print("   %-26s %10d bytes" % (name, (destination / name).stat().st_size))
    return destination


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        raise SystemExit(__doc__)
    if "--all" in argv:
        raise SystemExit("weights belong to one family; name it with --family")
    families, argv = cli_family(argv)
    family = families[0]
    sha = None
    if "--sha256" in argv:
        index = argv.index("--sha256")
        sha = argv[index + 1]
        argv = argv[:index] + argv[index + 2:]
    if not argv:
        raise SystemExit(__doc__)
    install(argv[0], sha, ner_dir(load_config(family)))

    from . import extract_ner
    if extract_ner.available(family):
        print("\nmodel is live -- /api/extract will report engine=\"hybrid\"")
    else:
        print("\nweights are in place, but torch/transformers are not installed;"
              "\n/api/extract will stay on engine=\"rules\" until they are:"
              "\n    pip install -r requirements.txt")


if __name__ == "__main__":
    main(sys.argv[1:])
