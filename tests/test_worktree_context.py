from types import SimpleNamespace
import subprocess
import json

import pytest
from harness.api.worktrees import WorktreeServices
from harness import http_routes, worktrees


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


@pytest.fixture
def context(tmp_path, monkeypatch):
    repos = []
    for name in ('a', 'b'):
        repo = tmp_path / name
        repo.mkdir()
        git(repo, 'init', '-q')
        git(repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '--allow-empty', '-qm', 'initial')
        repos.append(str(repo))
    monkeypatch.setattr(worktrees, '_WORKTREES_JSON', str(tmp_path / 'settings.json'))
    cfg = SimpleNamespace(repo=repos[0])
    svc = WorktreeServices(cfg, bool)
    class Services(SimpleNamespace):
        def __getattr__(self, name):
            return lambda *a, **k: None
    services = Services(worktree_services=lambda: svc)
    handler = SimpleNamespace(_send=lambda code, payload: (code, json.loads(payload)))
    gets = {path: (lambda qs, fn=fn: fn(handler, None, qs))
            for path, fn in http_routes.build_get_routes(services).items()}
    posts = {path: (lambda body, fn=fn: fn(handler, body))
             for path, fn in http_routes.build_post_json_routes(services).items()}
    return repos, cfg, gets, posts


def test_two_repo_stale_add_is_rejected(context):
    (a, b), cfg, gets, posts = context
    code, listing = gets['/api/worktrees']({})
    assert code == 200
    cfg.repo = b
    code, result = posts['/api/worktrees/add']({'repo': a, 'branch': 'stale'})
    assert code == 409
    assert 'stale' not in git(b, 'branch', '--list')
    assert listing['repo'] == a



def test_admin_limit_cleans_eligible_trees_and_reports_skips(context):
    from pathlib import Path
    (a, b), cfg, gets, posts = context
    dirty = Path(worktrees.add_worktree(a, 'dirty-limit')['path'])
    (dirty / 'untracked').write_text('keep')
    clean = Path(worktrees.add_worktree(a, 'clean-limit')['path'])
    code, result = posts['/api/worktrees/max']({'repo': a, 'max': 1})
    assert code == 200
    assert dirty.is_dir() and not clean.exists()
    assert result['cleanup']['count'] == 1
    code, new = posts['/api/worktrees/add']({'repo': a, 'branch': 'new-limit'})
    assert code == 200
    assert Path(new['path']).is_dir()
    assert dirty.is_dir()
    assert new['cleanup']['remaining'] == 2
    assert new['cleanup']['skipped']
