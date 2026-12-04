"""cc_strip_defer: wrapper sessions get full tools deferred behind ToolSearch; others keep them unlisted."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_proxy import load  # noqa: E402


class Defer(unittest.TestCase):
    def setUp(self):
        self.p = load("cc_strip_proxy")

    def test_wrapper_mark_taken_out_of_system(self):
        cc = {"type": "ephemeral"}
        ident = {"type": "text", "text": "You are Claude Code."}
        out, st = self.p.strip_system([ident, {"type": "text", "text": "cctl:wrapper", "cache_control": cc}])
        self.assertEqual((out, st["wrapper"]), ([{**ident, "cache_control": cc}], 1))
        out, st = self.p.strip_system([ident])
        self.assertEqual(st["wrapper"], 0)
        self.assertEqual(self.p.strip_system("cctl:wrapper\n")[0], "")
        # Claude Code appends its own paragraphs (enableArtifact: one about Artifact) to the prompt file's text
        out, st = self.p.strip_system([ident, {"type": "text", "text": "cctl:wrapper\n\nTo make a change."}])
        self.assertEqual((out[1]["text"], st["wrapper"]), ("To make a change.", 1))

    def test_wrapper_defers_full_tools_and_moves_their_lists(self):
        tool = lambda n: {"name": n, "description": n + " does things", "input_schema": {}}  # noqa: E731
        tools = [tool(n) for n in ("Bash", "ToolSearch", "Skill", "Workflow", "NotebookEdit")]
        skills = "The following skills are available for use with the Skill tool:\n\n- a: b\n\n"
        deferred = "The following deferred tools are now available via ToolSearch:\nLSP\nNotebookEdit\n\n"
        sys_msg = {"role": "system", "content": [{"type": "text", "text": deferred + skills}]}
        later = {"role": "system", "content": [{"type": "text", "text": deferred}]}
        user = {"role": "user", "content": [{"type": "text", "text": "hi"}]}
        new, msgs, st = self.p.defer_tools(tools, [sys_msg, user, later], 1)
        self.assertEqual([t["name"] for t in new if t.get("defer_loading")], ["Skill", "Workflow"])
        self.assertEqual(st["defer"], 2)
        self.assertEqual(msgs[0]["content"][0]["text"],
                         sys.modules["cc_strip_defer"].LIST_HEAD + "LSP NotebookEdit Skill Workflow\n\n",
                         "names join the first list, on one line; skills list leaves")
        self.assertEqual(msgs[2], later, "a later list stays as Claude Code wrote it")
        skill = next(t for t in new if t["name"] == "Skill")
        self.assertEqual(skill["description"], "Skill does things\n\n" + skills.strip("\n"))
        self.assertNotIn("defer_loading", tools[2], "input must not be modified")

    def test_list_ends_at_the_first_line_that_is_not_a_tool(self):
        tool = lambda n: {"name": n, "description": "", "input_schema": {}}  # noqa: E731
        tools = [tool("ToolSearch"), tool("Workflow")]
        text = ("The following deferred tools are now available via ToolSearch:\nWebFetch\nMcpTaskCheck: checks a task\n"
                "mcp__my-server__do.it\nare you sure: it is ok there is no new line?\nIMPORTANT: keep this\n")
        msgs = [{"role": "system", "content": [{"type": "text", "text": text}]}]
        out = self.p.defer_tools(tools, msgs, 1)[1]
        self.assertEqual(out[0]["content"][0]["text"], sys.modules["cc_strip_defer"].LIST_HEAD
                         + "McpTaskCheck WebFetch Workflow mcp__my-server__do.it\n"
                         + "are you sure: it is ok there is no new line?\nIMPORTANT: keep this\n",
                         "a line with a space before any colon ends the list; it and all after it stay as they were")
        out = self.p.defer_tools(tools, msgs, 0)[1]
        self.assertEqual(out[0]["content"][0]["text"], text.replace("McpTaskCheck: checks a task\n", ""))

    def test_session_specific_tools_stay_out_of_the_list(self):
        tool = lambda n: {"name": n, "description": "", "input_schema": {}}  # noqa: E731
        tools = [tool("ToolSearch"), tool("AskUserQuestion")]
        text = "The following deferred tools are now available via ToolSearch:\nEnterPlanMode\nListMcpResourcesTool\nWebFetch\n"
        new, out, _ = self.p.defer_tools(tools, [{"role": "system", "content": text}], 1)
        self.assertEqual(out[0]["content"], sys.modules["cc_strip_defer"].LIST_HEAD + "WebFetch\n",
                         "interactive-only and MCP-resource tools: same list in every session")
        self.assertTrue(new[1].get("defer_loading"), "still deferred, so ToolSearch can load it")

    def test_default_prompt_leftover_block_goes_appended_text_stays(self):
        ident = {"type": "text", "text": "You are Claude Code, Anthropic's official CLI for Claude, running within the Claude Agent SDK."}
        left = {"type": "text", "text": "\n\n\n - \n -   \n\n# Environment\n - \n\n", "cache_control": {"type": "ephemeral"}}
        out, st = self.p.strip_system([ident, left])
        self.assertEqual(out, [{"type": "text", "text": "You are Claude Code, Anthropic's official CLI for Claude.",
                                "cache_control": {"type": "ephemeral"}}])
        out, _ = self.p.strip_system([ident, {**left, "text": left["text"] + "Appended - by a script.\n\nSecond."}])
        self.assertEqual(out[1]["text"], "Appended - by a script.\n\nSecond.")

    def test_other_sessions_keep_undenied_tools_unlisted(self):
        tool = lambda n, **k: {"name": n, "description": "", "input_schema": {}, **k}  # noqa: E731
        tools = [tool("ToolSearch"), tool("Workflow"), tool("NotebookEdit", defer_loading=True), tool("Skill")]
        deferred = ("The following deferred tools are now available via ToolSearch:\nLSP\n"
                    "NotebookEdit\nRemoteTrigger: triggers\n\n")
        skills = "The following skills are available for use with the Skill tool:\n\n- a: b\n\n"
        msgs = [{"role": "system", "content": [{"type": "text", "text": deferred + skills}]}]
        new, out, st = self.p.defer_tools(tools, msgs, 0)
        self.assertEqual([t["name"] for t in new if t.get("defer_loading")], ["Workflow", "NotebookEdit", "Skill"],
                         "DEFER tools too: a script's plain `claude -p` must not get Skill/Agent in full")
        self.assertEqual(out[0]["content"][0]["text"], "The following deferred tools are now available via ToolSearch:\nLSP\n\n",
                         "and the skills list goes")
        self.assertEqual(next(t for t in new if t["name"] == "Skill")["description"], "")
        self.assertEqual((st["defer"], st["unlisted"]), (2, 2))
        only = [{"role": "system", "content": "The following deferred tools are now available via ToolSearch:\nCronList\n"}]
        self.assertEqual(self.p.defer_tools(tools, only, 0)[1], [], "a list left empty goes, never sent empty")

    def test_nothing_deferred_without_tool_search(self):
        tools = [{"name": "Workflow", "description": "", "input_schema": {}}]
        self.assertEqual(self.p.defer_tools(tools, [], 1)[0], tools)


if __name__ == "__main__":
    unittest.main()
