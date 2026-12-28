"""No-key preflight, eval subcommand, version, config layering."""
import tempfile

from harness import cli



def test_cli_missing_key_clean_exit(monkeypatch, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    code = cli.main(["--driver", "glm-5.2", "--reach", "openrouter",
                     "--state-dir", tempfile.mkdtemp(), "do something"])
    assert code == 1
    assert "not set" in capsys.readouterr().err
