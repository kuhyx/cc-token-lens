"""Write the invented sample logs the browser version opens with: python3 web/site/sample.py OUTDIR.

Every name, prompt, tool text and number here is made up; nothing comes from a real log.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from lens_util import estimate_tokens, msg_hash  # noqa: E402

PROJECT = "-home-sam-recipe-box"
MODEL = "claude-sample-model"


def tool(name, about, *args):
    return {"name": name, "description": about, "input_schema": {
        "type": "object", "properties": {a: {"type": "string", "description": f"The {a} to use."} for a in args},
        "required": list(args[:1])}}


TOOLS = [
    tool("Bash", "Run a shell command in the project folder and return what it prints. " * 6, "command", "timeout"),
    tool("Read", "Read a file from disk, with line numbers. Long files come in pages. " * 3, "file_path", "offset"),
    tool("Edit", "Replace one exact piece of text in a file that was read before. " * 3,
         "file_path", "old_string", "new_string"),
    tool("Write", "Create a file, or replace all of an existing one. " * 2, "file_path", "content"),
    tool("Grep", "Search file contents with a regular expression. " * 3, "pattern", "path"),
]
SYSTEM = [
    {"type": "text", "text": "You are a coding assistant working in a terminal. (Invented sample.)"},
    {"type": "text", "text": "# Doing tasks\n" + "Read the code before you change it. Keep changes small "
     "and say what you did. Run the tests when there are some. " * 14 +
     "\n# Tone\n" + "Answer in short plain sentences. Show a command only when it helps. " * 8},
]
MEMORY = ("<system-reminder>\nContents of /home/sam/recipe-box/CLAUDE.md (project instructions):\n\n"
          "# Recipe box\n" + "- Amounts are stored in grams; convert only when shown.\n"
          "- Run `pytest -q` before you say a change is done.\n" * 9 + "</system-reminder>")
SKILLS = ("<system-reminder>\nThe following skills are available for use:\n\n"
          "- release: cut a new version of the recipe box\n- changelog: write the change notes\n"
          "</system-reminder>")


class Log:
    def __init__(self, title, day):
        self.rows = [{"type": "ai-title", "aiTitle": title},
                     {"type": "api-request-shape", "shapeHash": "sample-shape",
                      "shape": {"system": SYSTEM, "tools": TOOLS}}]
        self.day, self.hashes, self.n, self.cached = day, [], 0, 0

    def user(self, *blocks):
        msg = {"role": "user", "content": list(blocks)}
        self.rows.append({"type": "user", "message": msg})
        self.hashes.append(msg_hash("user", msg["content"]))

    def reply(self, *blocks):
        """One API request and the answer to it; usage grows like a cached conversation."""
        self.n += 1
        rid, mid = f"req-{self.n}", f"msg_sample_{self.day}_{self.n}"
        sent = json.dumps([SYSTEM, TOOLS]) + "".join(
            json.dumps(r.get("message")) for r in self.rows if r["type"] in ("user", "assistant"))
        total = round(estimate_tokens(sent) * 1.07)
        out = round(estimate_tokens(json.dumps(blocks)) * 1.1)
        self.rows.append({"type": "api-request", "id": rid, "timestamp": f"2026-01-{self.day:02}T10:{self.n:02}:00Z",
                          "querySource": "repl_main_thread", "params": {"model": MODEL, "max_tokens": 32000},
                          "shapeHash": "sample-shape", "base": f"req-{self.n - 1}" if self.n > 1 else None,
                          "keep": len(self.hashes) - self._new(), "tail": self.hashes[len(self.hashes) - self._new():]})
        usage = {"input_tokens": 4, "cache_read_input_tokens": self.cached,
                 "cache_creation_input_tokens": total - self.cached - 4, "output_tokens": out}
        self.cached = total - 4
        self.rows.append({"type": "assistant", "requestRef": rid, "message": {
            "id": mid, "role": "assistant", "content": list(blocks), "usage": usage}})
        self.hashes.append(msg_hash("assistant", list(blocks)))
        self.sent = len(self.hashes) - 1

    def _new(self):
        return len(self.hashes) - getattr(self, "sent", 0)

    def dump(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in self.rows), encoding="utf-8")


def text(t):
    return {"type": "text", "text": t}


def call(i, name, **args):
    return {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": args}


def result(i, body):
    return {"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": body}


def main_log():
    log = Log("Add a shopping list to the recipe box", 14)
    log.user(text(MEMORY), text(SKILLS), text("Add a shopping list that sums the ingredients of the recipes I pick."))
    log.reply(text("I will look at how recipes are stored."), call(1, "Grep", pattern="class Recipe", path="."))
    log.user(result(1, "box/recipe.py:8:class Recipe:\nbox/store.py:3:from box.recipe import Recipe"))
    log.reply(call(2, "Read", file_path="box/recipe.py"))
    code = "".join(f"{i:4}  def step_{i}(self):\n{i + 1:4}      return self.items[{i}].grams * self.portions\n"
                   for i in range(1, 60, 2))
    log.user(result(2, code))
    log.reply(text("Amounts are in grams, so the sum is direct."), call(
        3, "Write", file_path="box/shopping.py",
        content="def shopping_list(recipes):\n    total = {}\n    for r in recipes:\n        for i in r.items:\n"
                "            total[i.name] = total.get(i.name, 0) + i.grams * r.portions\n    return total\n"))
    log.user(result(3, "File created: box/shopping.py"))
    log.reply(call(4, "Bash", command="pytest -q"))
    log.user(result(4, "........................  24 passed in 0.41s"))
    log.reply(text("The shopping list is in box/shopping.py. All 24 tests pass."))
    log.user(text("Also round every amount to 5 g."))
    log.reply(call(5, "Edit", file_path="box/shopping.py", old_string="return total",
                   new_string="return {k: 5 * round(v / 5) for k, v in total.items()}"))
    log.user(result(5, "Edited box/shopping.py"))
    log.reply(text("Done: each amount is now rounded to the nearest 5 g."))
    return log


def small_log():
    log = Log("Why does the unit test for cups fail?", 12)
    log.user(text(MEMORY), text("test_cups fails on my machine. Why?"))
    log.reply(call(1, "Bash", command="pytest -q -k cups"))
    log.user(result(1, "E   assert 236.6 == 240\n1 failed, 23 deselected"))
    log.reply(text("The test expects a 240 ml cup, the code uses the US cup of 236.6 ml. Pick one and use it in both."))
    return log


if __name__ == "__main__":
    out = Path(sys.argv[1])
    names = [f"{PROJECT}/shopping-list.jsonl", f"{PROJECT}/cups-test.jsonl"]
    main_log().dump(out / names[0])
    small_log().dump(out / names[1])
    (out / "index.json").write_text(json.dumps(names), encoding="utf-8")
