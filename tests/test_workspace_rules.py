from harness.config import HarnessConfig
from harness.conversation import ConversationalSession, load_workspace_rules

def test_workspace_rules_loads_correctly(tmp_path):
    # Setup a temp repo with AGENTS.md containing "no emojis"
    repo_dir = tmp_path / "my_repo"
    repo_dir.mkdir()
    
    agents_file = repo_dir / "AGENTS.md"
    agents_file.write_text("no emojis please")
    
    claude_file = repo_dir / "CLAUDE.md"
    claude_file.write_text("claude rules")
    
    # Let's test the load_workspace_rules function directly first
    rules = load_workspace_rules(str(repo_dir))
    assert "# Workspace rules (from AGENTS.md)" in rules
    assert "no emojis please" in rules
    assert "# Workspace rules (from CLAUDE.md)" in rules
    assert "claude rules" in rules

    # Test missing files are skipped, e.g. .cursorrules or .github/copilot-instructions.md are not in block
    assert ".cursorrules" not in rules

    # Build a config and session
    config = HarnessConfig()
    config.repo = str(repo_dir)
    session = ConversationalSession(config)
    
    system_prompt = session._history[0]["content"]
    assert "# Workspace rules (from AGENTS.md)" in system_prompt
    assert "no emojis please" in system_prompt



def test_files_past_the_total_budget_are_listed(tmp_path):
    (tmp_path / "AGENTS.md").write_text("a" * 8192, encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("b" * 8192, encoding="utf-8")
    rules = tmp_path / ".cursor" / "rules"
    rules.mkdir(parents=True)
    (rules / "style.md").write_text("never use semicolons", encoding="utf-8")
    text = load_workspace_rules(str(tmp_path))
    assert "never use semicolons" not in text
    assert "# Workspace rules not loaded (16 KB budget used)\n- .cursor/rules/style.md" in text
