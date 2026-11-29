"""Process-local ownership, distinct from parent/child linkage and provider sessions."""

IDENTITY_KEYS = (
    "CUBICLE_AGENT_ROLE",
    "CUBICLE_ATTEMPT_ID",
    "CUBICLE_RUN_ID",
    "CUBICLE_ORCHESTRATOR_ID",
    "CUBICLE_SUPERVISOR_ID",
    "CUBICLE_PARENT_ORCHESTRATOR_ID",
)
PROVIDER_SESSION_KEYS = (
    "CLAUDECODE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_ENTRYPOINT",
    "CODEX_THREAD_ID",
)


def worker_environment(environment, attempt_id, parent_id=None, legacy=False):
    result = {
        key: value
        for key, value in environment.items()
        if key not in {*IDENTITY_KEYS, *PROVIDER_SESSION_KEYS}
    }
    result["CUBICLE_AGENT_ROLE"] = "worker"
    result["CUBICLE_RUN_ID" if legacy else "CUBICLE_ATTEMPT_ID"] = attempt_id
    if parent_id:
        result["CUBICLE_PARENT_ORCHESTRATOR_ID"] = parent_id
    return result


def orchestrator_environment(environment, session_id):
    result = {key: value for key, value in environment.items() if key not in IDENTITY_KEYS}
    result.update(
        CUBICLE_AGENT_ROLE="orchestrator",
        CUBICLE_ORCHESTRATOR_ID=session_id,
        CUBICLE_SUPERVISOR_ID=session_id,
    )
    return result


def hook_owner(environment):
    attempt, run = environment.get("CUBICLE_ATTEMPT_ID"), environment.get("CUBICLE_RUN_ID")
    orchestrator = environment.get("CUBICLE_ORCHESTRATOR_ID")
    legacy = environment.get("CUBICLE_SUPERVISOR_ID")
    role = environment.get("CUBICLE_AGENT_ROLE")
    if role not in {None, "worker", "orchestrator"}:
        raise ValueError("Unknown Cubicle agent role")
    if attempt and run or role == "orchestrator" and (attempt or run):
        raise ValueError("Conflicting Cubicle worker/orchestrator identities")
    if attempt or run:
        return ("attempts" if attempt else "runs", attempt or run, "worker")
    if role == "worker":
        raise ValueError("Worker identity is missing; refusing orchestrator attribution")
    if orchestrator and legacy and orchestrator != legacy:
        raise ValueError("Conflicting Cubicle orchestrator identities")
    if orchestrator or legacy:
        return (
            "orchestrators" if orchestrator else "supervisors",
            orchestrator or legacy,
            "orchestrator",
        )
    if role == "orchestrator":
        raise ValueError("Orchestrator identity is missing")
    return None
