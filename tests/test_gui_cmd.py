"""CLI `gui` subcommand dispatch + default-task path coexistence."""

from harness import cli


def test_default_path_still_runs_task(capsys, tmp_path):
    code = cli.main(["--driver", "stub-oracle-v2", "--state-dir", str(tmp_path),
                     "What does JSON stand for?"])
    assert "FINAL [answer]" in capsys.readouterr().out
    assert code == 0
