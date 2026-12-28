from pathlib import Path
import subprocess

import pytest
from harness import worktrees


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / 'repo'
    root.mkdir()
    git(root, 'init', '-qb', 'main')
    git(root, 'config', 'user.name', 'Test')
    git(root, 'config', 'user.email', 'test@example.invalid')
    (root / 'tracked').write_text('original')
    (root / '.gitignore').write_text('ignored\n')
    git(root, 'add', '.')
    git(root, 'commit', '-qm', 'initial')
    return str(root)


def run_cleanup(repo, mode):
    if mode == 'limit':
        return worktrees.cleanup_old_worktrees(repo, 0)
    if mode == 'boot':
        return worktrees.reap_stale_managed_worktrees(repo)
    return worktrees.prune_orphan_edit_branches(repo)


@pytest.mark.parametrize('mode', ['limit', 'boot', 'branches'])
@pytest.mark.parametrize('protected', ['tracked', 'untracked', 'ignored', 'locked'])
def test_automatic_cleanup_preserves_protected_trees(repo, mode, protected):
    branch = 'release/v0.9.123' if mode == 'branches' else 'pmedit-protected'
    tree = Path(worktrees.add_worktree(repo, branch)['path'])
    if protected == 'locked':
        git(repo, 'worktree', 'lock', str(tree))
    else:
        (tree / protected).write_text('keep me')
    result = run_cleanup(repo, mode)
    assert tree.is_dir()
    if protected != 'locked':
        assert (tree / protected).read_text() == 'keep me'
    assert branch in git(repo, 'branch', '--format=%(refname:short)').splitlines()
    assert result['count'] == 0
    assert any(Path(item['path']) == tree and item['reason'] for item in result['skipped'])
    assert Path(repo, 'tracked').read_text() == 'original'



def unique_commit(repo, branch):
    git(repo, 'checkout', '-qb', branch)
    Path(repo, 'tracked').write_text(branch)
    git(repo, 'commit', '-qam', 'unique work')
    tip = git(repo, 'rev-parse', 'HEAD')
    git(repo, 'checkout', '-q', 'main')
    return tip


@pytest.mark.parametrize('branch', ['pmedit-unique', 'pmworker-unique',
                                    'feature-gone', 'release/v0.9.999',
                                    'dest', 'absorb/unique'])
def test_branch_prune_preserves_unmerged_commits(repo, branch):
    tip = unique_commit(repo, branch)
    if branch == 'feature-gone':
        git(repo, 'config', 'branch.feature-gone.remote', '.')
        git(repo, 'config', 'branch.feature-gone.merge', 'refs/heads/missing')
    result = worktrees.prune_orphan_edit_branches(repo)
    assert git(repo, 'rev-parse', 'refs/heads/' + branch) == tip
    assert result['count'] == 0
    assert any(item['branch'] == branch and 'retained' in item['reason']
               for item in result['skipped'])



@pytest.mark.parametrize('mode', ['limit', 'boot'])
def test_automatic_cleanup_keeps_a_live_worker_tree(repo, mode):
    # A worker that runs in this process registers no child pid, and its tree
    # is clean until it writes. A late boot reaper deleted such trees.
    from harness.edit_engines import managed_worktree

    with managed_worktree(repo) as path:
        result = run_cleanup(repo, mode)
        assert Path(path).is_dir()
        assert result['count'] == 0
    assert not Path(path).exists()
    assert run_cleanup(repo, mode)['count'] == 0
