"""A provider refuses the whole request when one function name or one schema
property key is outside its limits. One such MCP tool made every turn fail.
The list parse and the schema build now leave that tool out.
"""
from __future__ import annotations


from harness.mcp_client import McpTool
from harness.pilot import build_tools_schema

GOOD = {"type": "object", "properties": {"q": {"type": "string"}}}



def test_build_tools_schema_leaves_out_a_bad_schema_and_shortens_a_long_name():
    good = McpTool(server="gh", name="ok", description="", input_schema=GOOD)
    long_name = McpTool(server="gh", name="y" * 60, description="", input_schema=GOOD)
    bad_key = McpTool(server="gh", name="bad", description="",
                      input_schema={"type": "object", "properties": {"a b": {}}})
    names = {t["function"]["name"] for t in build_tools_schema([good, long_name, bad_key])}
    assert "mcp_gh__ok" in names
    assert "mcp_gh__bad" not in names
    long_wire = [n for n in names if n.startswith("mcp_gh__y")]
    assert len(long_wire) == 1 and len(long_wire[0]) <= 64
