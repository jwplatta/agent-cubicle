"""Redacted native CLI subprocess execution and process identity checks."""

import json
import os
import selectors
import subprocess
import time

from cubicle import redaction


def run_redacted(args, cwd, run_dir, env, max_seconds=None, record_observer=None):
    """Stream child output into private files, redacting before writing to disk."""
    proc = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    selector = selectors.DefaultSelector()
    streams = {}
    started = time.monotonic()
    try:
        for pipe, name in ((proc.stdout, "stdout.jsonl"), (proc.stderr, "stderr.log")):
            fd = os.open(run_dir / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            output = os.fdopen(fd, "w", encoding="utf-8")
            streams[pipe] = (output, bytearray(), {"private_key": False})
            selector.register(pipe, selectors.EVENT_READ)
        while selector.get_map():
            if max_seconds is not None and time.monotonic() - started >= max_seconds:
                raise subprocess.TimeoutExpired(args[0], max_seconds)
            ready = selector.select(timeout=1)
            if not ready and proc.poll() is not None:
                # A detached child may keep a pipe open after the CLI has exited.
                for output, buffer, state in streams.values():
                    if buffer and not state["private_key"]:
                        output.write(
                            redaction.redact_text(buffer.decode("utf-8", errors="replace"))
                        )
                        output.flush()
                break
            for key, _ in ready:
                pipe = key.fileobj
                output, buffer, state = streams[pipe]
                chunk = os.read(pipe.fileno(), 65536)
                if not chunk:
                    selector.unregister(pipe)
                buffer.extend(chunk)
                while b"\n" in buffer:
                    line, _, tail = buffer.partition(b"\n")
                    buffer[:] = tail
                    text = line.decode("utf-8", errors="replace")
                    if text.lstrip().startswith("-----BEGIN ") and "PRIVATE KEY-----" in text:
                        state["private_key"] = "-----END " not in text
                        output.write("[REDACTED PRIVATE KEY]\n")
                        output.flush()
                        continue
                    if state["private_key"]:
                        if "-----END " in text and "PRIVATE KEY-----" in text:
                            state["private_key"] = False
                        continue
                    try:
                        text = json.dumps(redaction.redact(json.loads(text)), ensure_ascii=False)
                    except (ValueError, TypeError):
                        text = redaction.redact_text(text)
                    output.write(text + "\n")
                    output.flush()
                    if record_observer is not None and pipe is proc.stdout:
                        record_observer(text)
                if not chunk and buffer and not state["private_key"]:
                    output.write(redaction.redact_text(buffer.decode("utf-8", errors="replace")))
                    output.flush()
                    buffer.clear()
                if len(buffer) > 8 * 1024 * 1024:
                    raise ValueError("Worker output line exceeded redaction limit")
        remaining = max(0, max_seconds - (time.monotonic() - started)) if max_seconds else None
        return proc.wait(timeout=remaining)
    finally:
        selector.close()
        for pipe, (output, _, _) in streams.items():
            pipe.close()
            output.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def process_start(pid):
    """Return the process start identity without exposing its environment."""
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "lstart="], capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None
