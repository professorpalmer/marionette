"""Cold-process probes of actual filesystem publication boundaries."""
import json
import os
import subprocess
import sys


from harness import plugin_registry as registry
from tests.test_agent_plugins import plugins_home  # noqa: F401
from tests.test_plugin_install_transaction import prepared

CRASH = r'''
import os, sys
from pathlib import Path
from harness import plugin_registry as r
replace = os.replace
boundary = sys.argv[2]
def interrupted(src, dst):
    replace(src, dst)
    src, dst = Path(src), Path(dst)
    hit = ((boundary == 'old' and dst.name == 'old') or
           (boundary == 'new' and src.name == 'new') or
           (boundary in ('enabled.json', 'capabilities.json') and dst.name == boundary))
    if hit:
        os._exit(73)
os.replace = interrupted
r.install_from_source(sys.argv[1], force=True)
'''
COLD = r'''
import json, sys
from harness import plugin_registry as r
mode, source, ident = sys.argv[1:]
if mode == 'enable':
    r.enable_plugin(ident)
elif mode == 'install':
    try:
        r.install_from_source(source)
    except r.AgentPluginError as exc:
        assert 'already installed' in str(exc), str(exc)
records = r.discover_plugins()
print(json.dumps([r.plugin_record_to_dict(x) for x in records]))
'''


def run(code, *args):
    return subprocess.run([sys.executable, '-c', code, *map(str, args)],
                          env=os.environ.copy(), capture_output=True, text=True, timeout=20)



def test_interrupted_recovery_replays_snapshots(plugins_home, tmp_path):
    source, old = prepared(tmp_path)
    before = {n: (registry.plugins_dir() / n).read_bytes() for n in ('enabled.json', 'capabilities.json')}
    assert run(CRASH, source, 'capabilities.json').returncode == 73
    code = CRASH[:CRASH.index('r.install_from_source')] + 'r.discover_plugins()\n'
    assert run(code, source, 'enabled.json').returncode == 73
    for _ in range(2):
        cold = run(COLD, 'discover', source, old.id)
        assert cold.returncode == 0, cold.stderr
        record, = json.loads(cold.stdout)
        assert (record['version'], record['enabled'], record['consented_capabilities']) == ('1.2.3', True, ['fs'])
        assert {n: (registry.plugins_dir() / n).read_bytes() for n in before} == before



def test_foreign_transaction_content_is_not_deleted(plugins_home, tmp_path):
    source, old = prepared(tmp_path)
    assert run(CRASH, source, 'new').returncode == 73
    transaction, = registry.plugins_dir().glob('.install-*')
    foreign = transaction / 'foreign'
    foreign.mkdir()
    (foreign / 'keep').write_text('keep')
    cold = run(COLD, 'discover', source, old.id)
    assert cold.returncode != 0
    assert 'unexpected transaction contents' in cold.stderr
    assert (foreign / 'keep').read_text() == 'keep'
