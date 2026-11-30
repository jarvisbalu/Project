"""Keeps the SQLite file alive on serverless hosts (Vercel).

A Vercel function has a read-only bundle and only an ephemeral /tmp that differs per instance, so a plain SQLite
file loses users, sessions and broker sign-ins between requests. When BLOB_READ_WRITE_TOKEN is set (a Vercel Blob
store connected to the project), the database file is stored in a private Blob: it is downloaded before an API
request if another instance changed it, and uploaded after a request that changed it. Without the token this does
nothing (local runs and tests use the file directly).
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

PATHNAME = os.environ.get("SPM_BLOB_PATH", "spm/spm.db")


def _sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        return None


class BlobSync:
    def __init__(self) -> None:
        self.enabled = bool(os.environ.get("BLOB_READ_WRITE_TOKEN"))
        self._lock = threading.Lock()
        self._etag: str | None = None
        self._sig: tuple[int, int] | None = None

    def pull(self, db_file: Path) -> None:
        if not self.enabled:
            return
        from vercel.blob import errors
        from vercel.blob.sync import get_blob, head_blob
        with self._lock:
            try:
                head = head_blob(PATHNAME)
            except errors.BlobNotFoundError:
                return                       # first run: nothing stored yet, the app creates the schema
            if head.etag == self._etag and db_file.exists():
                return
            data = get_blob(PATHNAME, access="private").body
            db_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = db_file.with_suffix(".pull")
            tmp.write_bytes(data)
            os.replace(tmp, db_file)
            self._etag, self._sig = head.etag, _sig(db_file)

    def push(self, db_file: Path) -> None:
        if not self.enabled:
            return
        from vercel.blob.sync import put_blob
        with self._lock:
            sig = _sig(db_file)
            if sig is None or sig == self._sig:
                return
            res = put_blob(PATHNAME, db_file.read_bytes(), access="private", allow_overwrite=True,
                           content_type="application/octet-stream")
            self._etag, self._sig = res.etag, sig
