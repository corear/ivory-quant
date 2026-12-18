#!/usr/bin/env python3
"""The Astra desk without Codex: the same night run on the OpenAI Responses API, for cron.

    export OPENAI_API_KEY=...
    python astra/agent.py                      # gpt-6.3-astra, effort xhigh, 8 hours max
    python astra/agent.py --effort default     # omit the reasoning setting (persistent reasoning)
    python astra/agent.py --dry-run            # no API, no key: a scripted fake model that proves the plumbing

The model gets six tools: list_skills, read_skill, run, read_file, write_file, finish.
It can only run bots/<name>/bot.py, strategies/<name>/strategy.py and strategies/worldquant-101-alphas/run.py,
only read inside out/, and only write inside out/astra/. Paper only: there is no tool that places an order.
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARG_RE = re.compile(r"^[A-Za-z0-9_.,:=/+-]+$")
RUN_TIMEOUT = 900
RUN_RETURN_CHARS = 12000
SKILL_MAX = 20 * 1024
READ_MAX = 20000
WRITE_MAX = 400 * 1024
EFFORTS = ("low", "medium", "high", "xhigh", "max", "default")


# ---------------------------------------------------------------- the desk on disk

def discover():
    """name -> dict(kind, skill, script or None), read from the folders on disk."""
    found = {}
    for kind, script in (("skill", None), ("strategy", "strategy.py"), ("bot", "bot.py")):
        folder = {"skill": "skills", "strategy": "strategies", "bot": "bots"}[kind]
        base = ROOT / folder
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            skill = d / "SKILL.md"
            if not (d.is_dir() and skill.is_file()):
                continue
            s = script
            if d.name == "worldquant-101-alphas":
                s = "run.py"
            if s is not None and not (d / s).is_file():
                s = None
            found[d.name] = dict(kind=kind, skill=skill, script=(d / s) if s else None)
    return found


class Desk:
    def __init__(self, date=None):
        self.date = date or dt.date.today().isoformat()
        self.out = ROOT / "out" / "astra" / self.date
        self.items = discover()
        self.finished = False
        self.memo_path = None

    # tools ----------------------------------------------------------------

    def list_skills(self):
        rows = [dict(name=n, kind=v["kind"], runnable=v["script"] is not None,
                     path=str(v["skill"].relative_to(ROOT)).replace("\\", "/"))
                for n, v in self.items.items()]
        return json.dumps(rows, indent=1)

    def read_skill(self, name):
        v = self.items.get(name)
        if v is None:
            return f"error: unknown skill '{name}'. Call list_skills."
        text = v["skill"].read_text(encoding="utf-8", errors="replace")
        if len(text.encode("utf-8")) > SKILL_MAX:
            text = text.encode("utf-8")[:SKILL_MAX].decode("utf-8", "ignore") + "\n[cut at 20 KB]"
        return text

    def run(self, name, args=None):
        args = list(args or [])
        v = self.items.get(name)
        if v is None:
            return f"error: unknown name '{name}'. Call list_skills."
        if v["script"] is None:
            return f"error: '{name}' has no script to run. Read its SKILL.md and follow it by hand."
        for a in args:
            if not isinstance(a, str) or not ARG_RE.match(a) or ".." in a:
                return f"error: argument {a!r} is not allowed (letters, digits and _ . , : = / + - only, no '..')."
        self.out.mkdir(parents=True, exist_ok=True)
        dest = self.out / f"{name}.txt"
        n = 2
        while dest.exists():
            dest = self.out / f"{name}_{n}.txt"
            n += 1
        cmd = [sys.executable, str(v["script"]), *args]
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        t0 = time.time()
        try:
            p = subprocess.run(cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=RUN_TIMEOUT, env=env)
            code = p.returncode
            text = p.stdout.decode("utf-8", "replace")
        except subprocess.TimeoutExpired as e:
            code = "timeout"
            text = (e.stdout or b"").decode("utf-8", "replace") + f"\n[killed after {RUN_TIMEOUT} s]"
        dest.write_text(f"$ {name} {' '.join(args)}\n(exit {code}, {time.time() - t0:.0f} s)\n\n{text}", encoding="utf-8")
        tail = text[-RUN_RETURN_CHARS:]
        cut = "" if len(text) <= RUN_RETURN_CHARS else f"[output cut to the last {RUN_RETURN_CHARS} chars; full text in {self._rel(dest)}]\n"
        return f"exit code: {code}\nfull output saved to: {self._rel(dest)}\n{cut}{tail}"

    def read_file(self, path, offset=0):
        p = self._inside(path, ROOT / "out")
        if isinstance(p, str):
            return p
        if not p.is_file():
            return f"error: no such file {path}"
        text = p.read_text(encoding="utf-8", errors="replace")
        offset = max(0, int(offset or 0))
        chunk = text[offset:offset + READ_MAX]
        more = f"\n[chars {offset}-{offset + len(chunk)} of {len(text)}; pass offset={offset + len(chunk)} for more]" if offset + len(chunk) < len(text) else ""
        return chunk + more

    def write_file(self, path, text):
        p = self._inside(path, ROOT / "out" / "astra")
        if isinstance(p, str):
            return p
        if len(text.encode("utf-8")) > WRITE_MAX:
            return "error: file too large (400 KB max)"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return f"wrote {self._rel(p)} ({len(text)} chars)"

    def finish(self, memo):
        self.out.mkdir(parents=True, exist_ok=True)
        self.memo_path = self.out / "memo.md"
        self.memo_path.write_text(memo, encoding="utf-8")
        self.finished = True
        return f"memo written to {self._rel(self.memo_path)}. The run is over."

    def call(self, name, args):
        try:
            if name == "list_skills":
                return self.list_skills()
            if name == "read_skill":
                return self.read_skill(str(args.get("name", "")))
            if name == "run":
                return self.run(str(args.get("name", "")), args.get("args") or [])
            if name == "read_file":
                return self.read_file(str(args.get("path", "")), args.get("offset", 0))
            if name == "write_file":
                return self.write_file(str(args.get("path", "")), str(args.get("text", "")))
            if name == "finish":
                return self.finish(str(args.get("memo", "")))
            return f"error: unknown tool '{name}'"
        except Exception as e:  # a tool error goes back to the model, it never kills the loop
            return f"error: {e.__class__.__name__}: {e}"

    # helpers --------------------------------------------------------------

    def _rel(self, p):
        return str(Path(p).resolve().relative_to(ROOT)).replace("\\", "/")

    def _inside(self, path, base):
        if not path or "\x00" in path:
            return "error: empty path"
        q = Path(path)
        q = (q if q.is_absolute() else ROOT / q).resolve()
        base = base.resolve()
        try:
            q.relative_to(base)
        except ValueError:
            return f"error: path must be inside {self._rel(base)}/"
        return q


TOOLS = [
    {"type": "function", "name": "list_skills", "strict": False,
     "description": "List every skill folder: name, kind (skill, strategy or bot), path of its SKILL.md and whether it has a script that run can start.",
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"type": "function", "name": "read_skill", "strict": False,
     "description": "Return the SKILL.md of one skill, strategy or bot (cut at 20 KB).",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
    {"type": "function", "name": "run", "strict": False,
     "description": "Run bots/<name>/bot.py or strategies/<name>/strategy.py (worldquant-101-alphas uses run.py) from the repo root. "
                    "Full output is saved to out/astra/<date>/<name>.txt; the last 12000 characters come back with the exit code. "
                    "Timeout 900 s. Each arg must match [A-Za-z0-9_.,:=/+-]+.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"},
                                                     "args": {"type": "array", "items": {"type": "string"}}},
                    "required": ["name"]}},
    {"type": "function", "name": "read_file", "strict": False,
     "description": "Read a text file inside out/ (20000 characters per call; use offset for more).",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer"}},
                    "required": ["path"]}},
    {"type": "function", "name": "write_file", "strict": False,
     "description": "Write a text file inside out/astra/ (for example out/astra/<date>/progress.md). Overwrites.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "text": {"type": "string"}},
                    "required": ["path", "text"]}},
    {"type": "function", "name": "finish", "strict": False,
     "description": "Write the final memo to out/astra/<date>/memo.md and end the run. Call it once, last.",
     "parameters": {"type": "object", "properties": {"memo": {"type": "string"}}, "required": ["memo"]}},
]


# ---------------------------------------------------------------- the models

class FakeModel:
    """Scripted stand-in for the API: proves tools, files and the loop without a key or a network call to OpenAI."""

    def __init__(self, desk):
        self.desk = desk
        self.gen = self._script()
        self.results = {}

    def _script(self):
        d = self.desk
        r = yield ("list_skills", {})
        r = yield ("read_skill", {"name": "head-of-desk"})
        macro = yield ("run", {"name": "macro-regime"})
        tsmom = yield ("run", {"name": "aqr-tsmom"})
        yield ("write_file", {"path": f"out/astra/{d.date}/progress.md",
                              "text": "- [x] macro-regime\n- [x] aqr-tsmom\n(dry run: scripted, not a real night)\n"})
        memo = ["# Astra dry-run memo " + d.date, "",
                "Scripted run, no model. The tool outputs below are real.", "",
                "## macro-regime (out/astra/%s/macro-regime.txt)" % d.date, "", "```", macro[-1500:].strip(), "```", "",
                "## aqr-tsmom (out/astra/%s/aqr-tsmom.txt)" % d.date, "", "```", tsmom[-1500:].strip(), "```", ""]
        yield ("finish", {"memo": "\n".join(memo)})

    def step(self, outputs, user_text=None):
        """outputs: list of (call_id, result) from the previous step (empty at the start)."""
        try:
            if not outputs:
                call = next(self.gen)
            else:
                call = self.gen.send(outputs[-1][1])
        except StopIteration:
            return []
        return [dict(call_id=f"fake_{time.time_ns()}", name=call[0], arguments=json.dumps(call[1]))]


class ApiModel:
    def __init__(self, model, effort, instructions):
        try:
            from openai import OpenAI  # lazy: --dry-run needs no package
        except ImportError:
            sys.exit("The openai package is missing. Run: python -m pip install -r astra/requirements.txt")
        self.client = OpenAI()
        self.model = model
        self.effort = effort
        self.instructions = instructions
        self.prev = None
        self.text = ""

    def _create(self, items):
        import openai
        kw = dict(model=self.model, instructions=self.instructions, input=items, tools=TOOLS)
        if self.effort != "default":
            kw["reasoning"] = {"effort": self.effort}
        if self.prev:
            kw["previous_response_id"] = self.prev
        delay = 5
        for attempt in range(6):
            try:
                return self.client.responses.create(**kw)
            except (openai.APIConnectionError, openai.RateLimitError) as e:
                err = e
            except openai.APIStatusError as e:
                if e.status_code < 500:
                    raise
                err = e
            log(f"api error {err.__class__.__name__}, retry in {delay} s")
            time.sleep(delay)
            delay = min(delay * 2, 120)
        raise err

    def step(self, outputs, user_text=None):
        if self.prev is None:
            items = [{"role": "user", "content": user_text or "Start the night run."}]
        else:
            items = [{"type": "function_call_output", "call_id": cid, "output": out} for cid, out in outputs]
            if user_text:
                items.append({"role": "user", "content": user_text})
        resp = self._create(items)
        self.prev = resp.id
        self.text = getattr(resp, "output_text", "") or ""
        return [dict(call_id=i.call_id, name=i.name, arguments=i.arguments)
                for i in resp.output if getattr(i, "type", "") == "function_call"]


# ---------------------------------------------------------------- the loop

_LOG = None


def log(msg):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    if _LOG is not None:
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def brief(args):
    s = json.dumps(args, ensure_ascii=False)
    return s if len(s) <= 100 else s[:97] + "..."


def main():
    global _LOG
    ap = argparse.ArgumentParser(description="Astra desk on the OpenAI Responses API.")
    ap.add_argument("--model", default="gpt-6.3-astra")
    ap.add_argument("--effort", default="xhigh", choices=EFFORTS,
                    help="reasoning effort; 'default' omits the setting (use it with persistent reasoning). Default xhigh.")
    ap.add_argument("--hours", type=float, default=8.0, help="wall-clock cap (default 8)")
    ap.add_argument("--max-steps", type=int, default=300, help="cap on model turns (default 300)")
    ap.add_argument("--dry-run", action="store_true", help="scripted fake model, no API and no key")
    a = ap.parse_args()

    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    desk = Desk()
    desk.out.mkdir(parents=True, exist_ok=True)
    _LOG = desk.out / "agent.log"

    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    night = (ROOT / "astra" / "night.md").read_text(encoding="utf-8")
    instructions = f"Today's date: {desk.date}\n\n{agents}\n\n---\n\n{night}"

    if a.dry_run:
        model = FakeModel(desk)
        log(f"dry run, {len(desk.items)} skills on disk, output in {desk._rel(desk.out)}/")
    else:
        if not os.environ.get("OPENAI_API_KEY"):
            sys.exit("OPENAI_API_KEY is not set. Set it, or use --dry-run.")
        model = ApiModel(a.model, a.effort, instructions)
        log(f"model {a.model}, effort {a.effort}, cap {a.hours} h / {a.max_steps} steps, output in {desk._rel(desk.out)}/")

    start = time.time()
    deadline = start + a.hours * 3600
    pending = []          # list of (call_id, output) from the last step
    user_text = "Start the night run."
    nudges = 0
    step = 0
    over = False
    while not desk.finished:
        step += 1
        if over:
            break         # the final request to finish was already answered without a finish call
        if time.time() > deadline or step > a.max_steps:
            over = True
            user_text = "You are out of time or steps. Call finish now with the memo from what you have. Mark what is missing as failed."
            log("cap reached: asking for finish")
        calls = model.step(pending, user_text)
        pending, user_text = [], None
        if not calls:
            nudges += 1
            if nudges > 3 or a.dry_run:
                log("the model stopped without calling finish: ending")
                break
            log(f"step {step}: no tool call, reminding the model to continue or call finish")
            user_text = "Continue the night run. When everything is done call finish with the memo."
            continue
        for c in calls:
            try:
                args = json.loads(c["arguments"] or "{}")
                out = desk.call(c["name"], args)
            except json.JSONDecodeError:
                args = {}
                out = "error: arguments were not valid JSON"
            first = out.splitlines()[0] if out else ""
            log(f"step {step}: {c['name']} {brief(args)} -> {len(out)} chars, {first[:60]}")
            pending.append((c["call_id"], out))
            if desk.finished:
                break

    if not desk.finished:
        p = desk.out / "memo.md"
        p.write_text(f"# Astra memo {desk.date}\n\nINCOMPLETE: the run ended without a finish call "
                     f"(steps {step}, {time.time() - start:.0f} s). Read progress.md and the .txt files in this folder.\n",
                     encoding="utf-8")
        log(f"no memo from the model; wrote a stub to {desk._rel(p)}")
        return 2
    log(f"done in {time.time() - start:.0f} s, {step} steps. Memo: {desk._rel(desk.memo_path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
