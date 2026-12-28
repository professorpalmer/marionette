"""Tests for the AST structural preview (harness/ast_preview.py)."""
from harness.ast_preview import structural_diff


BASE = """
def alpha(x):
    return x


class Widget:
    def render(self, size):
        return size
"""



def test_added_function_detected():
    after = BASE + "\n\ndef beta(y):\n    return y\n"
    diff = structural_diff(BASE, after)
    assert diff["available"] is True
    assert diff["added"] == ["beta"]
    assert diff["removed"] == []
    assert diff["changed"] == []
