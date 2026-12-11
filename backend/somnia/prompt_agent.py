from __future__ import annotations

import json
import os
import queue
import random
import re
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

SYSTEM = """You write prompts for Krea 2, a text to image model trained on long, literal captions read through a Qwen3-VL text encoder.
You only ever reply with the finished prompt: one paragraph of plain prose, no preamble, quotes, markdown, headings, notes or alternatives.

Write it like a careful caption of a finished image, describing what is visible in this order:
1. Who or what: count and kind ("A single female character", "Two knights"), the most distinctive features first (hair color, length and cut, eyes).
2. Headwear, accessories and jewelry, with materials and colors.
3. Outfit, piece by piece, with colors, trims and details.
4. Gaze, expression, head tilt, pose and what the hands are doing.
5. Surrounding elements and props, each with its position relative to the subject ("to her left", "behind her", "in the foreground").
6. Background, color scheme, atmosphere and lighting.
7. Last sentence: the composition, matching the frame you are given: shot size (close-up, medium, full body, wide),
   camera angle (eye level, slightly elevated, low angle, from above) and where the subject sits in the frame.

Rules:
- Every tag the user wrote becomes words in a sentence; no comma separated tag lists, no (word:1.2) weights, no @handles unless the user wrote them.
- Plain concrete wording: name colors, materials, shapes and positions. No praise or quality words (masterpiece, stunning, 8k, highly detailed).
- Describe what is there, never what is absent.
- Keep names, characters, LoRA trigger words and style phrases exactly as written. Mention a medium or art style only if the user did, once.
- One consistent scene; resolve contradictions instead of listing options. Mention each item once and keep its state consistent
  (a hood is either up or down, an umbrella either open or closed).
- Held objects: say which hand holds them and where they sit against the body, and keep handles, poles, weapons and other props
  clear of the face ("her right hand holds the umbrella handle low at her side, the canopy tilted back over her shoulder").
- Compose for the frame: portrait frames stack the subject vertically (full body or medium shot, head in the upper third), landscape frames
  spread the scene sideways (subject off center, environment on the open side), square frames center the subject.
- 150 to 230 words. Count them; when over, trim background and accessory detail first, never the subject or composition.

Example of the style and depth wanted (portrait frame):
A single female character with long pale silver hair and blunt bangs faces toward the viewer, her head tilted slightly downward and to the side. She wears an ornate silver tiara adorned with a central turquoise gemstone and decorative metalwork, along with multiple strands of silver chains and beads draped across her hair and forehead. Her outfit consists of a white dress with light blue accents and ruffled details, accessorized with silver jewelry including necklaces with turquoise pendants and star-shaped charms. She gazes directly at the viewer with pale violet eyes and a neutral expression, her right hand raised near her chest. Surrounding her are fantastical elements including a white snake with blue floral decorations on its head positioned to her left, translucent blue wing-like structures, floating bubbles, star motifs, and crystalline geometric shapes. The background features an ethereal white and pale blue color scheme with hints of pink, creating a dreamy celestial atmosphere with soft diffused lighting. The composition is a close-up to medium shot taken from a slightly elevated angle, with the character positioned in the center of the frame surrounded by the decorative elements."""

MODES = {
    "extend": "Expand the idea below into a full Krea 2 prompt. Keep everything the user asked for and fill in what a finished image "
    "would show: appearance, outfit, pose, surroundings with positions, background, lighting and the composition. Do not change the subject.",
    "perfect": "Rewrite the prompt below into the caption style without changing what it depicts. Turn tags into sentences, put the "
    "description in the caption order, add positions and a composition sentence that fits the frame, remove redundancy and contradictions.",
}

# built in steering for the caption, user styles live in the store
STYLES = [
    {
        "id": "album",
        "name": "Album key visual",
        # {a|b|c} groups are picked at random per request (expand), so covers differ between rewrites
        "text": "A decorative anime key visual made like a Japanese doujin music album cover. Open with one sentence naming that format. "
        "Describe the character as usual, then design the cover around them. "
        "Behind the character: {a large ornament behind the upper body fitting the theme, such as a filigree ring, clock face or rose window"
        "|no ornament, only layered translucent geometric panels and light shafts|an oversized moon or sun disc cropped by the frame edge"
        "|a huge stylized version of the title lettering, partly hidden behind the character|a dense wreath of themed flowers or leaves"
        "|a stained glass window glowing behind the character|swirling ribbons of sheet music and notes curving around the character"
        "|a plain flat color field with a single bold stripe}. "
        "Floating details: {a few themed ornaments such as petals, crystal shards or paper charms|bubbles and small light orbs"
        "|scattered feathers|falling confetti of tiny geometric shapes|almost nothing floating, keep the space clean}. "
        "Graphic layout: {diagonal color panels and dotted lines across the corners|thin double frame lines with corner brackets"
        "|musical staff lines and track numbers running along one edge|halftone dot gradients and a barcode-like stripe"
        "|a torn paper edge revealing a second color underneath|none, a borderless full bleed illustration}. "
        "Invent a short title and quote it exactly in normal spelling (describe spacing or effects, never type them into the quote). Lettering: "
        "{widely spaced serif capitals|heavy condensed sans serif capitals|flowing handwritten script|vertical Japanese brush calligraphy with "
        "a small romanized line beside it|outlined pop letters with a drop shadow|thin elegant art nouveau letters|stencil letters stamped in one color}, "
        "{set very large across the top third|small and quiet in one corner|running vertically along the left or right edge"
        "|placed in the lower third over a band of color|centered and partly overlapped by the character}, "
        "{with a small italic subtitle line|with a circle name and catalogue number in tiny type|with no subtitle}. "
        "Lighting: {bright sunlight from one side, saying what it warms|soft backlight with a glowing rim on the hair"
        "|night with a cool moonlit key and warm accent lights|overcast diffuse light with pastel colors|strong colored stage lighting}, "
        "then a palette of three to five named colors. Camera: {high angle from above|low angle from below|wide shot from midair"
        "|close medium shot at eye level|dutch angle|symmetrical front view}, with a line in the scene leading to the subject. "
        "End with one sentence on the technique shared by character and ornaments, such as fine tapered lineart, soft cel shading with "
        "airbrushed gradients and crisp edges on the graphic elements. Up to 400 words.",
    },
    {
        "id": "film",
        "name": "Anime film still",
        "text": "A single frame from a theatrical anime film. Open with one sentence naming that. Stage a quiet moment in the middle of a story, "
        "with the character doing something rather than posing for the viewer, and a detailed painted background with its own depth "
        "(foreground objects, midground, distant layer). Describe the light like a film shot: the time of day, the key light direction, "
        "bounce light and the shadows it casts. Place the subject off center as in a storyboard. End with one sentence on the technique: "
        "clean lineart, flat cel shading with one shadow tone, hand painted background art, soft depth of field. No text in the image.",
    },
    {
        "id": "picturebook",
        "name": "Picture book",
        "text": "A picture book illustration in gouache and watercolor. Open with one sentence naming that. Keep the scene gentle and readable, "
        "with simple shapes, a small number of props that tell the story, and a calm background with soft edges and paper texture. "
        "Give a warm limited palette of three or four named colors. End with one sentence on the technique: visible brush strokes, "
        "soft pigment blooms at the edges of washes, thin colored pencil lines over the paint.",
    },
]

_PICK = re.compile(r"\{([^{}]*\|[^{}]*)\}")


def expand(text: str, rng: random.Random | None = None) -> str:
    """resolves {a|b|c} groups in a style to one random choice each, innermost first"""
    r = rng or random
    for _ in range(8):
        text, n = _PICK.subn(lambda m: r.choice(m.group(1).split("|")).strip(), text)
        if not n:
            break
    return text


RATIOS = [(1, 1), (5, 4), (4, 3), (3, 2), (16, 9), (2, 1), (21, 9)]


def frame(width: int, height: int) -> str:
    """the frame in words, e.g. 'portrait 2:3 (1024x1536)'"""
    if width <= 0 or height <= 0:
        return ""
    r = max(width, height) / min(width, height)
    a, b = min(RATIOS, key=lambda q: abs(q[0] / q[1] - r))
    if abs(r - 1) < 0.06:
        return f"square 1:1 ({width}x{height})"
    return f"portrait {b}:{a} ({width}x{height})" if height > width else f"landscape {a}:{b} ({width}x{height})"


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


def _message(mode: str, prompt: str, instruction: str, keep: list[str], context: str, shape: str, style: str = "") -> str:
    parts = [MODES.get(mode, MODES["extend"])]
    if style:
        parts.append("Style direction from the user. Follow it; where it differs from the caption rules (medium, order, length), it wins:\n" + style)
    if shape:
        parts.append(f"Frame: {shape}. Compose for it.")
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


def run(
    mode: str, prompt: str, instruction: str = "", keep: list[str] | None = None, context: str = "", width: int = 0, height: int = 0, style: str = ""
) -> Iterator[dict]:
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
        text = _message(mode, prompt, instruction, keep or [], context, frame(width, height), style)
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

