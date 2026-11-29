from cubicle.agent_events import normalize, normalize_many
from cubicle.delegation import summarize


def test_codex_tool_evidence_has_no_invented_duration():
    record = {
        "type": "item.completed",
        "item": {
            "type": "command_execution",
            "command": "python check.py",
            "aggregated_output": "passed",
            "exit_code": 0,
        },
    }
    event = normalize("codex", record, "2026-11-28T20:00:00+00:00")
    assert event["kind"] == "tool"
    assert event["payload"]["aggregated_output"] == "passed"
    assert event["timestamp_provenance"] == "observed"
    assert "duration" not in event


def test_unrecognized_events_keep_native_payload_without_invented_time():
    record = {"event": "unfamiliar", "details": {"anything": 3}}
    event = normalize("agy", record)
    assert event["payload"] == record
    assert event["timestamp"] is None
    assert event["timestamp_provenance"] == "unavailable"


def test_agy_result_uses_reported_status_and_usage():
    result = summarize(
        "agy",
        [
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "conversation_id": "conversation",
                    "response": "report",
                },
            }
        ],
        0,
    )
    assert result["status"] == "succeeded"
    assert result["final_response"] == "report"
    assert result["session_id"] == "conversation"
    assert result["usage"] is None


def test_claude_tool_arguments_and_results_are_observable_without_durations():
    call = normalize_many(
        "claude",
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tool-1",
                        "name": "Read",
                        "input": {"file_path": "a.py"},
                    }
                ]
            },
        },
    )
    result = normalize_many(
        "claude",
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "tool-1", "content": "source code"}
                ]
            },
        },
    )
    assert call[0]["kind"] == "tool_call"
    assert call[0]["payload"]["input"] == {"file_path": "a.py"}
    assert result[0]["kind"] == "tool_result"
    assert result[0]["payload"]["content"] == "source code"
