"""Analysis workers must obey the swarm submit contract.

A run_parallel / run_implement analysis worker that only streams reasoning
must never report clean 'completed' with a truncated thought as the finding
headline. Structured findings still pass. Hermetic -- no network.
"""
from __future__ import annotations


from harness.conversation import ConversationalSession, ConvEvent
from harness.worker import (
    coerce_unlabeled_analysis_prose,
    parse_analysis_signal_rows,
)
from pmharness.bridge import (
    _analysis_bridge_status,
    _worker_submitted_structure,
)



def test_parse_analysis_signal_rows_extracts_typed_labels():
    rows = parse_analysis_signal_rows(
        "Preface.\n"
        "FINDING: token refresh skips expiry checks in harness/auth.py:42\n"
        "risk: cookie jar is shared across workers\n"
        "DECISION: prefer typed labels over prose\n"
        "Still unlabeled trailing prose."
    )
    assert [r["type"] for r in rows] == ["finding", "risk", "decision"]
    assert "token refresh" in rows[0]["headline"]
    assert "cookie jar" in rows[1]["headline"]
    assert "typed labels" in rows[2]["headline"]
    # Single-line signals: body matches the uncapped first-line content.
    assert rows[0]["body"] == rows[0]["headline"]
    assert rows[1]["body"] == rows[1]["headline"]
    assert "typed labels" in rows[2]["body"]
    assert parse_analysis_signal_rows("The auth module looks fine overall.") == []


def test_parse_analysis_signal_rows_keeps_multiline_coerced_finding_body():
    """coerce→parse must not drop paragraphs after the FINDING first line."""
    paragraph_1 = (
        "harness/worker.py:483 coerce_unlabeled_analysis_prose prefixes "
        "FINDING onto multi-line prose."
    )
    paragraph_2 = (
        "parse_analysis_signal_rows was line-anchored and kept only the "
        "first line as the finding headline."
    )
    paragraph_3 = (
        "Job artifacts must retain paragraphs 2 and 3 in the signal body "
        "and payload.report so the full audit text is not truncated."
    )
    prose = f"{paragraph_1}\n\n{paragraph_2}\n\n{paragraph_3}"
    coerced = coerce_unlabeled_analysis_prose(prose)
    assert coerced.startswith("FINDING: ")
    assert paragraph_2 in coerced and paragraph_3 in coerced

    rows = parse_analysis_signal_rows(coerced)
    assert len(rows) == 1
    assert rows[0]["type"] == "finding"
    assert paragraph_1 in rows[0]["headline"]
    assert "\n" not in rows[0]["headline"]
    assert paragraph_2 in rows[0]["body"]
    assert paragraph_3 in rows[0]["body"]
    assert rows[0]["body"].startswith(paragraph_1)



def test_analysis_signal_rows_for_job_puts_body_in_report():
    """WorkerResult.findings body must land in job artifact payload.report."""
    from harness.conversation_jobs import _analysis_signal_rows_for_job

    class _Res:
        findings = [
            {
                "type": "finding",
                "headline": "paragraph one cites harness/worker.py:483",
                "body": (
                    "paragraph one cites harness/worker.py:483\n\n"
                    "paragraph two explains the truncate bug.\n\n"
                    "paragraph three is the remediation note."
                ),
            }
        ]

    rows = _analysis_signal_rows_for_job(_Res(), summary_text="")
    assert len(rows) == 1
    assert rows[0]["headline"] == "paragraph one cites harness/worker.py:483"
    assert "paragraph two" in rows[0]["body"]
    assert "paragraph three" in rows[0]["body"]

    # Mirror the job-artifact mapping used when expects_diff=False succeeds.
    artifacts = [
        {
            "type": row["type"],
            "payload": {
                "claim": row.get("headline") or "",
                "report": row.get("body") or row.get("headline") or "",
            },
        }
        for row in rows
    ]
    report = artifacts[0]["payload"]["report"]
    assert artifacts[0]["payload"]["claim"] == rows[0]["headline"]
    assert "paragraph two" in report
    assert "paragraph three" in report



def test_bridge_status_fails_reasoning_only():
    compact = [
        {
            "type": "verification",
            "headline": "Now let me look at...",
            "body": "Now let me look at the auth code...",
            "empty_headline": False,
            "failure": "empty_or_unstructured_agentic_result",
        }
    ]
    status, summary = _analysis_bridge_status(
        compact, job_status="completed", summary="Now let me look at..."
    )
    assert status in ("failed", "degraded")
    assert "no structured findings" in summary.lower()
    assert "Now let me look" not in summary



def test_honest_empty_submit_stays_clean():
    """submit_findings([]) with a clean verification must not be rewritten."""
    compact = [
        {
            "type": "verification",
            "headline": "audit auth",
            "body": "",
            "empty_headline": False,
            "failure": None,
        }
    ]
    assert _worker_submitted_structure(compact) is True
    status, summary = _analysis_bridge_status(
        compact, job_status="completed", summary="nothing to report"
    )
    assert status == "completed"
    assert summary == "nothing to report"



def test_analysis_degrade_label_prefers_token_ceiling():
    from harness.worker import _analysis_degrade_label

    label = _analysis_degrade_label(
        "no structured findings",
        "token ceiling reached (257173/250000)",
    )
    assert "token ceiling reached" in label
    assert "no structured findings" in label



def test_pick_analysis_message_prefers_structured_over_later_reasoning():
    from harness.worker import _pick_analysis_message

    events = [
        ConvEvent(
            "message",
            {
                "text": (
                    "FINDING: harness/worker.py:700 analysis empty-diff path "
                    "must reject reasoning-only output."
                )
            },
        ),
        ConvEvent(
            "message",
            {"text": "Now let me look at one more module..."},
        ),
        ConvEvent("auto_halt", {"reason": "stall: 5 steps with no new findings"}),
    ]
    text, halt = _pick_analysis_message(events)
    assert "FINDING:" in text
    assert "Now let me look" not in text
    assert "stall" in halt



def test_analysis_mode_leaf_tools_do_not_burn_swarm_ceiling(monkeypatch):
    """read_file x3 must not trip max_swarms=2; FINDING summary can still land."""
    from harness.autobudget import AutoBudget
    from harness.config import HarnessConfig

    cfg = HarnessConfig()
    cfg.swarm_adapter = "demo"
    cfg.repo = ""
    session = ConversationalSession(cfg)
    cycles: list[str] = []

    def fake_send(self, msg, images=None, **kwargs):
        cycles.append(msg)
        if len(cycles) == 1:
            for i in range(3):
                yield ConvEvent("action_start", {
                    "id": f"r{i}", "kind": "read_file", "goal": f"f{i}.py",
                })
                yield ConvEvent("action_result", {
                    "id": f"r{i}", "kind": "read_file", "goal": f"f{i}.py",
                    "status": "complete",
                })
            yield ConvEvent(
                "message",
                {"text": "Now let me synthesize the three files..."},
            )
            yield ConvEvent("assistant_done", {"turns": 1})
        else:
            yield ConvEvent(
                "message",
                {
                    "text": (
                        "FINDING: harness/worker.py:700 empty-diff analysis "
                        "must reject reasoning-only output."
                    )
                },
            )
            yield ConvEvent("assistant_done", {"turns": 2})

    monkeypatch.setattr(ConversationalSession, "send", fake_send)
    budget = AutoBudget(
        max_tokens=100000, max_seconds=60, max_swarms=2, max_idle_steps=5,
    )
    events = list(
        session.run_auto(
            "audit three files",
            budget=budget,
            require_codegraph=False,
            analysis_mode=True,
        )
    )
    halt = [e for e in events if e.kind == "auto_halt"][-1]
    reason = halt.data.get("reason") or ""
    assert "swarm ceiling" not in reason
    assert "findings submitted" in reason
    assert budget.swarms_used == 0
    assert len(cycles) >= 2
