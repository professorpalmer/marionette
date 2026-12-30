#!/usr/bin/env python3
"""Release CI helpers: tree-green tests check, same-tree installer reuse.

Green CI Before Tag stays: a successful `tests` workflow must exist for this
git tree (commit or dev-PR merge with the same tree). release.yml must not
re-run pytest. See docs/develop/releasing.md.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Dict, Iterable, List, Optional


REQUIRED_INSTALLER_NAMES = ("installer-mac", "installer-win", "installer-linux")
MAC_BUNDLE_IDENTIFIER = "com.marionette.app"


def matching_green_run(
    target_tree,  # type: str
    runs,  # type: Iterable[Dict[str, Any]]
    tree_for_sha,  # type: Callable[[str], Optional[str]]
):
    # type: (...) -> Optional[Dict[str, Any]]
    """Return the first successful tests run whose head commit tree matches."""
    if not target_tree:
        return None
    for run in runs:
        conclusion = run.get("conclusion")
        if conclusion not in (None, "", "success"):
            continue
        head = run.get("headSha") or run.get("head_sha") or ""
        if not head:
            continue
        tree = tree_for_sha(head)
        if tree and tree == target_tree:
            return run
    return None


def should_skip_push_suite(
    in_main,  # type: bool
    target_tree,  # type: str
    runs,  # type: Iterable[Dict[str, Any]]
    tree_for_sha,  # type: Callable[[str], Optional[str]]
    current_run_id=None,  # type: Optional[Any]
):
    # type: (...) -> bool
    """True when this push has no code that a tests run did not see.

    Only a commit that is already in main can skip. The head of a release
    pull request is not in main, so it always runs, and its checks are the
    required checks of the pull request. A tree with no green run is tested.
    """
    if not in_main:
        return False
    current = str(current_run_id or "")
    others = [
        run
        for run in filter_successful_runs(runs)
        if str(run.get("databaseId") or run.get("id") or "") != current or not current
    ]
    return matching_green_run(target_tree, others, tree_for_sha) is not None


def is_in_main(sha):
    # type: (str) -> bool
    """True when origin/main contains this commit."""
    return (
        subprocess.call(["git", "merge-base", "--is-ancestor", sha, "origin/main"]) == 0
    )


def write_github_output(name, value, path=None):
    # type: (str, str, Optional[str]) -> None
    dest = path if path is not None else os.environ.get("GITHUB_OUTPUT")
    if not dest:
        return
    with open(dest, "a", encoding="utf-8") as handle:
        handle.write("{}={}\n".format(name, value))


def matching_installer_run(
    target_tree,  # type: str
    runs,  # type: Iterable[Dict[str, Any]]
    tree_for_sha,  # type: Callable[[str], Optional[str]]
    artifact_names_for_run,  # type: Callable[[Dict[str, Any]], Iterable[str]]
    platform,  # type: str
    skip_run_ids=None,  # type: Optional[Iterable[Any]]
):
    # type: (...) -> Optional[Dict[str, Any]]
    """Return a successful release run that already built this tree's installer."""
    skip = {str(x) for x in (skip_run_ids or ()) if x is not None}
    wanted = "installer-{}".format(platform)
    for run in runs:
        run_id = run.get("databaseId") or run.get("id")
        if run_id is not None and str(run_id) in skip:
            continue
        conclusion = run.get("conclusion")
        if conclusion not in (None, "", "success"):
            continue
        head = run.get("headSha") or run.get("head_sha") or ""
        if not head:
            continue
        tree = tree_for_sha(head)
        if not tree or tree != target_tree:
            continue
        names = set(artifact_names_for_run(run))
        if wanted in names:
            return run
    return None


def git_tree_sha(rev="HEAD"):
    # type: (str) -> str
    return subprocess.check_output(
        ["git", "rev-parse", "{}^{{tree}}".format(rev)],
        text=True,
    ).strip()


def _folder_tree(rev, folder):
    # type: (str, str) -> str
    """The tree of a folder at a commit, or "" when this checkout does not have it."""
    out = subprocess.run(["git", "rev-parse", "--verify", "-q", "{}:{}".format(rev, folder)],
                         stdout=subprocess.PIPE, universal_newlines=True)
    return out.stdout.strip() if rev and out.returncode == 0 else ""


def git_commit_sha(rev="HEAD"):
    # type: (str) -> str
    return subprocess.check_output(
        ["git", "rev-parse", "{}^{{commit}}".format(rev)],
        text=True,
    ).strip()


def _gh_json(args, repo=None):
    # type: (List[str], Optional[str]) -> Any
    cmd = ["gh"] + args
    if repo and "--repo" not in args:
        cmd[1:1] = ["--repo", repo]
    return json.loads(subprocess.check_output(cmd, text=True))


def _detect_repo():
    # type: () -> str
    env = os.environ.get("GITHUB_REPOSITORY") or ""
    if env:
        return env
    data = json.loads(
        subprocess.check_output(
            ["gh", "repo", "view", "--json", "nameWithOwner"],
            text=True,
        )
    )
    return data["nameWithOwner"]


def _commit_tree_via_api(repo, sha):
    # type: (str, str) -> Optional[str]
    try:
        payload = json.loads(
            subprocess.check_output(
                ["gh", "api", "repos/{}/commits/{}".format(repo, sha)],
                text=True,
            )
        )
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return None
    commit = payload.get("commit") or {}
    tree = commit.get("tree") or {}
    sha_out = tree.get("sha")
    return sha_out if isinstance(sha_out, str) and sha_out else None


def _tree_resolver(repo):
    # type: (str) -> Callable[[str], Optional[str]]
    cache = {}  # type: Dict[str, Optional[str]]

    def tree_for(sha):
        # type: (str) -> Optional[str]
        if sha in cache:
            return cache[sha]
        tree = None
        # Prefer local git when the object exists (tag checkout is
        # fetch-depth 0, so dev-PR parent SHAs resolve without the API).
        try:
            tree = git_tree_sha(sha)
        except subprocess.CalledProcessError:
            tree = None
        if not tree:
            tree = _commit_tree_via_api(repo, sha)
        cache[sha] = tree
        return tree

    return tree_for


def filter_successful_runs(runs):
    # type: (Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]
    """Keep conclusion=success only.

    Do not pass ``gh run list --status success``: on tag jobs GITHUB_TOKEN
    has omitted dev-PR successes, so ``tests-already-green`` failed and
    signed mac artifacts never published.
    """
    out = []
    for run in runs:
        if run.get("conclusion") == "success":
            out.append(run)
    return out


def _list_workflow_runs(repo, workflow, limit):
    # type: (str, str, int) -> List[Dict[str, Any]]
    return _gh_json(
        [
            "run",
            "list",
            "--workflow",
            workflow,
            "--limit",
            str(limit),
            "--json",
            "headSha,databaseId,url,event,displayTitle,conclusion",
        ],
        repo=repo,
    )


def _list_successful_tests_runs(repo, limit):
    # type: (str, int) -> List[Dict[str, Any]]
    return filter_successful_runs(_list_workflow_runs(repo, "tests", limit))


def _list_successful_release_runs(repo, limit):
    # type: (str, int) -> List[Dict[str, Any]]
    return filter_successful_runs(_list_workflow_runs(repo, "release", limit))


def _artifact_names(repo, run):
    # type: (str, Dict[str, Any]) -> List[str]
    run_id = run.get("databaseId") or run.get("id")
    if run_id is None:
        return []
    try:
        payload = json.loads(
            subprocess.check_output(
                [
                    "gh",
                    "api",
                    "repos/{}/actions/runs/{}/artifacts".format(repo, run_id),
                ],
                text=True,
            )
        )
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return []
    artifacts = payload.get("artifacts") or []
    names = []
    for item in artifacts:
        name = item.get("name")
        if isinstance(name, str) and name:
            names.append(name)
    return names


def cmd_require_green(args):
    # type: (argparse.Namespace) -> int
    repo = args.repo or _detect_repo()
    rev = args.sha
    target_tree = git_tree_sha(rev)
    target_commit = git_commit_sha(rev)
    runs = _list_successful_tests_runs(repo, args.limit)
    match = matching_green_run(target_tree, runs, _tree_resolver(repo))
    if match is None:
        sys.stderr.write(
            "No successful `tests` workflow for tree {} (commit {}).\n"
            "Wait for dev->main PR tests if merge^{{tree}} matches, or for "
            "main tests if a conflict resolution changed the tree.\n".format(
                target_tree, target_commit
            )
        )
        return 1
    # `desktop` runs only for a commit that changes desktop/, so compare that folder alone.
    folder = _folder_tree(target_commit, "desktop")
    if folder and not any(
        _folder_tree(run.get("headSha") or "", "desktop") == folder
        for run in filter_successful_runs(_list_workflow_runs(repo, "desktop", args.limit))
    ):
        sys.stderr.write("No successful `desktop` workflow for the desktop/ of commit {}.\n".format(target_commit))
        return 1
    url = match.get("url") or ""
    head = match.get("headSha") or match.get("head_sha") or ""
    sys.stdout.write(
        "tests workflow green for tree {} via {} {}\n".format(target_tree, head, url)
    )
    return 0


def cmd_skip_if_green(args):
    # type: (argparse.Namespace) -> int
    """Always exit 0. Set skip_suite=true when this push can reuse a green tree."""
    event_name = args.event or os.environ.get("GITHUB_EVENT_NAME") or ""
    if (event_name or "") != "push":
        write_github_output("skip_suite", "false")
        sys.stdout.write("skip_suite=false event={}\n".format(event_name))
        return 0
    try:
        repo = args.repo or _detect_repo()
        current_run = args.run_id or os.environ.get("GITHUB_RUN_ID") or ""
        target_tree = git_tree_sha(args.sha)
        runs = _list_workflow_runs(repo, "tests", args.limit)
        skip = should_skip_push_suite(
            is_in_main(args.sha),
            target_tree,
            runs,
            _tree_resolver(repo),
            current_run,
        )
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError, TypeError, ValueError) as exc:
        write_github_output("skip_suite", "false")
        sys.stdout.write("skip_suite=false lookup failed: {}\n".format(exc))
        return 0
    write_github_output("skip_suite", "true" if skip else "false")
    if skip:
        sys.stdout.write(
            "skip_suite=true tree {} already has a successful tests run\n".format(
                target_tree
            )
        )
    else:
        sys.stdout.write(
            "skip_suite=false event={} tree {}\n".format(event_name, target_tree)
        )
    return 0


def cmd_adopt_installers(args):
    # type: (argparse.Namespace) -> int
    repo = args.repo or _detect_repo()
    platform = args.platform
    if platform not in ("mac", "win", "linux"):
        sys.stderr.write("platform must be mac, win, or linux\n")
        return 2
    target_tree = git_tree_sha(args.sha)
    skip_ids = []
    current = os.environ.get("GITHUB_RUN_ID")
    if current:
        skip_ids.append(current)
    runs = _list_successful_release_runs(repo, args.limit)
    resolver = _tree_resolver(repo)

    def names_for(run):
        # type: (Dict[str, Any]) -> List[str]
        return _artifact_names(repo, run)

    match = matching_installer_run(
        target_tree,
        runs,
        resolver,
        names_for,
        platform,
        skip_run_ids=skip_ids,
    )
    if match is None:
        sys.stderr.write(
            "No reusable installer-{} artifact for tree {}.\n".format(
                platform, target_tree
            )
        )
        return 1
    run_id = match.get("databaseId") or match.get("id")
    out_dir = args.out
    os.makedirs(out_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="marionette-adopt-")
    try:
        subprocess.check_call(
            [
                "gh",
                "run",
                "download",
                str(run_id),
                "--repo",
                repo,
                "-n",
                "installer-{}".format(platform),
                "-D",
                tmp,
            ]
        )
        moved = _flatten_installer_files(tmp, out_dir)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not moved:
        sys.stderr.write(
            "adopter downloaded installer-{} from run {} but found no assets\n".format(
                platform, run_id
            )
        )
        return 1
    if platform == "mac":
        verdict = verify_mac_release_dir(out_dir)
        if not verdict.get("ok"):
            for path in moved:
                try:
                    os.remove(path)
                except OSError:
                    pass
            sys.stderr.write(
                "refusing unsigned mac adopt from run {}: {}\n".format(
                    run_id, verdict.get("error") or "Developer ID check failed"
                )
            )
            return 1
    if platform == "linux" and not linux_release_has_appimage(out_dir):
        for path in moved:
            try:
                os.remove(path)
            except OSError:
                pass
        sys.stderr.write(
            "refusing empty linux adopt from run {}: no .AppImage\n".format(run_id)
        )
        return 1
    sys.stdout.write(
        "adopted installer-{} from run {} ({}) for tree {}\n".format(
            platform, run_id, match.get("url") or "", target_tree
        )
    )
    return 0


def _flatten_installer_files(src_dir, dest_dir):
    # type: (str, str) -> List[str]
    """Copy installer/feed files to dest_dir regardless of artifact nesting."""
    wanted_ext = (".dmg", ".zip", ".exe", ".appimage", ".blockmap", ".json")
    moved = []
    for root, _dirs, files in os.walk(src_dir):
        for name in files:
            lower = name.lower()
            keep = lower.endswith(wanted_ext) or (
                lower.startswith("latest") and lower.endswith(".yml")
            )
            if not keep:
                continue
            dest = os.path.join(dest_dir, name)
            shutil.copy2(os.path.join(root, name), dest)
            moved.append(dest)
    return moved


def parse_mac_codesign_dump(text):
    # type: (str) -> Dict[str, Any]
    """Parse `codesign -dv --verbose=4` output (fields land on stderr)."""
    identifier = ""
    team = ""
    developer_id = False
    adhoc = False
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if line.startswith("Identifier="):
            identifier = line.split("=", 1)[1].strip()
        elif line.startswith("TeamIdentifier="):
            team = line.split("=", 1)[1].strip()
        elif line.startswith("Authority=Developer ID Application"):
            developer_id = True
        elif line.startswith("Signature=adhoc") or "adhoc,linker-signed" in line:
            adhoc = True
    ok = (
        identifier == MAC_BUNDLE_IDENTIFIER
        and developer_id
        and bool(team)
        and team != "not set"
        and not adhoc
    )
    return {
        "ok": ok,
        "identifier": identifier,
        "team": team,
        "developer_id": developer_id,
        "adhoc": adhoc,
    }


def linux_release_has_appimage(directory):
    # type: (str) -> bool
    if not directory or not os.path.isdir(directory):
        return False
    for name in os.listdir(directory):
        if name.endswith(".AppImage"):
            return True
    return False


def find_mac_update_zip(directory):
    # type: (str) -> Optional[str]
    if not directory or not os.path.isdir(directory):
        return None
    names = sorted(os.listdir(directory))
    for name in names:
        lower = name.lower()
        if lower.endswith("-mac.zip") or lower.endswith("universal-mac.zip"):
            return os.path.join(directory, name)
    return None


def _codesign_dump_for_app(app_path):
    # type: (str) -> str
    proc = subprocess.run(
        ["codesign", "-dv", "--verbose=4", app_path],
        capture_output=True,
        text=True,
    )
    return (proc.stderr or "") + "\n" + (proc.stdout or "")


def inspect_mac_release_zip(zip_path):
    # type: (str) -> Dict[str, Any]
    if not zip_path or not os.path.isfile(zip_path):
        return {"ok": False, "error": "mac update zip not found"}
    tmp = tempfile.mkdtemp(prefix="marionette-mac-sig-")
    try:
        try:
            subprocess.check_call(["ditto", "-x", "-k", zip_path, tmp])
        except (OSError, subprocess.CalledProcessError) as exc:
            return {"ok": False, "error": "failed to extract mac zip: {}".format(exc)}
        app = os.path.join(tmp, "Marionette.app")
        if not os.path.isdir(app):
            for root, _dirs, _files in os.walk(tmp):
                if os.path.basename(root) == "Marionette.app" and os.path.isdir(root):
                    app = root
                    break
        if not os.path.isdir(app):
            return {"ok": False, "error": "Marionette.app missing from mac zip"}
        parsed = parse_mac_codesign_dump(_codesign_dump_for_app(app))
        if parsed.get("ok"):
            return parsed
        parsed["error"] = (
            "mac zip is not Developer ID signed "
            "(identifier={identifier} team={team} adhoc={adhoc})".format(
                identifier=parsed.get("identifier") or "?",
                team=parsed.get("team") or "?",
                adhoc=parsed.get("adhoc"),
            )
        )
        return parsed
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def verify_mac_release_dir(directory):
    # type: (str) -> Dict[str, Any]
    zip_path = find_mac_update_zip(directory)
    if zip_path is None:
        return {"ok": False, "error": "no *-mac.zip in {}".format(directory)}
    return inspect_mac_release_zip(zip_path)


def cmd_require_mac_signature(args):
    # type: (argparse.Namespace) -> int
    verdict = verify_mac_release_dir(args.dir)
    if not verdict.get("ok"):
        sys.stderr.write(
            "{}\n".format(verdict.get("error") or "mac zip failed Developer ID check")
        )
        return 1
    sys.stdout.write(
        "mac zip Developer ID ok identifier={} team={}\n".format(
            verdict.get("identifier") or "",
            verdict.get("team") or "",
        )
    )
    return 0


def build_parser():
    # type: () -> argparse.ArgumentParser
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    require = sub.add_parser(
        "require-green",
        help="fail unless a successful tests workflow exists for this tree",
    )
    require.add_argument("--sha", default="HEAD")
    require.add_argument("--repo", default="")
    require.add_argument("--limit", type=int, default=80)
    require.set_defaults(func=cmd_require_green)

    skip = sub.add_parser(
        "skip-if-green",
        help="set skip_suite when a successful tests run already covers this push tree",
    )
    skip.add_argument("--sha", default="HEAD")
    skip.add_argument("--repo", default="")
    skip.add_argument("--event", default="")
    skip.add_argument("--run-id", default="")
    skip.add_argument("--limit", type=int, default=80)
    skip.set_defaults(func=cmd_skip_if_green)

    adopt = sub.add_parser(
        "adopt-installers",
        help="download same-tree installer artifacts from a prior release run",
    )
    adopt.add_argument("--platform", required=True, choices=("mac", "win", "linux"))
    adopt.add_argument("--out", required=True)
    adopt.add_argument("--sha", default="HEAD")
    adopt.add_argument("--repo", default="")
    adopt.add_argument("--limit", type=int, default=20)
    adopt.set_defaults(func=cmd_adopt_installers)

    mac_sig = sub.add_parser(
        "require-mac-signature",
        help="fail unless webapp/release contains a Developer ID-signed mac zip",
    )
    mac_sig.add_argument("--dir", required=True)
    mac_sig.set_defaults(func=cmd_require_mac_signature)
    return parser


def main(argv=None):
    # type: (Optional[List[str]]) -> int
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
