"""Files / editor / upload HTTP route bodies (peeled from ``harness.server``).

Tree/read/write/preview/upload JSON (and raw-byte preview) handlers take a
:class:`FileServices` (or ``upload_dir``) so this module never imports
``harness.server`` at top level. ``server.Handler`` keeps auth/token gates
and thin path delegates. Path containment and preview modes are unchanged.
"""

from __future__ import annotations

import codecs
import os
import re
import shutil
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import seal


@dataclass
class FileServices:
    """Explicit deps for file/editor HTTP handlers (injected by ``server.py``)."""

    cfg: Any
    sessions: Any
    upload_dir: str


# ---------------------------------------------------------------------------
# Path / mime helpers (historical server names re-exported with leading _)
# ---------------------------------------------------------------------------

def resolve_editor_path(repo: str, user_path: str, *, entry: bool = False) -> tuple[str, str]:
    """Resolve an editor/API path under ``repo`` → ``(abs_path, rel_posix)``.

    ``entry`` names a link itself and not its target (a delete, a rename).
    Raises ``ValueError`` with a user-facing message on missing/escaped/.git paths.
    """
    from ..paths import is_git_restricted_path, resolve_workspace_entry, resolve_workspace_path

    resolve = resolve_workspace_entry if entry else resolve_workspace_path
    abs_path, rel_posix = resolve(repo, user_path)
    if is_git_restricted_path(rel_posix):
        raise ValueError("Access denied: .git files are restricted")
    return abs_path, rel_posix


def guess_file_mime(path: str) -> str:
    import mimetypes

    mime, _ = mimetypes.guess_type(path)
    return mime or "application/octet-stream"


def sqlite_table_names(path: str) -> list[str] | None:
    """Best-effort read-only table list for .db/.sqlite files; None if not sqlite."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in {".db", ".sqlite", ".sqlite3"}:
        return None
    try:
        import sqlite3

        uri = Path(path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=1.0)
        try:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            ).fetchall()
            return [str(r[0]) for r in rows if r and r[0]]
        finally:
            conn.close()
    except Exception:
        return []


def binary_file_payload(abs_path: str, rel_posix: str) -> dict[str, Any]:
    """Metadata for binary workspace files (editor calm panel, not CodeMirror)."""
    size = 0
    try:
        size = os.path.getsize(abs_path)
    except OSError:
        pass
    name = os.path.basename(abs_path) or rel_posix
    ext = os.path.splitext(name)[1].lower()
    payload: dict[str, Any] = {
        "ok": False,
        "binary": True,
        "error": "Cannot read binary files",
        "path": rel_posix,
        "name": name,
        "size": size,
        "mime": guess_file_mime(abs_path),
        "ext": ext,
    }
    tables = sqlite_table_names(abs_path)
    if tables is not None:
        payload["sqlite_tables"] = tables
    return payload


def parse_multipart_files(body: bytes, content_type: str) -> list:
    """Extract uploaded files from a multipart/form-data body using the stdlib
    email parser. Replaces cgi.FieldStorage, which was removed in Python 3.13.
    Returns a list of (filename, data_bytes) for every part carrying a filename.
    The body is already size-capped by the caller, so buffering it is bounded."""
    from email.parser import BytesParser
    # Synthesize the MIME header block the parser needs, then feed it the body.
    header = (b"MIME-Version: 1.0\r\nContent-Type: "
              + content_type.encode("latin-1", "replace") + b"\r\n\r\n")
    message = BytesParser().parsebytes(header + body)
    files = []
    if not message.is_multipart():
        return files
    for part in message.get_payload():
        # A browser sends the name as UTF-8 bytes, and the parser reads ASCII.
        for key, value in list(part.raw_items()):
            if key.lower() == "content-disposition":
                part.replace_header(key, value.encode("ascii", "surrogateescape").decode("utf-8", "replace"))
        filename = part.get_filename()
        if not filename:
            continue
        data = part.get_payload(decode=True)
        if data is None:
            continue
        files.append((filename, data))
    return files


def _mutate_path_error_status(msg: str) -> int:
    return 403 if "Access denied" in msg or "escapes" in msg or ".git" in msg else 400


# Outside the workspace, a clicked link previews read-only in the harness
# whenever the editor can render it: any text, or a binary with a viewer.
# Only unrenderable binaries fall back to the desktop opener.
_EXTERNAL_BINARY_VIEWERS = frozenset({
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico",
    ".db", ".sqlite", ".sqlite3",
})


def _external_preview_roots() -> list[str]:
    import tempfile

    roots = [os.path.realpath(os.path.expanduser("~")), os.path.realpath(tempfile.gettempdir())]
    if os.name != "nt":
        roots.append(os.path.realpath("/tmp"))
    return roots


def external_preview_path(user_path: str) -> str | None:
    """Absolute path of a file outside the workspace to preview read-only.

    Only explicit absolute (or ``~/``) paths under the user's home or the
    temp directory qualify. Hidden directories (``.ssh``, ``.aws``...) and
    ``~/Library`` never do, nor binaries the editor cannot render. Never
    used by a write endpoint.
    """
    raw = user_path or ""
    if raw.startswith("~/"):
        raw = os.path.expanduser(raw)
    if not os.path.isabs(raw):
        return None
    from ..paths import _resolve

    try:
        full = _resolve(raw)
    except ValueError:
        return None
    if not os.path.isfile(full):
        return None
    home = os.path.realpath(os.path.expanduser("~"))
    for root in _external_preview_roots():
        try:
            rel = os.path.relpath(full, root)
        except ValueError:
            continue
        parts = rel.replace("\\", "/").split("/")
        if parts[0] == ".." or rel == ".":
            continue
        if any(p.startswith(".") for p in parts) or (
                root == home and parts[0].casefold() == "library"):
            return None
        break
    else:
        return None
    if os.path.splitext(full)[1].lower() in _EXTERNAL_BINARY_VIEWERS:
        return full
    try:
        with open(full, "rb") as f:
            return None if b"\x00" in f.read(1024) else full
    except OSError:
        return None

def _read_path_error_status(msg: str) -> int:
    return 403 if "Access denied" in msg else 400


def _repo_or_error(svc: FileServices) -> tuple[str | None, tuple[int, dict] | None]:
    repo = svc.cfg.repo
    if not repo or not os.path.exists(repo):
        return None, (400, {"error": "No open workspace"})
    return repo, None


# ---------------------------------------------------------------------------
# POST mutators
# ---------------------------------------------------------------------------

NOT_UTF8 = "This file is not UTF-8 text, so a save here can lose characters."
OTHER_PROJECT = "This file is from another project. Open a chat of that project, then save."
_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")


def _is_utf8(raw: bytes, *, cut: bool = False) -> bool:
    """Whether *raw* is UTF-8. A *cut* text can end inside a character."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        decoder.decode(raw, not cut)
    except UnicodeDecodeError:
        return False
    # The decoder keeps the start of a surrogate for the next bytes, but no
    # next byte can make it a character.
    rest = decoder.getstate()[0]
    return not (rest[:1] == b"\xed" and rest[1:2] > b"\x9f")


def _keep_line_endings(old: str, new: str) -> str:
    """*new* with the line endings of *old*, for an editor that joins with LF.

    Lines before and after the edit keep their own ending. A changed line gets
    the ending that most lines of the file have. A text that has a CR already
    knows its endings. Idea from Hermes Agent (MIT, Nous Research).
    """
    if "\r" in new or "\r" not in old:
        return new
    olds, news = _LINE.findall(old), _LINE.findall(new)
    ends = [line[len(line.rstrip("\r\n")):] for line in olds]
    usual = max(("\r\n", "\n", "\r"), key=ends.count)

    def same(a: str, b: str) -> bool:
        return a.rstrip("\r\n") == b.rstrip("\n") and a.endswith(("\r", "\n")) == b.endswith("\n")

    shortest = min(len(olds), len(news))
    head = 0
    while head < shortest and same(olds[head], news[head]):
        head += 1
    tail = 0
    while tail < shortest - head and same(olds[-1 - tail], news[-1 - tail]):
        tail += 1
    middle = [line[:-1] + usual if line.endswith("\n") else line for line in news[head:len(news) - tail]]
    return "".join(olds[:head] + middle + olds[len(olds) - tail:])


def post_file_write(body: dict, svc: FileServices) -> tuple[int, dict]:
    """POST /api/file/write — atomic UTF-8 write under the open workspace."""
    repo, err = _repo_or_error(svc)
    if err is not None:
        return err
    rel_path = body.get("path", "")
    content = body.get("content", "")
    if not rel_path.strip():
        return 400, {"error": "Missing path parameter"}
    # The workspace that the text was read from. A tab can outlive a switch to
    # a chat of another project, where the same relative path is another file.
    root = body.get("root") or repo
    if os.path.normcase(os.path.realpath(root)) != os.path.normcase(os.path.realpath(repo)):
        return 409, {"error": OTHER_PROJECT}
    try:
        target_path, rel_posix = resolve_editor_path(repo, rel_path)
    except ValueError as e:
        msg = str(e)
        return _mutate_path_error_status(msg), {"error": msg}
    # "New File" sets create: it never writes over a file.
    if body.get("create") and os.path.lexists(target_path):
        return 409, {"error": "Path already exists", "path": rel_posix}
    try:
        active_sid = svc.sessions.active or ""
        try:
            from ..checkpoints import CheckpointStore
            store = CheckpointStore(repo, session_id=active_sid or None)
            store.snapshot(
                label=f"before manual edit {rel_posix or rel_path}",
                trigger="manual_edit",
                session_id=active_sid or None,
            )
        except Exception as cp_err:
            import sys
            print(f"Checkpoint error before write: {cp_err}", file=sys.stderr)

        if os.path.isfile(target_path):
            with open(target_path, "rb") as f:
                old = f.read()
            if not _is_utf8(old):
                return 409, {"error": NOT_UTF8}
            content = _keep_line_endings(old.decode("utf-8"), content)
        target_dir = os.path.dirname(target_path)
        os.makedirs(target_dir, exist_ok=True)
        # Not mkstemp: its mode 0600 would become the mode of the saved file.
        temp_path = os.path.join(target_dir, f".tmp-{uuid.uuid4().hex}")
        try:
            with open(temp_path, "x", encoding="utf-8", newline="\n") as f:
                if os.name != "nt" and os.path.exists(target_path):
                    shutil.copymode(target_path, temp_path)
                f.write(content)
            os.replace(temp_path, target_path)
        except Exception as e:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise e
        bytes_written = len(content.encode("utf-8"))
        try:
            from ..checkpoint_hunks import fs_notify
            fs_notify(repo, rel_posix, session_id=active_sid or None)
        except Exception:
            pass
        return 200, {"ok": True, "bytes": bytes_written}
    except Exception as e:
        return 500, {"error": f"Failed to write file: {e}"}


def post_file_delete(body: dict, svc: FileServices) -> tuple[int, dict]:
    """POST /api/file/delete — remove a file or directory under the workspace."""
    repo, err = _repo_or_error(svc)
    if err is not None:
        return err
    rel_path = body.get("path", "")
    if not rel_path.strip():
        return 400, {"error": "Missing path parameter"}
    try:
        target_path, rel_posix = resolve_editor_path(repo, rel_path, entry=True)
    except ValueError as e:
        msg = str(e)
        return _mutate_path_error_status(msg), {"error": msg}
    # Never delete the workspace root itself.
    if not rel_posix:
        return 400, {"error": "Cannot delete workspace root"}
    if not os.path.lexists(target_path):
        return 404, {"error": "Path not found", "path": rel_posix}
    try:
        if os.path.isdir(target_path) and not os.path.islink(target_path):
            shutil.rmtree(target_path)
        else:
            os.remove(target_path)
        try:
            active_sid = svc.sessions.active or ""
            from ..checkpoint_hunks import fs_notify
            fs_notify(repo, rel_posix, session_id=active_sid or None)
        except Exception:
            pass
        return 200, {"ok": True, "path": rel_posix}
    except Exception as e:
        return 500, {"error": f"Failed to delete: {e}"}


def _other_spelling(src: str, dst: str) -> bool:
    """True when ``dst`` finds ``src`` itself, because the disk does not tell
    small and large letters apart."""
    def folded(path: str) -> str:
        return unicodedata.normalize("NFC", os.path.basename(path).casefold())

    try:
        # Two hard links are one file too, so the names must also agree.
        return (os.path.samestat(os.lstat(src), os.lstat(dst))
                and folded(src) == folded(dst)
                and os.path.samefile(os.path.dirname(src), os.path.dirname(dst))
                and os.path.basename(dst) not in os.listdir(os.path.dirname(dst)))
    except OSError:
        return False


def post_file_rename(body: dict, svc: FileServices) -> tuple[int, dict]:
    """POST /api/file/rename — same-dir rename or from/to move under workspace."""
    repo, err = _repo_or_error(svc)
    if err is not None:
        return err
    # Accept {path, new_name} (same-dir rename) or {from, to} (rel paths).
    src_raw = body.get("from") or body.get("path") or ""
    new_name = (body.get("new_name") or "").strip()
    dst_raw = body.get("to") or ""
    if not src_raw.strip():
        return 400, {"error": "Missing path/from parameter"}
    if new_name and dst_raw.strip():
        return 400, {"error": "Provide new_name or to, not both"}
    if not new_name and not dst_raw.strip():
        return 400, {"error": "Missing new_name or to parameter"}
    if new_name:
        # Same-directory rename: refuse path separators in the new name.
        if "/" in new_name or "\\" in new_name or new_name in (".", ".."):
            return 400, {"error": "Invalid new_name"}
    try:
        src_path, src_rel = resolve_editor_path(repo, src_raw, entry=True)
    except ValueError as e:
        msg = str(e)
        return _mutate_path_error_status(msg), {"error": msg}
    if not os.path.lexists(src_path):
        return 404, {"error": "Path not found", "path": src_rel}
    if new_name:
        dst_raw = "/".join(
            p for p in (*(src_rel.split("/")[:-1] if src_rel else ()), new_name) if p
        )
    try:
        dst_path, dst_rel = resolve_editor_path(repo, dst_raw, entry=True)
    except ValueError as e:
        msg = str(e)
        return _mutate_path_error_status(msg), {"error": msg}
    if not src_rel:
        return 400, {"error": "Cannot rename workspace root"}
    if os.path.lexists(dst_path) and not _other_spelling(src_path, dst_path):
        return 409, {"error": "Destination already exists", "path": dst_rel}
    try:
        dst_parent = os.path.dirname(dst_path)
        if dst_parent and not os.path.isdir(dst_parent):
            os.makedirs(dst_parent, exist_ok=True)
        os.rename(src_path, dst_path)
        return 200, {"ok": True, "from": src_rel, "to": dst_rel}
    except Exception as e:
        return 500, {"error": f"Failed to rename: {e}"}


def post_file_mkdir(body: dict, svc: FileServices) -> tuple[int, dict]:
    """POST /api/file/mkdir — create a directory under the open workspace."""
    repo, err = _repo_or_error(svc)
    if err is not None:
        return err
    rel_path = body.get("path", "")
    if not rel_path.strip():
        return 400, {"error": "Missing path parameter"}
    try:
        target_path, rel_posix = resolve_editor_path(repo, rel_path, entry=True)
    except ValueError as e:
        msg = str(e)
        return _mutate_path_error_status(msg), {"error": msg}
    if os.path.lexists(target_path):
        return 409, {"error": "Path already exists", "path": rel_posix}
    try:
        os.makedirs(target_path, exist_ok=False)
        return 200, {"ok": True, "path": rel_posix}
    except Exception as e:
        return 500, {"error": f"Failed to create directory: {e}"}


def post_file_reveal(body: dict, svc: FileServices) -> tuple[int, dict]:
    """POST /api/file/reveal — OS file-manager reveal for an editor path.

    A workspace path, or an outside file that the editor previews read-only
    (``external_preview_path``). A reveal changes nothing, so it follows the
    read rule, not the write rule.
    """
    # Prefer Electron shell.showItemInFolder when the preload bridge is present;
    # this HTTP path covers stale shells and HTTP-only UIs so the FILES menu
    # never toasts "web build".
    repo, err = _repo_or_error(svc)
    if err is not None:
        return err
    rel_path = body.get("path", "")
    if not rel_path.strip():
        return 400, {"error": "Missing path parameter"}
    try:
        target_path, rel_posix = resolve_editor_path(repo, rel_path)
    except ValueError as e:
        external = external_preview_path(rel_path)
        if not external:
            msg = str(e)
            return _mutate_path_error_status(msg), {"error": msg}
        target_path = rel_posix = external
    if not os.path.exists(target_path):
        return 404, {"error": "Path not found", "path": rel_posix}
    try:
        from ..file_reveal import reveal_in_file_manager
        err_msg = reveal_in_file_manager(target_path)
        if err_msg:
            return 500, {"error": err_msg, "path": rel_posix}
        return 200, {"ok": True, "path": rel_posix}
    except Exception as e:
        return 500, {"error": f"Failed to reveal: {e}"}


def _parse_multipart_form_data_content_type(
    content_type: str,
) -> tuple[bool, str]:
    """Validate an upload Content-Type is exactly multipart/form-data.

    Returns (ok, boundary_or_reason). We keep this strict to avoid accepting
    arbitrary substring occurrences that don't correspond to real multipart
    bodies.
    """
    if not content_type or not isinstance(content_type, str):
        return False, "missing content type"
    if "\r" in content_type or "\n" in content_type:
        return False, "invalid content type"

    parts = [p.strip() for p in content_type.split(";")]
    media_type = (parts[0] or "").strip().lower()
    if media_type != "multipart/form-data":
        return False, "expected multipart/form-data"

    params: dict[str, str] = {}
    for p in parts[1:]:
        if not p:
            continue
        if "=" not in p:
            continue
        k, v = p.split("=", 1)
        k = k.strip().lower()
        v = v.strip()
        if not k:
            continue
        # RFC 7578: parameter values may be quoted; only double quotes are valid.
        # Reject single-quoted values for multipart parameters.
        if v and v[0] == "'" and v[-1] == "'":
            return False, "single-quoted boundary not permitted"
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1]
        params[k] = v

    boundary = params.get("boundary") or ""
    if not boundary:
        return False, "missing boundary"

    # Boundary must be a single token (no whitespace/control chars) so it can
    # be safely used to synthesize a MIME header line.
    if any(ch.isspace() for ch in boundary):
        return False, "invalid boundary"
    if any(ch in boundary for ch in {'"', "'", "\r", "\n"}):
        return False, "invalid boundary"

    # Hard cap: extremely long boundaries can stress parsing.
    if len(boundary) > 200:
        return False, "boundary too long"

    return True, boundary


def check_upload_request(
    content_type: str, content_length: int
) -> tuple[int, dict] | None:
    """Reject bad/oversized uploads before the socket body is read (DoS gate).

    Returns ``(status, error_dict)`` to send immediately, or ``None`` when the
    handler may safely ``rfile.read(content_length)``.
    """
    ok, boundary_or_reason = _parse_multipart_form_data_content_type(content_type)
    if not ok:
        return 400, {"error": str(boundary_or_reason) or "expected multipart/form-data"}
    # Reject oversized bodies BEFORE parsing. Without a ceiling, a large
    # multipart POST is read straight off the socket into memory on a
    # thread-per-request server -- a cheap memory-exhaustion DoS. Cap by the
    # declared Content-Length (default 10MB, env-tunable).
    max_bytes = int(os.environ.get("HARNESS_UPLOAD_MAX_BYTES", str(10 * 1024 * 1024)))
    if content_length <= 0:
        return 400, {"error": "missing or empty body"}
    if content_length > max_bytes:
        return 413, {
            "error": f"upload too large: {content_length} bytes exceeds cap of {max_bytes}"
        }
    return None


_IMAGE_UPLOAD_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif"})
_DOCUMENT_UPLOAD_EXTS = frozenset({
    ".md", ".txt", ".pdf", ".json", ".py", ".ts", ".tsx", ".js",
    ".cjs", ".mjs", ".html", ".css", ".csv", ".xml", ".yml", ".yaml",
    ".toml", ".rst", ".tex", ".ipynb", ".rtf", ".log", ".cfg", ".ini",
    ".svg",
    ".go", ".rs", ".java", ".kt", ".c", ".h", ".cc", ".cpp", ".hpp",
    ".rb", ".php", ".swift", ".cs", ".sh", ".bash", ".zsh", ".ps1",
    ".sql", ".proto", ".vue", ".svelte", ".jsx",
})
_ARCHIVE_UPLOAD_EXTS = frozenset({
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z",
})
_UPLOAD_EXTS = _IMAGE_UPLOAD_EXTS | _DOCUMENT_UPLOAD_EXTS | _ARCHIVE_UPLOAD_EXTS


def save_upload(body: bytes, content_type: str, upload_dir: str) -> tuple[int, dict]:
    """POST /api/upload body — save image/document parts under the upload dir.

    Missing extensions are not rewritten to ``.png`` (a folder drop named
    ``authority-spoof`` used to be stored as a fake PNG). Rejected types
    return 400 instead of an empty 200 that the UI reports as "Upload failed".
    """
    saved = []
    skipped = []
    for filename, data in parse_multipart_files(body, content_type):
        ext = os.path.splitext(filename)[1].lower()
        if ext not in _UPLOAD_EXTS:
            skipped.append(filename or "unnamed")
            continue
        # The system can empty its temporary folder while the app runs.
        os.makedirs(upload_dir, mode=0o700, exist_ok=True)
        path = os.path.join(upload_dir, f"{uuid.uuid4().hex}{ext}")
        codec = seal.upload_codec()
        if codec is not None:
            # Sealing is on: the next session is sealed, so its upload is too.
            seal.write_file(codec, path, data)
        else:
            with open(path, "wb") as out:
                out.write(data)
        saved.append({"path": path, "name": filename})
    if saved:
        return 200, {"saved": saved}
    if skipped:
        return 400, {
            "error": (
                "This file type cannot be attached. Drop an image, "
                "document, archive (zip), or source file, or drop a file "
                "from the open workspace to @-mention it."
            ),
            "saved": [],
        }
    return 400, {"error": "No file in upload", "saved": []}


# ---------------------------------------------------------------------------
# GET readers / previews / tree
# ---------------------------------------------------------------------------

_RESOLVE_SKIP_DIRS = {
    ".git", ".codegraph", ".venv", "venv", "node_modules", "__pycache__",
    "dist", "build", "release", ".puppetmaster", ".pytest_cache",
}


def get_file_resolve(rel_path: str, svc: FileServices) -> tuple[int, dict]:
    """Resolve a transcript file hint to one unique workspace-confined file.

    Exact paths win. A missing relative path may fall back to a bounded,
    read-only basename/suffix scan. This resolver is deliberately separate
    from every mutation endpoint: writes remain exact and workspace-confined.
    """
    repo, err = _repo_or_error(svc)
    if err is not None:
        return err
    hint = rel_path or ""
    if not hint.strip():
        return 400, {"error": "Missing path parameter"}
    # The name as it is, then the name with no loose spaces of the text around it.
    for query in dict.fromkeys((hint, hint.strip())):
        if query.startswith("~/"):
            query = os.path.expanduser(query)
        refused = ""
        try:
            full_path, rel_posix = resolve_editor_path(repo, query)
        except ValueError as e:
            external = external_preview_path(query)
            if external:
                return 200, {"ok": True, "path": external, "exact": True, "read_only": True}
            refused = str(e)
            continue
        if os.path.isfile(full_path):
            return 200, {"ok": True, "path": rel_posix, "exact": True}
    if refused:
        return _read_path_error_status(refused), {"error": refused}

    # Never reinterpret an absolute path or traversal-looking hint as a fuzzy
    # lookup. resolve_editor_path already performed containment above.
    drive, _ = os.path.splitdrive(query)
    normalized = query.replace("\\", "/").strip("/")
    if drive or os.path.isabs(query) or not normalized or ".." in normalized.split("/"):
        return 404, {"error": "File not found", "path": rel_posix}

    try:
        max_files = max(1, int(os.environ.get("HARNESS_FILE_RESOLVE_MAX_FILES", "20000")))
    except Exception:
        max_files = 20000
    needle = normalized.casefold()
    basename_only = "/" not in normalized
    matches: list[str] = []
    visited = 0
    for root, dirs, files in os.walk(repo, topdown=True):
        dirs[:] = [
            d for d in dirs
            if d not in _RESOLVE_SKIP_DIRS
        ]
        for filename in files:
            visited += 1
            if visited > max_files:
                return 422, {
                    "error": "File lookup limit reached; use a more specific path",
                    "path": normalized,
                }
            candidate_abs = os.path.join(root, filename)
            candidate_rel = os.path.relpath(candidate_abs, repo).replace("\\", "/")
            folded = candidate_rel.casefold()
            matched = (
                filename.casefold() == needle
                if basename_only
                else folded == needle or folded.endswith("/" + needle)
            )
            if matched:
                try:
                    resolve_editor_path(repo, candidate_abs)
                except ValueError:
                    continue  # A link out of the workspace: a read refuses it.
                matches.append(candidate_rel)
                if len(matches) > 20:
                    break
        if len(matches) > 20:
            break
    matches.sort(key=lambda value: (value.count("/"), value.casefold()))
    if len(matches) == 1:
        return 200, {"ok": True, "path": matches[0], "exact": False}
    if len(matches) > 1:
        return 409, {
            "error": "File path is ambiguous; use a more specific path",
            "path": normalized,
            "candidates": matches[:20],
        }
    return 404, {"error": "File not found", "path": normalized}


# Operator peek cap for spilled tool stdout (2 MiB of characters).
_SPILL_PEEK_CHAR_CAP = 2 * 1024 * 1024


def get_spill_read(uri: str, svc: FileServices) -> tuple[int, dict]:
    """GET /api/spill/read — resolve ``spill://`` via spill_registry (read-only).

    Thin operator peel so ActionCard / agentLinks can preview full spilled
    tool output without inventing a second persistence path. Rejects non-spill
    schemes and directory listings.
    """
    from ..internal_uri import (
        InternalUriContext,
        InternalUriError,
        is_internal_uri,
        resolve_internal_uri,
    )

    uri = (uri or "").strip()
    if not uri:
        return 400, {"error": "Missing uri parameter"}
    if not uri.startswith("spill://") or not is_internal_uri(uri):
        return 400, {"error": "uri must be a spill:// URI"}

    cfg = svc.cfg
    state_dir = ""
    repo = None
    if cfg is not None:
        state_dir = getattr(cfg, "state_dir", None) or ""
        repo = getattr(cfg, "repo", None) or None
    if not state_dir:
        return 503, {"error": "spill:// requires a configured state_dir"}

    try:
        resource = resolve_internal_uri(
            uri,
            InternalUriContext(state_dir=state_dir, repo=repo),
        )
    except InternalUriError as exc:
        msg = str(exc)
        status = 404 if "not found" in msg.lower() or "no longer exists" in msg.lower() else 400
        return status, {"error": msg}

    if resource.is_directory:
        return 400, {"error": "spill:// directory listing is not supported via this endpoint"}

    full = resource.content or ""
    truncated = len(full) > _SPILL_PEEK_CHAR_CAP
    content = full[:_SPILL_PEEK_CHAR_CAP] if truncated else full
    return 200, {
        "ok": True,
        "uri": uri,
        "content": content,
        "chars": len(full),
        "truncated": truncated,
    }


def get_file_read(rel_path: str, svc: FileServices) -> tuple[int, dict]:
    """GET /api/file/read — UTF-8 text (or binary metadata) under workspace."""
    repo, err = _repo_or_error(svc)
    if err is not None:
        return err
    rel_path = rel_path or ""
    if not rel_path.strip():
        return 400, {"error": "Missing path parameter"}
    read_only = False
    try:
        full_path, rel_posix = resolve_editor_path(repo, rel_path)
    except ValueError as e:
        external = external_preview_path(rel_path)
        if not external:
            msg = str(e)
            return _read_path_error_status(msg), {"error": msg}
        full_path, rel_posix, read_only = external, external, True
    if not os.path.isfile(full_path):
        return 404, {"error": "File not found", "path": rel_posix}
    try:
        with open(full_path, "rb") as f:
            chunk = f.read(1024)
            if b"\x00" in chunk:
                return 200, binary_file_payload(full_path, rel_posix)
    except Exception as e:
        return 500, {"error": f"Failed to check file type: {e}"}
    try:
        file_size = os.path.getsize(full_path)
        truncated = False
        max_bytes = 1024 * 1024
        # Read as bytes then decode: text-mode f.read(n) is characters,
        # so a UTF-8 file over the byte gate could return more than
        # max_bytes of encoded payload (or mis-label truncation).
        with open(full_path, "rb") as f:
            if file_size > max_bytes:
                truncated = True
                raw = f.read(max_bytes)
            else:
                raw = f.read()
        # errors="ignore" drops a trailing partial multibyte sequence
        # when the byte cap splits a character; replace would inject U+FFFD.
        # A file in another encoding shows U+FFFD and opens read-only: a save
        # would lose its characters.
        not_utf8 = not _is_utf8(raw, cut=truncated)
        content = raw.decode("utf-8", errors="replace" if not_utf8 else "ignore")
        return 200, {
            "ok": True,
            "path": rel_posix or rel_path,
            "root": repo,
            "content": content,
            "truncated": truncated,
            **({"read_only": True} if read_only or not_utf8 else {}),
            **({"read_only_reason": NOT_UTF8} if not_utf8 else {}),
        }
    except Exception as e:
        return 500, {"error": f"Failed to read file: {e}"}


def get_file_raw(
    rel_path: str, svc: FileServices
) -> tuple[int, bytes | dict, str]:
    """GET /api/file/raw — authenticated bytes for PDF/image/HTML preview.

    Returns ``(status, body_or_error_dict, content_type)``. Error dicts use
    ``application/json``; success uses the guessed/preview MIME.
    """
    # Same path gates as /api/file/read: the workspace, or a read-only
    # external preview (external_preview_path).
    repo, err = _repo_or_error(svc)
    if err is not None:
        return err[0], err[1], "application/json"
    rel_path = rel_path or ""
    if not rel_path.strip():
        return 400, {"error": "Missing path parameter"}, "application/json"
    from ..paths import existing_respelling, expand_home

    # The chat shows an image under the name that the model gave to
    # ``view_image``, which reads these forms too.
    if not os.path.lexists(os.path.join(repo, rel_path)):
        rel_path = expand_home(rel_path)
        if not os.path.lexists(os.path.join(repo, rel_path)):
            rel_path = existing_respelling(rel_path, repo) or rel_path
    try:
        full_path, rel_posix = resolve_editor_path(repo, rel_path)
    except ValueError as e:
        external = external_preview_path(rel_path)
        if not external:
            msg = str(e)
            return _read_path_error_status(msg), {"error": msg}, "application/json"
        full_path, rel_posix = external, external
    if not os.path.isfile(full_path):
        return 404, {"error": "File not found", "path": rel_posix}, "application/json"
    try:
        size = os.path.getsize(full_path)
        max_bytes = int(os.environ.get("HARNESS_FILE_RAW_MAX_BYTES", str(50 * 1024 * 1024)))
        if size > max_bytes:
            return 413, {"error": "File too large for raw preview"}, "application/json"
        with open(full_path, "rb") as f:
            data = f.read()
    except Exception as e:
        return 500, {"error": f"Failed to read file: {e}"}, "application/json"
    ctype = guess_file_mime(full_path)
    # Browsers sniff HTML; force text/html for .html/.htm so iframe preview works.
    ext = os.path.splitext(full_path)[1].lower()
    if ext in {".html", ".htm"}:
        ctype = "text/html; charset=utf-8"
    elif ext == ".pdf":
        ctype = "application/pdf"
    return 200, data, ctype


def get_image(req_path: str, upload_dir: str, *, session=None) -> tuple[int, bytes | dict, str]:
    """GET /api/image — serve an uploaded image confined to ``upload_dir``."""
    # Serve an uploaded image back to the browser so SENT message
    # thumbnails have a durable src (the composer's blob: preview URL
    # is revoked right after send and never survives a reload). Only
    # ever serve files that live under upload_dir -- this must NOT
    # become an arbitrary-file-read endpoint.
    if not req_path:
        return 400, {"error": "Missing path parameter"}, "application/json"
    if req_path.startswith('input:'):
        from ..input_receipts import session_input_store, InputReceiptError
        if session is None:
            return 403, {'error': 'A bound session is required for retained images.'}, 'application/json'
        try:
            store = session_input_store(session)
            attachments = [a for r in store.list() for a in r['attachments']]
            item = next((a for a in attachments if a['ref'] == req_path and a['kind'] == 'image'), None)
            if item is None:
                return 403, {'error': 'Image is not owned by this session.'}, 'application/json'
            content_types = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif'}
            content_type = content_types.get(os.path.splitext(item['name'])[1].lower())
            if content_type is None:
                return 403, {'error': 'Not a supported image.'}, 'application/json'
            return 200, store.attachment(req_path), content_type
        except InputReceiptError as exc:
            return 503, exc.payload(), 'application/json'
    upload_real = os.path.realpath(upload_dir)
    file_real = os.path.realpath(req_path)
    try:
        is_under_upload_dir = os.path.commonpath([upload_real, file_real]) == upload_real
    except ValueError:
        # commonpath raises on e.g. mixed drives on Windows -- treat as unsafe.
        is_under_upload_dir = False
    if not is_under_upload_dir:
        # A screenshot that the desktop gave this session, as ``view_image`` accepts it.
        from ..desktop_browser import can_view_screenshot
        if session is None or not can_view_screenshot(
                getattr(session, "harness_session_id", ""), req_path):
            return 403, {
                "error": "Access denied: path outside upload directory"
            }, "application/json"
    ext = os.path.splitext(file_real)[1].lower()
    image_ctypes = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif",
    }
    if ext not in image_ctypes:
        return 403, {"error": "Access denied: not an image file"}, "application/json"
    if not os.path.isfile(file_real):
        return 404, {"error": "File not found"}, "application/json"
    try:
        size = os.path.getsize(file_real)
        max_bytes = int(os.environ.get("HARNESS_UPLOAD_MAX_BYTES", str(10 * 1024 * 1024)))
        if size > max_bytes + seal.ENVELOPE_OVERHEAD:
            return 413, {"error": "Image too large"}, "application/json"
        # Upload storage holds uploads only: no session key opens a file here.
        data = seal.read_file(file_real, owner="")
    except seal.SealLocked as e:
        return 423, {"ok": False, "code": "sealed_locked", "error": str(e)}, "application/json"
    except Exception as e:
        return 500, {"error": f"Failed to read image: {e}"}, "application/json"
    return 200, data, image_ctypes[ext]


def get_workspace_files(svc: FileServices) -> tuple[int, dict]:
    """GET /api/workspace/files — sorted, capped workspace file + folder listing."""
    repo = svc.cfg.repo
    if not repo or not os.path.isdir(repo):
        return 200, {
            "files": [], "folders": [], "empty_folders": [],
            "truncated": False, "total": 0, "capped": 0,
        }
    files_list = []
    folders_set: set[str] = set()
    empty_folders = []
    # Folders with files that the listing does not have.
    hidden: set[str] = set()

    def parents(path: str) -> set[str]:
        return {path[:i] for i, ch in enumerate(path) if ch == "/"}

    try:
        path_cap = int(os.environ.get("HARNESS_WORKSPACE_FILES_CAP", "2000") or "2000")
    except ValueError:
        path_cap = 2000
    if path_cap < 1:
        path_cap = 2000
    try:
        folder_cap = int(os.environ.get("HARNESS_WORKSPACE_FOLDERS_CAP", "1000") or "1000")
    except ValueError:
        folder_cap = 1000
    if folder_cap < 1:
        folder_cap = 1000
    skip_dirs = {
        ".git", "node_modules", ".venv", ".codegraph", "dist", "build",
        ".pytest_cache", "__pycache__", ".mypy_cache", ".ruff_cache", ".idea",
        ".vscode", "venv", ".next", "coverage", ".hermes", "release",
        "backend-dist",
    }
    repo_abs = os.path.abspath(repo)
    for root, dirs, files in os.walk(repo_abs):
        if not dirs and not files and root != repo_abs:
            empty_folders.append(os.path.relpath(root, repo_abs).replace(os.sep, "/"))
        kept = [d for d in dirs if d not in skip_dirs]
        if len(kept) < len(dirs):
            hidden |= parents(os.path.relpath(root, repo_abs).replace(os.sep, "/") + "/")
        dirs[:] = kept
        for d in dirs:
            full_dir = os.path.join(root, d)
            rel_dir = os.path.relpath(full_dir, repo_abs)
            folders_set.add(rel_dir.replace(os.sep, "/"))
        for f in files:
            full_path = os.path.join(root, f)
            rel_path = os.path.relpath(full_path, repo_abs)
            # Forward slashes: the renderer's file tree and @-mention
            # matching expect one separator on every platform.
            files_list.append(rel_path.replace(os.sep, "/"))
    # Collect fully, then sort, then cap — so the kept set is the
    # alphabetical head, not an os.walk-order biased sample.
    files_list.sort()
    folders_list = sorted(folders_set)
    total = len(files_list)
    truncated = total > path_cap
    if truncated:
        for path in files_list[path_cap:]:
            hidden |= parents(path)
        files_list = files_list[:path_cap]
    # An empty folder must not bring back a parent that looks empty and is not.
    if hidden:
        for path in files_list:
            hidden -= parents(path)
        empty_folders = [path for path in empty_folders if hidden.isdisjoint(parents(path))]
    folders_truncated = len(folders_list) > folder_cap
    if folders_truncated:
        folders_list = folders_list[:folder_cap]
    return 200, {
        "files": files_list,
        "folders": folders_list,
        # Nothing in them on disk, not even a skipped name.
        "empty_folders": sorted(empty_folders)[:folder_cap],
        "truncated": truncated,
        "total": total,
        "capped": path_cap if truncated else total,
        "folders_truncated": folders_truncated,
        "folders_total": len(folders_set),
        "folders_capped": folder_cap if folders_truncated else len(folders_list),
    }
