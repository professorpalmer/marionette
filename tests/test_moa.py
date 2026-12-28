from pmharness.drivers.base import DriverResponse
from pmharness.drivers.moa import MoADriver


class FakeDriver:
    def __init__(self, name, preset_response=None):
        self.name = name
        self.preset_response = preset_response or DriverResponse(
            text=f"Response from {name}",
            tokens_in=10,
            tokens_out=20,
            model=name,
        )
        self.complete_calls = []
        self.chat_calls = []

    def complete(self, task_prompt, *, system=None):
        self.complete_calls.append((task_prompt, system))
        return self.preset_response

    def chat(self, messages, *, tools=None, system=None):
        self.chat_calls.append((messages, tools, system))
        return self.preset_response


def test_moa_complete_success():
    # Setup fakes
    fakes = {}

    def fake_builder(name, reach="openrouter"):
        fakes[name] = FakeDriver(name)
        return fakes[name]

    moa = MoADriver(
        name="test-moa",
        proposers=["p1", "p2", "p3"],
        aggregator="agg",
        builder=fake_builder,
    )

    # Execute
    res = moa.complete("Hello world", system="My custom system")

    # Verify each proposer was called
    for name in ["p1", "p2", "p3"]:
        assert name in fakes
        assert len(fakes[name].complete_calls) == 1
        assert fakes[name].complete_calls[0][0] == "Hello world"
        assert fakes[name].complete_calls[0][1] == "My custom system"

    # Verify aggregator received candidates in task prompt
    assert "agg" in fakes
    agg_calls = fakes["agg"].complete_calls
    assert len(agg_calls) == 1
    agg_prompt = agg_calls[0][0]
    assert "Hello world" in agg_prompt
    assert "Response from p1" in agg_prompt
    assert "Response from p2" in agg_prompt
    assert "Response from p3" in agg_prompt

    # Verify result
    assert res.text == "Response from agg"
    assert res.model == "test-moa"
    assert res.tokens_in == 40
    assert res.tokens_out == 80  # 20 * 3 + 20 = 80
    assert res.meta["moa"]["n_proposers_ok"] == 3
    assert res.meta["moa"]["proposer_tokens_in"] == 30
    assert res.meta["moa"]["proposer_tokens_out"] == 60



def test_moa_complete_all_errors():
    fakes = {}

    def fake_builder(name, reach="openrouter"):
        resp = DriverResponse(text="", error="Fatal", model=name)
        fakes[name] = FakeDriver(name, preset_response=resp)
        return fakes[name]

    moa = MoADriver(
        name="test-moa",
        proposers=["p1", "p2"],
        aggregator="agg",
        builder=fake_builder,
    )

    res = moa.complete("Hello")
    assert res.error is not None
    assert "all MoA proposers failed" in res.error
    assert res.meta["moa"]["n_proposers_ok"] == 0



def test_moa_chat_success_no_tools():
    fakes = {}

    def fake_builder(name, reach="openrouter"):
        fakes[name] = FakeDriver(name)
        return fakes[name]

    moa = MoADriver(
        name="test-moa",
        proposers=["p1", "p2"],
        aggregator="agg",
        builder=fake_builder,
    )

    messages = [{"role": "user", "content": "Design a system."}]
    res = moa.chat(messages, tools=None, system="System level instructions")

    # Verify proposers were called with chat
    for name in ["p1", "p2"]:
        assert name in fakes
        assert len(fakes[name].chat_calls) == 1
        assert fakes[name].chat_calls[0][0] == messages
        assert fakes[name].chat_calls[0][1] is None
        assert fakes[name].chat_calls[0][2] == "System level instructions"

    # Aggregator complete call should contain flat history
    assert "agg" in fakes
    assert len(fakes["agg"].complete_calls) == 1
    agg_prompt = fakes["agg"].complete_calls[0][0]
    assert "USER: Design a system." in agg_prompt
    assert "Response from p1" in agg_prompt
    assert "Response from p2" in agg_prompt

    assert res.text == "Response from agg"
    assert res.meta["tool_calls"] == []
    assert res.meta["moa"]["n_proposers_ok"] == 2
