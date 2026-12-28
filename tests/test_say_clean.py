import pytest

from harness.text_clean import clean_say

_COLORS = ("red", "green", "blue", "white", "black", "brown", "pink")
_NORMAL = "I have checked the rule store and it looks correct. Let me run the tests now."
_SHORT_LS = (
    "A few files:\n"
    "AGENTS.md\n"
    "pyproject.toml\n"
    "And we are done."
)
# The lines are <= 80 chars with no common words, but they are inside backticks, so they stay.
_BACKTICKS = (
    "Look at this code:\n"
    "```python\n"
    "import os\n"
    "import sys\n"
    "import time\n"
    "import json\n"
    "import re\n"
    "import math\n"
    "```\n"
    "It is neat."
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(_NORMAL, _NORMAL, id="normal"),
        pytest.param(
            "I will execute python to check the database.\n"
            "USER: (run_command 'python -c ...' completed with exit code 1)\n"
            "Let me try another approach.",
            "I will execute python to check the database.\n"
            "Let me try another approach.",
            id="tool_echo",
        ),
        pytest.param(
            "I encountered an error during import:\n"
            "Traceback (most recent call last):\n"
            "  File \"harness/server.py\", line 12, in <module>\n"
            "    import missing_module\n"
            "ModuleNotFoundError: No module named 'missing_module'\n"
            "I will install the package now.",
            "I encountered an error during import:\n"
            "I will install the package now.",
            id="traceback",
        ),
        pytest.param(
            "I encountered a chained error:\n"
            "Traceback (most recent call last):\n"
            "  File \"x.py\", line 1, in <module>\n"
            "    raise ValueError\n"
            "ValueError\n"
            "\n"
            "During handling of the above exception, another exception occurred:\n"
            "\n"
            "Traceback (most recent call last):\n"
            "  File \"x.py\", line 3, in <module>\n"
            "    raise TypeError\n"
            "TypeError\n"
            "I will resolve this.",
            "I encountered a chained error:\n"
            "I will resolve this.",
            id="chained_traceback",
        ),
        pytest.param(
            "Here are the files in the folder:\n"
            "AGENTS.md\n"
            "harness/conversation.py\n"
            "harness/pilot.py\n"
            "pyproject.toml\n"
            "requirements.txt\n"
            "tests/test_rules.py\n"
            "That's all of them.",
            "Here are the files in the folder:\n"
            "(output collapsed)\n"
            "That's all of them.",
            id="long_ls",
        ),
        # Only 2 files, so no collapse.
        pytest.param(_SHORT_LS, _SHORT_LS, id="short_ls"),
        pytest.param(_BACKTICKS, _BACKTICKS, id="backticks"),
        # Text that is only pollution is empty after strip (never "Working...").
        pytest.param(
            "USER: (run_command 'x' completed with exit code 1)", "", id="only_tool_echo",
        ),
        pytest.param(
            "Traceback (most recent call last):\n"
            "  File \"harness/server.py\", line 12\n"
            "IndexError: list index out of range",
            "",
            id="only_traceback",
        ),
        pytest.param(
            "Line 1\n\n\n\nLine 2\n\n\nLine 3", "Line 1\n\nLine 2\n\nLine 3", id="newlines",
        ),
        # The old empty fallback was stored as transcript text. It is not spoken prose.
        pytest.param("Working...", "", id="working3"),
        pytest.param("Working..", "", id="working2"),
        pytest.param("working...", "", id="working_lower"),
        # A short real reply is not pollution: nothing was removed, so it stays.
        # Path parts such as "go", "in" or "out" are not prose words.
        pytest.param(
            "Here are the files in the folder:\n" + "\n".join("src/go/f%d.py" % i for i in range(6)) + "\nThat is all of them.",
            "Here are the files in the folder:\n(output collapsed)\nThat is all of them.",
            id="listing_under_go",
        ),
        pytest.param(
            "Here are the files in the folder:\n" + "\n".join("out/in/a%d.txt" % i for i in range(6)) + "\nThat is all of them.",
            "Here are the files in the folder:\n(output collapsed)\nThat is all of them.",
            id="listing_under_out_in",
        ),
        # A whole prose word with sentence marks still makes a line prose.
        pytest.param(
            "Here are the notes:\n" + "\n".join("look in." for _ in range(6)) + "\nThat is all.",
            "Here are the notes:\n" + "\n".join("look in." for _ in range(6)) + "\nThat is all.",
            id="prose_word_with_period",
        ),
        # Markdown emphasis around a prose word keeps the line prose.
        pytest.param(
            "Notes:\n" + "\n".join("**this** file%d" % i for i in range(6)) + "\nThat is all.",
            "Notes:\n" + "\n".join("**this** file%d" % i for i in range(6)) + "\nThat is all.",
            id="emphasis_prose_word",
        ),
        pytest.param(
            "Listing:\n" + "\n".join("%s 1 me staff 9 Dec 1 10:00 %s" % (m, n) for m, n in (
                ("lrwxr-xr-x", "go"), ("-rw-r--r--@", "it"), ("drwxrwxrwt", "a"), ("-rwsr-xr-x", "su"),
                ("-rw-r--r--", "all"), ("srw-rw-rw-", "who"))) + "\nThat is all.",
            "(output collapsed)\nThat is all.", id="ls_l",
        ),
        # A list of short items is an answer, not a listing of files.
        *(pytest.param(_list, _list, id=_id) for _id, _list in (
            ("bullets", "Colors:\n" + "\n".join("- %s" % c for c in _COLORS) + "\nDone."),
            ("stars", "\n".join("* %s" % c for c in _COLORS)),
            ("numbers", "\n".join("%d. %s" % (i, c) for i, c in enumerate(_COLORS, 1))),
            ("files", "Changed:\n" + "\n".join("  - src/%s.py" % c for c in _COLORS)),
        )),
        pytest.param("Yes.", "Yes.", id="short_yes"),
        pytest.param("42", "42", id="short_number"),
        pytest.param("  Done\n", "Done", id="short_padded"),
        pytest.param("Ok\nUSER: (run_command 'x' completed with exit code 1)", "", id="short_after_strip"),
    ],
)
def test_clean_say(text, expected):
    assert clean_say(text) == expected


def test_a_short_reply_in_parts_stays():
    assert clean_say("1\n\n\n\n2") == "1\n\n2"
    assert clean_say("ok\n\nok") == "ok"
