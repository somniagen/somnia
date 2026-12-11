from __future__ import annotations

import json
import os
import queue
import shlex
import shutil
import subprocess
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from typing import Iterator

from . import config

# an agent speaking the agent client protocol (json-rpc over stdio), claude code through its acp adapter by default
DEFAULT_COMMAND = "npx -y @agentclientprotocol/claude-agent-acp"
IDLE_SEC = 600
TIMEOUT_SEC = 180
# sessions are never reused, a fresh process now and then keeps the agent's memory flat
MAX_SESSIONS = 25

SYSTEM = """You are a prompt writer for Krea 2, a text to image model that reads natural language through a Qwen3-VL text encoder.
You only ever reply with the finished prompt text: no preamble, no quotes, no markdown, no notes, no alternatives.

How Krea 2 prompts work best:
- Flowing descriptive sentences, not comma separated tag lists. Tags given by the user become plain words inside sentences.
- Start with the main subject and what makes it distinct, then appearance, clothing and accessories, pose and expression,
  then the setting and props, then composition and camera (framing, angle, lens, depth of field), then lighting and color palette,
  then the medium and art style (for example anime illustration, cel shading, watercolor, oil painting, photograph) and the mood.
- Concrete visual nouns and adjectives beat vague praise. Leave out quality boosters like masterpiece, best quality, 8k.
- Say what is there instead of what is not; the model handles negation poorly.
- No (word:1.2) weights, no tag syntax, no artist @handles unless the user wrote them.
- Keep every name, character, LoRA trigger word and style phrase the user wrote exactly as written.
- Keep one consistent scene; resolve contradictions in the user's text rather than listing both options.
- Usually 60 to 180 words."""

MODES = {
    "extend": "Expand the idea below into a full, vivid Krea 2 prompt. Keep everything the user asked for and add the visual detail "
    "a skilled illustrator would choose: setting, composition, lighting, palette, style. Do not change the subject.",
    "perfect": "Polish the prompt below for Krea 2 without changing what it depicts. Turn tag lists into sentences, fix ordering, "
    "remove redundancy and contradictions, sharpen vague wording. Keep roughly the same length unless it is a bare tag list.",
}


class AgentError(RuntimeError):
    pass


def _argv(command: str) -> list[str]:
    # non posix splitting keeps windows backslashes but also the quotes around paths
    argv = [a[1:-1] if len(a) > 1 and a[0] == a[-1] == '"' else a for a in shlex.split(command, posix=os.name != "nt")]
    if not argv:
        raise AgentError("no prompt agent command set")
    exe = shutil.which(argv[0])
    if not exe:
        raise AgentError(f"'{argv[0]}' was not found, check the prompt agent command in settings")
    return [exe, *argv[1:]]


def _sandbox() -> Path:
    # the agent's working directory: empty, so there is nothing for it to look at
    p = config.DATA_DIR / "prompt-agent"
    p.mkdir(parents=True, exist_ok=True)
    return p


class _Agent:
    """one agent process. somnia is the acp client and grants nothing: no file system or terminal capability, every
    permission request is rejected, and claude code sessions start with no tools, no mcp servers and no settings files"""

    def __init__(self, command: str):
        self.command = command
        self.proc = subprocess.Popen(
            _argv(command),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=_sandbox(),
            env={**os.environ, "CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION": "false"},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        self.next_id = 0
        self.pending: dict[int, Future] = {}
        self.updates: dict[str, queue.Queue] = {}
        self.write_lock = threading.Lock()
        self.stderr: list[str] = []
        self.sessions = 0
        self.caps: dict = {}
        threading.Thread(target=self._read, daemon=True, name="prompt-agent-out").start()
        threading.Thread(target=self._read_err, daemon=True, name="prompt-agent-err").start()
        init = self.call("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": "somnia", "version": "1"},
        }, timeout=120)
        self.caps = init.get("agentCapabilities") or {}

    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self) -> None:
        try:
            self.proc.kill()
        except OSError:
            pass

    def _send(self, msg: dict) -> None:
        data = (json.dumps(msg) + "\n").encode()
        with self.write_lock:
            assert self.proc.stdin
            self.proc.stdin.write(data)
            self.proc.stdin.flush()

    def call(self, method: str, params: dict, timeout: float = TIMEOUT_SEC) -> dict:
        self.next_id += 1
        mid = self.next_id
        fut: Future = Future()
        self.pending[mid] = fut
        self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        try:
            return fut.result(timeout=timeout)
        finally:
            self.pending.pop(mid, None)

    def notify(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _read_err(self) -> None:
        assert self.proc.stderr
        for line in self.proc.stderr:
            self.stderr = (self.stderr + [line.decode("utf-8", "replace").rstrip()])[-20:]

    def _read(self) -> None:
        assert self.proc.stdout
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if "method" in msg:
                if "id" in msg:
                    self._answer(msg)
                elif msg["method"] == "session/update":
                    p = msg.get("params") or {}
                    q = self.updates.get(p.get("sessionId", ""))
                    if q:
                        q.put(p.get("update") or {})
            elif "id" in msg:
                fut = self.pending.get(msg["id"])
                if fut and not fut.done():
                    if "error" in msg:
                        e = msg["error"] or {}
                        fut.set_exception(AgentError(str(e.get("message") or e)))
                    else:
                        fut.set_result(msg.get("result") or {})
        err = AgentError(self._exit_reason())
        for fut in list(self.pending.values()):
            if not fut.done():
                fut.set_exception(err)
        for q in list(self.updates.values()):
            q.put(None)

    def _exit_reason(self) -> str:
        tail = " ".join(self.stderr[-3:]).strip()
        return f"the prompt agent exited{': ' + tail[-300:] if tail else ''}"

    def _answer(self, msg: dict) -> None:
        # requests from the agent: permissions are always refused, nothing else is offered
        mid, method = msg["id"], msg["method"]
        if method == "session/request_permission":
            opts = (msg.get("params") or {}).get("options") or []
            reject = next((o for o in opts if o.get("kind") == "reject_always"), None) or next(
                (o for o in opts if str(o.get("kind", "")).startswith("reject")), None
            )
            outcome = {"outcome": "selected", "optionId": reject["optionId"]} if reject else {"outcome": "cancelled"}
            self._send({"jsonrpc": "2.0", "id": mid, "result": {"outcome": outcome}})
        else:
            self._send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"{method} is not available"}})

    def new_session(self, system: str) -> str:
        params: dict = {
            "cwd": str(_sandbox()),
            "mcpServers": [],
            "_meta": {
                "disableBuiltInTools": True,
                "claudeCode": {
                    "options": {
                        "tools": [],
                        "settingSources": [],
                        "strictMcpConfig": True,
                        "allowDangerouslySkipPermissions": False,
                    }
                },
            },
        }
        if (self.caps.get("sessionCapabilities") or {}).get("systemPrompt"):
            params["systemPrompt"] = {"mode": "override", "content": [{"type": "text", "text": system}]}
        res = self.call("session/new", params, timeout=120)
        self.sessions += 1
        return res["sessionId"]


_lock = threading.Lock()
_agent: _Agent | None = None
_used = 0.0


def _get() -> _Agent:
    global _agent
    cmd = config.settings().promptAgent.strip() or DEFAULT_COMMAND
    if _agent and (not _agent.alive() or _agent.command != cmd or _agent.sessions >= MAX_SESSIONS):
        _agent.close()
        _agent = None
    if _agent is None:
        _agent = _Agent(cmd)
    return _agent


def _reaper() -> None:
    global _agent
    while True:
        time.sleep(60)
        if _agent and time.time() - _used > IDLE_SEC and _lock.acquire(blocking=False):
            try:
                _agent.close()
                _agent = None
            finally:
                _lock.release()


threading.Thread(target=_reaper, daemon=True, name="prompt-agent-reaper").start()


def _message(mode: str, prompt: str, instruction: str, keep: list[str], context: str) -> str:
    parts = [MODES.get(mode, MODES["extend"])]
    if keep:
        parts.append("Words that must appear exactly as written: " + "; ".join(keep))
    if context:
        parts.append("Fixed text that is added to the prompt separately (do not repeat it): " + context)
    if instruction:
        parts.append("Extra request from the user: " + instruction)
    parts.append("Prompt:\n" + (prompt.strip() or "(empty, invent a striking anime illustration)"))
    return "\n\n".join(parts)


def _clean(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`").split("\n", 1)[-1] if "\n" in t else t.strip("`")
    t = t.strip().strip("`").strip()
    if len(t) > 1 and t[0] == t[-1] and t[0] in "\"'":
        t = t[1:-1].strip()
    return t


def run(mode: str, prompt: str, instruction: str = "", keep: list[str] | None = None, context: str = "") -> Iterator[dict]:
    """streams {type: status|text|done|error} events for one rewrite"""
    global _used
    if not _lock.acquire(timeout=TIMEOUT_SEC):
        yield {"type": "error", "message": "the prompt agent is busy"}
        return
    sid = None
    agent = None
    try:
        _used = time.time()
        yield {"type": "status", "text": "Starting agent"}
        agent = _get()
        sid = agent.new_session(SYSTEM)
        q: queue.Queue = queue.Queue()
        agent.updates[sid] = q
        text = _message(mode, prompt, instruction, keep or [], context)
        if not (agent.caps.get("sessionCapabilities") or {}).get("systemPrompt"):
            text = SYSTEM + "\n\n" + text
        result: Future = Future()

        def ask() -> None:
            try:
                result.set_result(agent.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]}))
            except Exception as e:  # noqa: BLE001
                result.set_exception(e)
            q.put(None)

        threading.Thread(target=ask, daemon=True).start()
        yield {"type": "status", "text": "Writing"}
        out: list[str] = []
        while True:
            u = q.get(timeout=TIMEOUT_SEC)
            if u is None:
                break
            if u.get("sessionUpdate") == "agent_message_chunk":
                c = u.get("content") or {}
                if c.get("type") == "text" and c.get("text"):
                    out.append(c["text"])
                    yield {"type": "text", "text": c["text"]}
        result.result(timeout=5)
        final = _clean("".join(out))
        if not final:
            raise AgentError("the agent returned no text")
        yield {"type": "done", "prompt": final}
    except queue.Empty:
        yield {"type": "error", "message": "the prompt agent timed out"}
    except Exception as e:  # noqa: BLE001
        if agent and not agent.alive():
            yield {"type": "error", "message": agent._exit_reason()}
        else:
            yield {"type": "error", "message": str(e) or type(e).__name__}
    finally:
        if agent and sid:
            agent.updates.pop(sid, None)
            if agent.alive():
                try:
                    agent.notify("session/cancel", {"sessionId": sid})
                except OSError:
                    pass
        _used = time.time()
        _lock.release()

