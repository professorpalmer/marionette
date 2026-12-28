from __future__ import annotations

from types import SimpleNamespace

from harness.system_reminder import (
    SystemReminder,
    SystemReminderRegistry,
    build_system_reminders,
    model_disabled,
)


def _seed_critical(session, text):
    session._sr_critical = [SystemReminder("host", text, True)]


def test_critical_then_full_order():
    session = SimpleNamespace()
    _seed_critical(session, "stop now")
    registry = SystemReminderRegistry()
    registry.register(lambda _s: SystemReminder("full", "later note", critical=False))
    text, diag = build_system_reminders(session, model="x", registry=registry)
    assert text.index("stop now") < text.index("later note")
    assert "[system-reminder]" in text
    assert diag.reminder_count == 2
    assert diag.approx_tokens > 0



def test_per_model_disable(monkeypatch):
    monkeypatch.setenv("HARNESS_DISABLE_SR_MODELS", "openai/,local")
    assert model_disabled("openai/gpt-4")
    assert model_disabled("local-qwen")
    assert not model_disabled("anthropic/claude")
    session = SimpleNamespace()
    _seed_critical(session, "hidden")
    text, diag = build_system_reminders(session, model="openai/gpt-4")
    assert text == ""
    assert diag.disabled is True
