"""Private, immutable workflow artifacts and transactional cross-worker records."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import shutil
import time
import uuid
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError, iterparse

from openpyxl.utils.cell import coordinate_to_tuple, range_boundaries

from werkzeug.utils import secure_filename

try:
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt


def try_lock(stream):
    try:
        if fcntl:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def storage_root(app):
    return Path(app.config.get("CAPSTONE_STORAGE_DIR") or os.environ.get("CAPSTONE_STORAGE_DIR")
                or Path(app.instance_path) / "hybrid-workflow").expanduser().resolve()


def selected_runtime(root):
    """Read without creating storage, including on query-only installations."""
    db = Path(root) / "workflow.sqlite3"
    if not db.exists():
        return None
    with sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=10) as connection:
        row = connection.execute("SELECT data FROM records WHERE kind='selection' AND id='active'").fetchone()
    if not row:
        return None
    data = json.loads(row[0])
    return inside(root, data["runtime"])


def inside(root, relative):
    root = Path(root).resolve()
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError("Storage paths must be relative")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("Storage path is outside the configured directory")
    return path


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identifier():
    return uuid.uuid4().hex


def check_xlsx(path, kind=None):
    # The supplied bearing catalog spans 11.87 million cells; V-belts nearly
    # eight million. Keep the smaller budget for queries/reviews and a bounded larger
    # budget for catalogues, including unused cells that readers must visit.
    cell_limit = 15_000_000 if kind == "catalog" else 5_000_000
    description = "Catalogue" if kind == "catalog" else "XLSX"
    try:
        with ZipFile(path) as archive:
            members = archive.infolist()
            if len(members) > 10000 or sum(member.file_size for member in members) > 256 * 1024 * 1024:
                raise ValueError("XLSX expands beyond the 256 MiB workbook limit")
            if "xl/workbook.xml" not in archive.namelist():
                raise ValueError("Upload a valid XLSX workbook")
            if any(member.flag_bits & 1 for member in members):
                raise ValueError("Password-protected workbooks are unsupported")
            total_cells = 0
            for member in members:
                if not re.fullmatch(r"xl/worksheets/[^/]+\.xml", member.filename):
                    continue
                max_row, max_col, row_count, cell_count = 0, 0, 0, 0
                with archive.open(member) as xml:
                    for _, element in iterparse(xml, events=("end",)):
                        tag = element.tag.rsplit("}", 1)[-1]
                        if tag == "dimension":
                            _, _, col, row = range_boundaries(element.attrib.get("ref", "A1"))
                            max_row, max_col = max(max_row, row or 0), max(max_col, col or 0)
                        elif tag == "row":
                            row_count += 1
                            max_row = max(max_row, int(element.attrib.get("r", 0)))
                        elif tag == "c":
                            cell_count += 1
                            if element.attrib.get("r"):
                                row, col = coordinate_to_tuple(element.attrib["r"])
                                max_row, max_col = max(max_row, row), max(max_col, col)
                        if (max_row > 100000 or max_col > 1000 or max_row * max_col > cell_limit
                                or row_count > 100000 or cell_count > cell_limit):
                            raise ValueError(f"{description} sheet dimensions exceed 100,000 rows, 1,000 columns or {cell_limit:,} cells; trim unused rows/columns")
                        element.clear()
                total_cells += max_row * max_col
                if total_cells > cell_limit:
                    raise ValueError(f"{description} sheets exceed {cell_limit:,} total cells; split the input into smaller workbooks")
    except (BadZipFile, ParseError, KeyError) as exc:
        raise ValueError("Upload a valid XLSX workbook") from exc


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = self.root / "workflow.sqlite3"
        self._pending = {}
        if self.db.exists():
            with sqlite3.connect(self.db, timeout=30) as connection:
                if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='records'").fetchone():
                    return
        with self.transaction() as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS records "
                               "(kind TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, "
                               "PRIMARY KEY(kind,id))")

    @contextmanager
    def transaction(self, write=True, timeout=30):
        connection = sqlite3.connect(self.db, timeout=timeout)
        pending = []
        self._pending[connection] = pending
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            for path in reversed(pending):
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            raise
        finally:
            self._pending.pop(connection, None)
            connection.close()

    def get(self, connection, kind, key):
        row = connection.execute("SELECT data FROM records WHERE kind=? AND id=?", (kind, key)).fetchone()
        if row is None:
            raise ValueError(f"Unknown {kind}; reload the page and select a saved record")
        return json.loads(row[0])

    def find(self, connection, kind, key):
        row = connection.execute("SELECT data FROM records WHERE kind=? AND id=?", (kind, key)).fetchone()
        return json.loads(row[0]) if row else None

    def delete(self, connection, kind, key):
        connection.execute("DELETE FROM records WHERE kind=? AND id=?", (kind, key))

    def all(self, connection, kind):
        return [json.loads(row[0]) for row in connection.execute(
            "SELECT data FROM records WHERE kind=? ORDER BY rowid", (kind,))]

    def put(self, connection, kind, record):
        connection.execute("INSERT INTO records(kind,id,data) VALUES(?,?,?) "
                           "ON CONFLICT(kind,id) DO UPDATE SET data=excluded.data",
                           (kind, record["id"], json.dumps(record, ensure_ascii=False)))

    def path(self, record):
        path = inside(self.root, record["path"])
        if not path.is_file() or digest(path) != record["sha256"]:
            raise ValueError(f"Saved file changed or is missing: {record['name']}; upload it again")
        return path

    def track(self, connection, path):
        self._pending[connection].append(path)
        return path

    def new_path(self, connection, suffix):
        key = identifier()
        path = inside(self.root, f"files/{key}{suffix}")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.track(connection, path)
        return key, path

    def register(self, connection, key, path, name, kind, category_id=None):
        record = {"id": key, "path": path.relative_to(self.root).as_posix(), "name": name,
                  "kind": kind, "category_id": category_id, "sha256": digest(path),
                  "created_at": time.time()}
        self.put(connection, "file", record)
        return record

    def upload(self, connection, upload, kind, category_id, extensions):
        suffix = Path(upload.filename or "").suffix.lower()
        name = secure_filename(upload.filename or "") or "upload" + suffix
        if not name.lower().endswith(suffix):
            name += suffix
        if suffix not in extensions:
            raise ValueError(f"{kind}: choose {' / '.join(sorted(extensions))}")
        key, path = self.new_path(connection, suffix)
        try:
            with path.open("xb") as stream:
                size = 0
                while chunk := upload.stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > 32 * 1024 * 1024:
                        raise ValueError("Each upload must be no larger than 32 MiB")
                    stream.write(chunk)
            if not size:
                raise ValueError(f"{kind}: the uploaded file is empty")
            if suffix == ".xlsx":
                check_xlsx(path, kind)
            return self.register(connection, key, path, name, kind, category_id)
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    def json_file(self, connection, content, name, kind, category_id):
        key, path = self.new_path(connection, ".json")
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(content, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        return self.register(connection, key, path, name, kind, category_id)


def public_file(record):
    return {key: record[key] for key in ("id", "name", "kind", "sha256")} | {
        "download_url": f"/api/workflow/downloads/{record['id']}"}
