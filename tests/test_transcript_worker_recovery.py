from harness.todo import apply_todo_op



def test_todo_accepts_unambiguous_init_shorthand_from_transcript():
    phases, errors, op = apply_todo_op([], {
        "init": [{"phase": "Verify", "items": ["Run tests"]}],
    })
    assert not errors
    assert op == "init"
    assert phases[0].tasks[0].content == "Run tests"
