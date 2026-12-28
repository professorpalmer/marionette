"""Tests for adaptive step limit in ConversationalSession (no network)."""



class FakePilot:
    name = "fake"
    def __init__(self, turns_json_list):
        self.turns = turns_json_list
        self.current_turn = 0

    def complete(self, prompt, *, system=None):
        from pmharness.drivers.openai_compat import DriverResponse
        if self.current_turn < len(self.turns):
            txt = self.turns[self.current_turn]
            self.current_turn += 1
        else:
            txt = '{"say": "Done.", "actions": []}'
        return DriverResponse(
            text=txt,
            tokens_out=10,
            latency_ms=1.0,
            meta={"finish_reason": "stop"},
        )
