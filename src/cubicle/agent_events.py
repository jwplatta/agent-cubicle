"""Normalize CLI evidence without fabricating requests or tool durations."""

from dataclasses import asdict

from cubicle.agents import AgentEvent


def normalize(backend, record, observed_at=None):
    event_type = record.get("type") or record.get("event") or "unknown"
    payload = record
    kind = "native"
    if backend == "codex":
        item = record.get("item", {})
        if event_type.startswith("item."):
            kind = {
                "agent_message": "message",
                "command_execution": "tool",
                "mcp_tool_call": "tool",
                "file_change": "tool",
            }.get(item.get("type"), "native")
            payload = {"phase": event_type, **item}
        elif event_type in {"turn.completed", "turn.failed", "thread.started"}:
            kind = "lifecycle"
    elif backend == "claude":
        if event_type in {"assistant", "user"}:
            kind = "message"
        elif event_type in {"result", "system"}:
            kind = "lifecycle"
        elif "hook" in event_type:
            kind = "hook"
    elif backend == "agy":
        kind = {
            "message": "message",
            "tool_call": "tool",
            "tool_result": "tool",
            "result": "lifecycle",
            "error": "error",
        }.get(event_type, "native")
    return asdict(
        AgentEvent(
            kind, payload, backend, observed_at, "observed" if observed_at else "unavailable"
        )
    )


def normalize_many(backend, record, observed_at=None):
    """Expose Claude tool content blocks individually while retaining the native stream."""
    if backend == "claude" and record.get("type") in {"assistant", "user"}:
        message = record.get("message", {})
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):
            events = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                kind = {
                    "tool_use": "tool_call",
                    "tool_result": "tool_result",
                    "text": "message",
                }.get(block.get("type"), "native")
                events.append(
                    asdict(
                        AgentEvent(
                            kind,
                            block,
                            backend,
                            observed_at,
                            "observed" if observed_at else "unavailable",
                        )
                    )
                )
            if events:
                return events
    return [normalize(backend, record, observed_at)]
