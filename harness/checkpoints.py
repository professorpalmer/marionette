from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from .diag import note
from .git_spawn import GIT_DIFF_CONTENT_ARGS, git_extra_args, local_filters_off

logger = logging.getLogger("pmharness.checkpoints")

CHECKPOINT_GIT_TIMEOUT = 30
# After a timeout, the edits of this time get no checkpoint. Without this, each
# edit in a very large folder waits for the full timeout. The time belongs to
# the folder: each write makes new store objects.
CHECKPOINT_RETRY_AFTER = 600
_TOO_SLOW_UNTIL: dict[str, float] = {}
# The user waits for these, so they always try.
_ASKED_TRIGGERS = ("manual", "restore_checkpoint")
RECENT_LIMIT = 50
STORED_LIMIT = 500

# One writer at a time for the metadata files of this process.
_META_LOCK = threading.RLock()


def _shown(name: str) -> str:
    """A file name of git as text that JSON can hold."""
    return os.fsencode(name).decode("utf-8", "replace")


def _turn_key(checkpoint: dict[str, Any]) -> Optional[tuple[str, int]]:
    """The session and user turn of a checkpoint, or None for a plain one."""
    ordinal = checkpoint.get("user_ordinal")
    if isinstance(ordinal, bool) or not isinstance(ordinal, int):
        return None
    return str(checkpoint.get("session_id") or ""), ordinal


def _open_record(checkpoints: list[dict[str, Any]], session_id: str) -> Optional[dict[str, Any]]:
    """The checkpoint whose ``tree_after`` waits for the next start of the agent."""
    return next((cp for cp in checkpoints
                 if cp.get("tree_after") and (_turn_key(cp) or ("",))[0] == session_id), None)


def _pruned(checkpoints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The newest checkpoints, and the first one of each user turn.

    "Edit message" needs the first one: a later one of the same turn already
    has the edits of that turn.
    """
    first_new = len(checkpoints) - RECENT_LIMIT
    seen = set()
    kept = []
    for i, checkpoint in enumerate(checkpoints):
        key = _turn_key(checkpoint)
        first_of_turn = key is not None and key not in seen
        seen.add(key)
        if i >= first_new or first_of_turn:
            kept.append(checkpoint)
    return kept[-STORED_LIMIT:]


def _within(base: str, target: str) -> bool:
    """
    Returns true if target path is within base path, without string-prefix
    vulnerabilities.
    """
    try:
        base_abs = os.path.abspath(base)
        target_abs = os.path.abspath(target)
        return os.path.commonpath([base_abs, target_abs]) == base_abs
    except ValueError:
        # Thrown if paths are on different drives
        return False


_CHECKPOINT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Marionette checkpoint",
    "GIT_AUTHOR_EMAIL": "checkpoint@marionette.invalid",
    "GIT_COMMITTER_NAME": "Marionette checkpoint",
    "GIT_COMMITTER_EMAIL": "checkpoint@marionette.invalid",
}


class CheckpointStore:
    def __init__(self, repo_path: Optional[str], session_id: Optional[str] = None):
        # Resolve to realpath to ensure realpath-confinement works reliably.
        # Guard None/empty repo (no workspace open) -> feature disabled gracefully.
        self.repo = os.path.realpath(os.path.abspath(repo_path)) if repo_path else None
        self.session_id = (session_id or "").strip() or None
        self._enabled = False
        self._repo_hash: Optional[str] = None

        if self.repo and os.path.exists(self.repo):
            try:
                res = subprocess.run(
                    ["git", *git_extra_args(), "rev-parse", "--is-inside-work-tree"],
                    cwd=self.repo,
                    capture_output=True,
                    text=True, encoding="utf-8", errors="replace",
                    timeout=CHECKPOINT_GIT_TIMEOUT,
                )
                if res.returncode == 0 and res.stdout.strip() == "true":
                    self._enabled = True
            except Exception:
                pass

        if self._enabled:
            self._repo_hash = hashlib.sha256(self.repo.encode("utf-8")).hexdigest()[:12]
            self._meta_dir = Path.home() / ".pmharness" / "checkpoints"
            self._meta_file = self._meta_dir / f"{self._repo_hash}.json"
        else:
            self._meta_dir = None
            self._meta_file = None

    def _resolve_session_id(self, session_id: Optional[str] = None) -> Optional[str]:
        """Prefer an explicit per-call session_id, else the store default."""
        sid = (session_id if session_id is not None else self.session_id) or None
        if isinstance(sid, str):
            sid = sid.strip() or None
        return sid

    def _repo_mismatch_error(self, expected_repo: Optional[str]) -> Optional[str]:
        """Refuse when the caller's intended workspace is not this store's repo."""
        if expected_repo is None or expected_repo == "":
            return None
        if not self.repo:
            return "Checkpoints disabled: no repository bound to store"
        intended = os.path.realpath(os.path.abspath(expected_repo))
        if intended != self.repo:
            return "Checkpoint store repo does not match intended workspace"
        return None

    def _find_checkpoint(self, checkpoint_id: str) -> Optional[dict[str, Any]]:
        for cp in self._list_raw_checkpoints():
            if cp.get("id") == checkpoint_id:
                return cp
        return None

    def _session_access_error(
        self, checkpoint: Optional[dict[str, Any]], session_id: Optional[str]
    ) -> Optional[str]:
        """
        Refuse restore/diff when the checkpoint is stamped with a session_id
        that does not match the active session. Legacy entries without
        session_id remain usable within the matching repo store only.
        """
        if checkpoint is None:
            # Fall through to git existence checks for a clearer "not found"
            # when the commit exists but metadata was pruned.
            return None
        stamped = checkpoint.get("session_id")
        if not stamped:
            return None
        active = self._resolve_session_id(session_id)
        if not active:
            return "Checkpoint belongs to another session"
        if stamped != active:
            return "Checkpoint belongs to another session"
        return None

    def snapshot(
        self,
        label: str,
        trigger: str,
        session_id: Optional[str] = None,
        user_ordinal: Optional[int] = None,
    ) -> Optional[str]:
        """
        Creates a snapshot of the workspace (tracked + untracked files)
        as a dangling commit object in Git without affecting HEAD, current branch,
        or the active index.

        ``user_ordinal`` (when set) stamps the active user turn so edit-prior-message
        rewind can restore the workspace to the cut turn.
        """
        if not self._enabled:
            return None
        if trigger not in _ASKED_TRIGGERS and time.monotonic() < _TOO_SLOW_UNTIL.get(self.repo, 0.0):
            return None

        try:
            # Verify if HEAD exists
            head_res = subprocess.run(
                ["git", *git_extra_args(), "rev-parse", "--verify", "HEAD"],
                cwd=self.repo,
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=CHECKPOINT_GIT_TIMEOUT,
            )
            head_sha = head_res.stdout.strip() if head_res.returncode == 0 else None

            tree_sha = self._write_worktree_tree()

            # git commit-tree: create a dangling commit representing the tree
            # This is NOT on any branch, keeping HEAD/branch completely undisturbed
            commit_msg = f"pmharness-checkpoint: {label} [{trigger}]"
            cmd = ["git", *git_extra_args(), "commit-tree", tree_sha, "-m", commit_msg]
            if head_sha:
                cmd.extend(["-p", head_sha])

            # A fresh machine or container has no user.name/email, and
            # commit-tree then fails with exit 128. These commits stay
            # dangling and internal, so a fixed identity is enough.
            env = os.environ.copy()
            for key, value in _CHECKPOINT_IDENTITY.items():
                env.setdefault(key, value)
            commit_res = subprocess.run(
                cmd,
                cwd=self.repo,
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                env=env,
                check=True,
                timeout=CHECKPOINT_GIT_TIMEOUT,
            )
            commit_sha = commit_res.stdout.strip()

            # Update the JSON metadata (stamp session + repo_hash for safety)
            self._save_metadata(
                commit_sha,
                label,
                trigger,
                head_sha,
                session_id=self._resolve_session_id(session_id),
                user_ordinal=user_ordinal,
            )

            return commit_sha

        except Exception as e:
            import sys
            if isinstance(e, subprocess.TimeoutExpired):
                _TOO_SLOW_UNTIL[self.repo] = time.monotonic() + CHECKPOINT_RETRY_AFTER
            print(f"Checkpoint error during snapshot: {e}", file=sys.stderr)
            return None

    def _git_names(self, *args: str, env: Optional[dict] = None) -> list[str]:
        """File names that a git command prints with ``-z``. Raises on an error."""
        res = subprocess.run(
            ["git", *git_extra_args(), *args],
            cwd=self.repo,
            capture_output=True,
            env=env,
            check=True,
            timeout=CHECKPOINT_GIT_TIMEOUT,
        )
        return [os.fsdecode(name) for name in res.stdout.split(b"\0") if name]

    def _clear_index_flags(self, env: dict) -> None:
        """Make git look at each file of the temp index, also at one that the user
        marked as "assume unchanged" or "skip worktree"."""
        top = self._git_names("rev-parse", "--show-toplevel")[0].rstrip("\r\n")
        entries = self._git_names("ls-files", "-v", "-z", "--full-name", "--", ":/", env=env)
        for option, names in (
            ("--no-assume-unchanged", [e[2:] for e in entries if e[0].islower()]),
            ("--no-skip-worktree", [e[2:] for e in entries if e[0] in "Ss"]),
        ):
            if names:
                subprocess.run(
                    ["git", *git_extra_args(), "update-index", option, "-z", "--stdin"],
                    cwd=top,
                    input=b"\0".join(os.fsencode(name) for name in names) + b"\0",
                    capture_output=True,
                    env=env,
                    check=True,
                    timeout=CHECKPOINT_GIT_TIMEOUT,
                )

    def _filters_off(self, checkpoint_id: str) -> dict:
        """Variables that turn repository filters off for this checkpoint.

        A checkpoint of an older version has filter output in it, so it needs
        the filter to become file text again.
        """
        if not (self._find_checkpoint(checkpoint_id) or {}).get("raw_bytes"):
            return {}
        return local_filters_off(self.repo, CHECKPOINT_GIT_TIMEOUT)[1]

    def _diff_revisions(self, checkpoint_id: str) -> list[str]:
        """Arguments of ``git diff`` for the checkpoint against the files on disk.

        Two trees. With one revision git trusts the index: it does not see an
        untracked file, a file marked "assume unchanged", or filter output.
        """
        return [checkpoint_id, self._write_worktree_tree()]

    def _add_all(self, env: dict) -> None:
        """``git add -A`` into the temp index. Two things stay out, because git
        refuses to add them: a new repository inside this one with no commit
        yet, and an untracked file that the user cannot read. A tracked file
        that the user cannot read is an error: a restore would write over it."""
        def add(*args: str, check: bool = True) -> Any:
            return subprocess.run(
                ["git", *git_extra_args(), "add", "-A", *args],
                cwd=self.repo,
                capture_output=True,
                env={**env, "LC_ALL": "C"},
                check=check,
                timeout=CHECKPOINT_GIT_TIMEOUT,
            )

        try:
            add()
        except subprocess.CalledProcessError:
            errors = add("--ignore-errors", check=False).stderr.replace(b"\r\n", b"\n")
            refused = re.findall(
                rb"^error: '(.+?)/' does not have a commit checked out$", errors, re.MULTILINE | re.DOTALL,
            )
            closed = re.findall(
                rb'^error: open\("(.+?)"\): Permission denied$', errors, re.MULTILINE | re.DOTALL,
            )
            if closed and not self._git_names(
                "ls-files", "-z", "--", *(":(top,literal)" + os.fsdecode(name) for name in closed), env=env,
            ):
                refused += closed
            if not refused:
                raise
            # Again with a check: another error must still fail.
            add("--", ":/", *(":(top,exclude,literal)" + os.fsdecode(name) for name in refused))

    def _add_unfiltered(self, names: frozenset, env: dict) -> None:
        """Store the bytes on disk of each file that a disabled filter handles.

        The copied index has the filter output for a file that did not change,
        and ``add -A`` does not read such a file again.
        """
        top = self._git_names("rev-parse", "--show-toplevel")[0].rstrip("\r\n")
        run = dict(cwd=top, capture_output=True, env=env, check=True, timeout=CHECKPOINT_GIT_TIMEOUT)
        files = subprocess.run(["git", *git_extra_args(), "ls-files", "-z"], **run).stdout
        attrs = subprocess.run(
            ["git", *git_extra_args(), "check-attr", "-z", "--stdin", "filter"], input=files, **run,
        ).stdout.split(b"\0")
        filtered = [
            path for path, value in zip(attrs[::3], attrs[2::3]) if os.fsdecode(value) in names
        ]
        if filtered:
            subprocess.run(
                ["git", "--literal-pathspecs", *git_extra_args(), "add", "--renormalize",
                 "--pathspec-from-file=-", "--pathspec-file-nul"],
                input=b"\0".join(filtered) + b"\0", **run,
            )

    def _write_worktree_tree(self) -> str:
        """Write the files on disk as one git tree. The index does not change.

        The tree has each tracked file and each untracked file that git does
        not ignore. Raises on an error.
        """
        git_dir = subprocess.run(
            ["git", *git_extra_args(), "rev-parse", "--git-dir"],
            cwd=self.repo,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            check=True,
            timeout=CHECKPOINT_GIT_TIMEOUT,
        ).stdout.strip()
        # The temp index is inside the .git directory, so git accepts its path.
        git_dir = os.path.abspath(os.path.join(self.repo, git_dir))
        index_path = os.path.join(git_dir, f"index.checkpoint.{uuid.uuid4().hex}")
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = index_path
        filters, filters_off = local_filters_off(self.repo, CHECKPOINT_GIT_TIMEOUT)
        env.update(filters_off)
        try:
            # A copy of the index knows which tracked files did not change, so git
            # does not read them again. copy2 keeps the time of the index: git
            # compares it with the time of each file.
            try:
                shutil.copy2(os.path.join(git_dir, "index"), index_path)
            except FileNotFoundError:
                pass  # A new repository has no index.
            else:
                self._clear_index_flags(env)
            self._add_all(env)
            if filters:
                self._add_unfiltered(filters, env)
            return subprocess.run(
                ["git", *git_extra_args(), "write-tree"],
                cwd=self.repo,
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                env=env,
                check=True,
                timeout=CHECKPOINT_GIT_TIMEOUT,
            ).stdout.strip()
        finally:
            try:
                os.unlink(index_path)
            except OSError:
                pass

    def forget_turns_from(self, user_ordinal: int, session_id: Optional[str] = None) -> None:
        """A new turn starts at ``user_ordinal``: older stamps at or after it are void.

        They come from turns that an edited message replaced. The checkpoints
        stay in the list as plain restore points.
        """
        if not self._enabled:
            return
        sid = self._resolve_session_id(session_id) or ""
        with _META_LOCK:
            checkpoints = self._list_raw_checkpoints()
            changed = False
            moved: dict[str, Any] = {}
            for checkpoint in checkpoints:
                key = _turn_key(checkpoint)
                if key is not None and key[0] == sid and key[1] >= user_ordinal:
                    del checkpoint["user_ordinal"]
                    changed = True
                    # The files of the user stay on disk, so an older turn keeps the record.
                    if checkpoint.get("user_work"):
                        moved.setdefault("user_work", []).extend(checkpoint.pop("user_work"))
                    if checkpoint.get("tree_after"):
                        moved["tree_after"] = checkpoint.pop("tree_after")
            turn = self._latest_turn(checkpoints, session_id) if moved else None
            if turn is not None:
                turn["user_work"] = (turn.get("user_work") or []) + moved.pop("user_work", [])
                turn.update(moved)
            if changed:
                self._write_checkpoints(checkpoints)

    def _latest_turn(self, checkpoints: list[dict[str, Any]], session_id: Optional[str]) -> Optional[dict[str, Any]]:
        """The first checkpoint of the newest turn of this session that has one."""
        sid = self._resolve_session_id(session_id) or ""
        keys = [key for cp in checkpoints if (key := _turn_key(cp)) is not None and key[0] == sid]
        newest = max(keys, default=None)
        return next((cp for cp in checkpoints if newest and _turn_key(cp) == newest), None)

    def note_agent_work(self, working: bool, session_id: Optional[str] = None) -> None:
        """Record the files on disk when the agent stops its work and when it starts again.

        What changes between the two is the work of the user, and "Edit
        message" keeps it. The pairs of trees belong to the turn before them.
        Without a checkpoint of a turn there is nothing to keep files from.

        When the start was too slow to record, the next record closes the pair.
        It then also has the work of the agent: a kept file is better than a
        lost one, and the notice names it.
        """
        if not self._enabled or time.monotonic() < _TOO_SLOW_UNTIL.get(self.repo, 0.0):
            return
        sid = self._resolve_session_id(session_id) or ""
        checkpoints = self._list_raw_checkpoints()
        if self._latest_turn(checkpoints, session_id) is None or (working and not _open_record(checkpoints, sid)):
            return
        try:
            tree = self._write_worktree_tree()
        except subprocess.TimeoutExpired:
            _TOO_SLOW_UNTIL[self.repo] = time.monotonic() + CHECKPOINT_RETRY_AFTER
            return
        with _META_LOCK:
            checkpoints = self._list_raw_checkpoints()
            turn = self._latest_turn(checkpoints, session_id)
            if turn is None:
                return
            record = _open_record(checkpoints, sid)
            if record is not None:
                before = record.pop("tree_after")
                if before != tree:
                    record.setdefault("user_work", []).append([before, tree])
            if not working:
                turn["tree_after"] = tree
            self._write_checkpoints(checkpoints)

    def user_changed_files(self, user_ordinal: int, session_id: Optional[str] = None) -> set[str]:
        """Files that changed after turn ``user_ordinal`` while the agent did not work."""
        sid = self._resolve_session_id(session_id) or ""
        pairs: list[list[str]] = []
        for checkpoint in self._list_raw_checkpoints():
            key = _turn_key(checkpoint)
            if key is None or key[0] != sid or key[1] < user_ordinal:
                continue
            pairs += checkpoint.get("user_work") or []
        return {name for old, new in pairs for name in self._changed_names(old, new)}

    def files_now(self) -> Optional[str]:
        """The files on disk as one git tree for ``changed_since``, or None."""
        try:
            return self._write_worktree_tree() if self._enabled else None
        except (OSError, subprocess.SubprocessError) as exc:
            note("checkpoints.files_now", exc)
            return None

    def changed_since(self, tree: str) -> set[str]:
        """Files that changed on disk since ``files_now`` gave *tree*."""
        now = self.files_now()
        return set(self._changed_names(tree, now)) if now else set()

    def _changed_names(self, old: str, new: str) -> list[str]:
        return self._git_names("diff-tree", "-r", "-z", "--name-only", "--no-renames", "--relative", old, new)

    def find_rewind_checkpoint(
        self,
        user_ordinal: int,
        session_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Pick a checkpoint that restores disk to the cut user turn.

        Pre-mutation snapshots are stamped with the in-progress ``user_ordinal``.
        Restoring the earliest checkpoint with ``user_ordinal >= cut`` undoes
        file edits from that turn onward (Cursor/Hermes edit-prior parity).

        Preference order:
        1. Earliest checkpoint stamped with the exact cut ordinal
        2. Earliest checkpoint stamped with a greater ordinal (later-turn
           mutation — its pre-write tree is still correct at the cut when the
           cut turn itself never mutated files)
        3. Else ``None`` (caller must keep transcript rewind and be honest that
           disk was not restored — never pretend)

        Checkpoints are stored in the order in which they were made. When git
        dropped the commit of the right one, the answer is ``None``: a later
        one already has edits of the cut turn.
        """
        if not self._enabled or user_ordinal < 0:
            return None

        at_or_after = [
            cp for cp in self._session_checkpoints(session_id)
            if (key := _turn_key(cp)) is not None and key[1] >= user_ordinal
        ]
        exact = [cp for cp in at_or_after if cp["user_ordinal"] == user_ordinal]
        target = (exact or at_or_after)[:1]
        return next(iter(self._filter_existing_commits(target)), None)

    def list(self, session_id: Optional[str] = None) -> list[dict[str, Any]]:
        """
        Returns checkpoints for the active session that still exist in Git.

        Entries stamped with session_id must match. Legacy entries without
        session_id are included only for this repo's store (metadata is already
        repo_hash-keyed) and never leak across repos.
        """
        if not self._enabled:
            return []
        return self._filter_existing_commits(self._session_checkpoints(session_id))

    def _session_checkpoints(self, session_id: Optional[str]) -> list[dict[str, Any]]:
        raw = self._list_raw_checkpoints()
        active = self._resolve_session_id(session_id)
        filtered: list[dict[str, Any]] = []
        for cp in raw:
            stamped = cp.get("session_id")
            if stamped:
                # Stamped rows require an active session match — never dump
                # every session's restore points when session_id is unset.
                if active is not None and stamped == active:
                    filtered.append(cp)
                continue
            # Legacy (no session_id): repo-bound via meta file — safe to show
            # alongside the active session's own checkpoints for this workspace.
            filtered.append(cp)
        return filtered

    def _open_checkpoint(
        self, checkpoint_id: str, session_id: Optional[str], expected_repo: Optional[str],
    ) -> tuple[str, Optional[str]]:
        """``(full commit id, None)`` when this session can use it, else ``("", error)``.

        Git also takes a short id, so the id is made full before the check of
        its session.
        """
        repo_err = self._repo_mismatch_error(expected_repo)
        if repo_err:
            return "", repo_err
        missing = f"Checkpoint {checkpoint_id} not found in Git"
        if not checkpoint_id or checkpoint_id.startswith("-"):
            return "", missing
        try:
            res = subprocess.run(
                ["git", *git_extra_args(), "rev-parse", "--verify", "--quiet",
                 f"{checkpoint_id}^" + "{commit}"],
                cwd=self.repo,
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=CHECKPOINT_GIT_TIMEOUT,
            )
        except Exception as e:
            return "", f"Failed to verify checkpoint: {e}"
        if res.returncode != 0:
            return "", missing
        full_id = res.stdout.strip()
        session_err = self._session_access_error(self._find_checkpoint(full_id), session_id)
        return ("", session_err) if session_err else (full_id, None)

    def restore(
        self,
        checkpoint_id: str,
        session_id: Optional[str] = None,
        expected_repo: Optional[str] = None,
        keep: frozenset = frozenset(),
    ) -> dict[str, Any]:
        """
        Restores the working tree files to match the checkpoint,
        without moving HEAD/branch. Auto-snapshots the current state first
        so restore is undoable. A file in ``keep`` stays as it is.
        """
        if not self._enabled:
            return {
                "ok": False,
                "error": "Checkpoints disabled: repository is not a git worktree",
            }

        checkpoint_id, error = self._open_checkpoint(checkpoint_id, session_id, expected_repo)
        if error:
            return {"ok": False, "error": error}

        # 1. Capture current state as auto-snapshot (for undo capability)
        active = self._resolve_session_id(session_id)
        auto_label = f"Auto-snapshot before restoring {checkpoint_id[:8]}"
        auto_snapshot_id = self.snapshot(
            label=auto_label,
            trigger="restore_checkpoint",
            session_id=active,
        )
        if not auto_snapshot_id:
            return {"ok": False, "error": "Failed to create auto-snapshot before restore"}

        disk_changed = False
        try:
            # 2. Get list of files in checkpoint and in current state
            checkpoint_files = set(self._ls_files(checkpoint_id))
            current_files = set(self._ls_files(auto_snapshot_id))

            # The auto-snapshot has no copy of a file that the user cannot read,
            # so a restore over that file has no way back.
            for f_rel in sorted(checkpoint_files - current_files - keep):
                abs_path = os.path.join(self.repo, f_rel)
                if os.path.isfile(abs_path) and not os.access(abs_path, os.R_OK):
                    return {
                        "ok": False,
                        "error": f"Cannot read {_shown(f_rel)}, so a restore would lose its text",
                        "auto_snapshot_id": auto_snapshot_id,
                    }

            # 3. Delete files created since the checkpoint (untracked/new)
            to_delete = current_files - checkpoint_files - keep
            for f_rel in to_delete:
                # The parent only: the file can be a link, and its target stays.
                parent, name = os.path.split(os.path.join(self.repo, f_rel))
                abs_path = os.path.join(os.path.realpath(parent), name)
                # Security: realpath-confinement check to prevent escaping repo
                if _within(self.repo, abs_path):
                    if os.path.isfile(abs_path) or os.path.islink(abs_path):
                        try:
                            os.unlink(abs_path)
                            disk_changed = True
                            self._remove_empty_dirs(abs_path)
                        except Exception:
                            pass

            # 4. Git checkout files from the checkpoint commit directly to worktree.
            # A checkpoint with no files has nothing to check out, and git
            # calls that an error.
            env = {**os.environ, **self._filters_off(checkpoint_id)}
            to_write = checkpoint_files - keep
            if to_write:
                disk_changed = True  # git can write a part of the files before it fails.
                # The names go on stdin: a long list does not fit a Windows command line.
                names = b"\0".join(os.fsencode(name) for name in sorted(to_write)) + b"\0" if keep else None
                checkout_res = subprocess.run(
                    ["git", *git_extra_args(), "checkout", checkpoint_id, "--", "."] if names is None else
                    ["git", "--literal-pathspecs", *git_extra_args(), "checkout",
                     "--pathspec-from-file=-", "--pathspec-file-nul", checkpoint_id],
                    cwd=self.repo,
                    env=env,
                    input=names,
                    capture_output=True,
                    timeout=CHECKPOINT_GIT_TIMEOUT,
                )
                if checkout_res.returncode != 0:
                    return {
                        "ok": False,
                        "error": f"Git checkout failed during restore: {checkout_res.stderr.decode('utf-8', 'replace').strip()}",
                        "auto_snapshot_id": auto_snapshot_id,
                        "disk_changed": True,
                    }

            # 5. Reset the index so that restored modifications are unstaged relative to HEAD
            subprocess.run(
                ["git", *git_extra_args(), "reset"],
                cwd=self.repo,
                env=env,
                capture_output=True,
                timeout=CHECKPOINT_GIT_TIMEOUT,
            )

            return {
                "ok": True,
                "restored_files": sorted(_shown(name) for name in to_write),
                "kept_files": sorted(
                    _shown(name) for name in keep & set(self._changed_names(checkpoint_id, auto_snapshot_id))
                ) if keep else [],
                "auto_snapshot_id": auto_snapshot_id,
            }

        except Exception as e:
            return {
                "ok": False,
                "error": f"Restore failed with error: {e}",
                "auto_snapshot_id": auto_snapshot_id,
                "disk_changed": disk_changed,
            }

    def diff(
        self,
        checkpoint_id: str,
        session_id: Optional[str] = None,
        expected_repo: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Returns the unified diff between the checkpoint commit's tree and the CURRENT working tree.
        """
        if not self._enabled:
            return {
                "ok": False,
                "error": "Checkpoints disabled: repository is not a git worktree",
            }

        checkpoint_id, error = self._open_checkpoint(checkpoint_id, session_id, expected_repo)
        if error:
            return {"ok": False, "error": error}

        try:
            # Two trees, so an untracked file compares by its text. The status
            # says what a restore does to the file.
            now = self._write_worktree_tree()
            fields = iter(self._git_names(
                "diff", *GIT_DIFF_CONTENT_ARGS, "--name-status", "-z", "--no-renames",
                "--relative", checkpoint_id, now,
            ))
            restores_as = {"D": "added", "A": "removed"}
            files_list = [
                {"path": _shown(name), "status": restores_as.get(status[:1], "modified")}
                for status, name in zip(fields, fields)
            ]
            files_list.sort(key=lambda x: x["path"])

            diff_res = subprocess.run(
                ["git", *git_extra_args(), "-c", "core.quotePath=false", "diff",
                 *GIT_DIFF_CONTENT_ARGS, "--relative", checkpoint_id, now],
                cwd=self.repo,
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=CHECKPOINT_GIT_TIMEOUT,
            )
            
            diff_text = diff_res.stdout or ""
            truncated = False
            max_size = 200000
            if len(diff_text) > max_size:
                diff_text = diff_text[:max_size] + "\n[Diff truncated...]"
                truncated = True

            return {
                "ok": True,
                "diff": diff_text,
                "files": files_list,
                "truncated": truncated,
            }

        except Exception as e:
            return {"ok": False, "error": f"Failed to generate diff: {e}"}

    def _filter_existing_commits(self, raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return only checkpoints whose commit still exists, using a SINGLE
        `git cat-file --batch-check` process instead of one `git cat-file -e`
        spawn per checkpoint (that was an N+1: process startup per item, scaling
        with checkpoint count). One stdin-fed batch call replaces N spawns."""
        if not raw:
            return []
        ids = [cp["id"] for cp in raw]
        try:
            proc = subprocess.run(
                ["git", *git_extra_args(), "cat-file", "--batch-check=%(objecttype)"],
                cwd=self.repo,
                input="\n".join(f"{i}^{{commit}}" for i in ids),
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=CHECKPOINT_GIT_TIMEOUT,
            )
        except Exception:
            return []
        lines = proc.stdout.splitlines()
        valid = []
        for cp, line in zip(raw, lines):
            # "commit" => the ref resolves to a commit; anything else
            # ("... missing", a different type) => skip.
            if line.strip() == "commit":
                valid.append(cp)
        return valid

    def _list_raw_checkpoints(self) -> list[dict[str, Any]]:
        if not self._meta_file or not self._meta_file.exists():
            return []
        try:
            with open(self._meta_file, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception:
            pass
        return []

    def _save_metadata(
        self,
        commit_sha: str,
        label: str,
        trigger: str,
        head_sha: Optional[str],
        session_id: Optional[str] = None,
        user_ordinal: Optional[int] = None,
    ) -> None:
        if not self._meta_dir or not self._meta_file:
            return
        try:
            entry: dict[str, Any] = {
                "id": commit_sha,
                "label": label,
                "trigger": trigger,
                "timestamp": int(time.time()),
                "head": head_sha,
                "repo_hash": self._repo_hash,
                "raw_bytes": True,
            }
            sid = self._resolve_session_id(session_id)
            if sid:
                entry["session_id"] = sid
            if isinstance(user_ordinal, int) and not isinstance(user_ordinal, bool) and user_ordinal >= 0:
                entry["user_ordinal"] = user_ordinal
            with _META_LOCK:
                self._write_checkpoints(_pruned([*self._list_raw_checkpoints(), entry]))
        except Exception as e:
            import sys
            print(f"Checkpoint error saving metadata: {e}", file=sys.stderr)

    def _write_checkpoints(self, checkpoints: list[dict[str, Any]]) -> None:
        self._meta_dir.mkdir(parents=True, exist_ok=True)
        temp_file = str(self._meta_file) + ".tmp"
        with open(temp_file, "w", encoding="utf-8", newline="\n") as f:
            json.dump(checkpoints, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_file, self._meta_file)

    def _ls_files(self, commit_sha: str) -> list[str]:
        """Files of a checkpoint in this workspace. Raises on an error: a
        restore deletes each file that is not in this list."""
        return self._git_names("ls-tree", "-r", "-z", "--name-only", commit_sha)

    def _remove_empty_dirs(self, file_path: str) -> None:
        parent = os.path.dirname(file_path)
        while parent and parent != self.repo and len(parent) > len(self.repo):
            try:
                if not os.listdir(parent):
                    os.rmdir(parent)
                    parent = os.path.dirname(parent)
                else:
                    break
            except Exception:
                break

    def hunk_tracker(self, session_id: Optional[str] = None) -> Any:
        """Live per-hunk Agent vs External attribution for this store."""
        from .checkpoint_hunks import CheckpointHunkTracker

        return CheckpointHunkTracker(self, session_id=session_id)
