from harness.command_store import CommandStore



def test_command_store_render(tmp_path):
    global_dir = tmp_path / "global_commands"
    global_dir.mkdir()
    
    store = CommandStore(global_dir=str(global_dir))
    
    # 1. Test $ARGUMENTS substitution
    (global_dir / "args.md").write_text(
        "description: Args cmd\n"
        "Prefix: $ARGUMENTS"
    )
    
    # 2. Test positional substitution $1 $2
    (global_dir / "pos.md").write_text(
        "description: Positional cmd\n"
        "First: $1, Second: $2, Third: $3"
    )
    
    # 3. Test fallback append
    (global_dir / "fallback.md").write_text(
        "description: Fallback cmd\n"
        "Static body text with no placeholders"
    )
    
    # Test $ARGUMENTS replacement
    res = store.render("args", "hello world")
    assert res == "Prefix: hello world"
    
    # Test positional replacement
    res = store.render("pos", "foo bar")
    assert res == "First: foo, Second: bar, Third: "
    
    # Test fallback append
    res = store.render("fallback", "extra arguments")
    assert res == "Static body text with no placeholders\n\nextra arguments"
    
    # Test fallback append when args are empty
    res = store.render("fallback", "")
    assert res == "Static body text with no placeholders"
    
    # Test unknown command
    res = store.render("unknown", "args")
    assert res is None
