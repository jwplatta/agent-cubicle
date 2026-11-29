"""Capture native hooks identically for direct and managed CLI sessions."""

import json
import importlib
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    from cubicle.redaction import redact
    from cubicle.session_context import hook_owner
except ImportError:
    redact = importlib.import_module("redaction").redact
    hook_owner = importlib.import_module("session_context").hook_owner


def capture(event_type, payload, backend="unknown"):
    native = native_session_id(payload)
    owner = hook_owner(os.environ)
    if owner is None:
        # Native session IDs are namespaced by backend, never interpolated into paths.
        identity = (
            str(uuid.uuid5(uuid.NAMESPACE_URL, f"cubicle/cli/{backend}/{native}"))
            if native
            else str(uuid.uuid4())
        )
        owner = ("sessions", identity, "cli")
    folder, identity, role = owner
    if str(uuid.UUID(identity)) != identity:
        raise ValueError("Invalid Cubicle event identity")
    home = Path(os.environ.get("CUBICLE_HOME", Path.home() / ".cubicle"))
    parent = home / folder / identity
    if role == "worker" and not parent.is_dir():
        raise ValueError("Cubicle run directory does not exist")
    directory = parent / "hooks"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    event_id = str(uuid.uuid4())
    tmp = directory / (event_id + ".tmp")
    final = directory / (event_id + ".json")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(
                {
                    "event_id": event_id,
                    "event_type": event_type,
                    "payload": redact(payload),
                    "owner_role": role,
                    "owner_id": identity,
                    "backend": backend,
                    "native_session_id": native,
                    "observed_at": datetime.now(timezone.utc).isoformat(),
                },
                stream,
            )
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, final)
        if os.environ.get("CUBICLE_DATABASE_URL") or (home / ".env").exists():
            subprocess.Popen(
                [
                    os.environ.get("CUBICLE_PYTHON", sys.executable),
                    "-m",
                    "cubicle.collector",
                    str(final),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    finally:
        if tmp.exists():
            tmp.unlink()
    return True


def native_session_id(payload):
    for field in ("session_id", "sessionId", "conversationId", "conversation_id"):
        value = payload.get(field)
        if isinstance(value, str) and value:
            return value
    return None
