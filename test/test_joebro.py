"""joebro CLI against a fake JoeBro backend: link, hooks (incl. the Stop-hook
handover), opencode pull, ping, MCP handshake/tools, plugin init/push, install.
Run: python3 -m unittest discover -s test"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOEBRO = os.path.join(ROOT, "bin", "joebro-agents")


class Fake(BaseHTTPRequestHandler):
    log = []
    inbox = []

    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        Fake.log.append(("GET", self.path, self.headers.get("Authorization"), None))
        if self.headers.get("Authorization") != "Bearer sekrit":
            return self._send({"detail": "unauthorized"}, 401)
        if self.path.startswith("/api/coding-agents/inbox"):
            msgs, Fake.inbox[:] = list(Fake.inbox), []
            return self._send({"ok": True, "messages": msgs})
        if self.path.startswith("/api/shared-memory/brief"):
            return self._send({"ok": True, "brief": "Shared memory (JoeBro) for proj.\n- [testing] Run tests with make test.", "tokens": 18})
        if self.path.startswith("/api/shared-memory/mirror"):
            return self._send({"ok": True, "files": {"MEMORY.md": "# Memory: proj\n- Run tests with make test.\n", "ARCHIVE.md": "# Archive\n"}})
        if self.path == "/api/coding-agents":
            return self._send({"ok": True, "nodes": [{"id": "code:mac:claude:s1", "source": "claude", "host": "mac", "name": "proj",
                                                      "cwd": "/w/proj", "status": "running", "detail": ["Bash: make"], "terminal": {}}]})
        return self._send({"ok": True, "plugins": []})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        Fake.log.append(("POST", self.path, self.headers.get("Authorization"), body))
        if self.path == "/api/coding-agents/ping":
            return self._send({"ok": True, "delivered": True, "title": "Claude Code · proj"})
        if self.path == "/api/shared-memory/import":
            return self._send({"ok": True, "files": len(body["files"]), "tokens_before": 900, "tokens_after": 300, "per_agent_before": {"claude": 600, "codex": 300}, "brief_tokens": 200,
                               "pointer_tokens": 100, "added": 9, "deduped": 3, "superseded": 0, "skipped": 1,
                               "slim": "<!-- joebro:memory:start -->\n# Project memory\npointer\n<!-- joebro:memory:end -->\n"})
        if self.path == "/api/shared-memory":
            return self._send({"ok": True, "outcome": "added", "fact": {"id": "sm_1", "text": body["text"], "topic": body["topic"],
                                                                         "strength": 0.5, "status": "active", "scope": "project"}})
        if self.path == "/api/plugins/install":
            return self._send({"ok": True, "plugin": {"id": "plugin_x", "files": sorted(body["files"])}})
        return self._send({"ok": True})


class JoeBroCLITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = "http://127.0.0.1:%d" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.home = tempfile.mkdtemp()
        Fake.log.clear()
        Fake.inbox.clear()

    def run_cli(self, *args, stdin="", argv0=None, env=None, cwd=None):
        e = dict(os.environ, HOME=self.home)
        for k in list(e):
            if k.startswith(("JOEBRO_", "CLAUDE", "CODEX_", "OPENCODE", "ANTIGRAVITY_")):
                e.pop(k)
        e.update(env or {})
        cmd = [sys.executable, JOEBRO] if not argv0 else [sys.executable, "-c",
               "import sys,runpy; sys.argv=[%r]+sys.argv[1:]; runpy.run_path(%r, run_name='__main__')" % (argv0, JOEBRO)]
        return subprocess.run(cmd + list(args), input=stdin, capture_output=True, text=True, env=e, timeout=30, cwd=cwd)

    def link(self):
        r = self.run_cli("link", self.url, "--token", "sekrit", "--host", "mac")
        self.assertEqual(r.returncode, 0, r.stderr)

    def wait_for(self, path):
        import time
        for _ in range(50):
            hits = [x for x in Fake.log if x[1] == path]
            if hits:
                return hits
            time.sleep(0.05)
        self.fail("no request to " + path)

    def test_link_writes_private_config_and_rejects_bad_token(self):
        bad = self.run_cli("link", self.url, "--token", "nope")
        self.assertNotEqual(bad.returncode, 0)
        self.link()
        cfg = os.path.join(self.home, ".config", "joebro", "agents.json")
        self.assertEqual(oct(os.stat(cfg).st_mode & 0o777), "0o600")
        self.assertEqual(json.load(open(cfg))["host"], "mac")

    def test_claude_subagent_events_carry_the_parent_id(self):
        self.link()
        base = {"session_id": "parent1", "cwd": "/w/proj"}
        self.run_cli("report", "claude", stdin=json.dumps(dict(base, hook_event_name="SubagentStart", agent_id="a1", agent_type="Explore")))
        self.run_cli("report", "claude", stdin=json.dumps(dict(base, hook_event_name="PreToolUse", agent_id="a1", agent_type="Explore",
                                                                tool_name="Bash", tool_input={"command": "ls"})))
        self.run_cli("report", "claude", stdin=json.dumps(dict(base, hook_event_name="SubagentStop", agent_id="a1", agent_type="Explore",
                                                                last_assistant_message="found 3 files")))
        import time
        for _ in range(60):
            evs = [x[3] for x in Fake.log if x[1] == "/api/coding-agents/event"]
            if len(evs) >= 3:
                break
            time.sleep(0.05)
        by = {e["event"]: e for e in evs}
        self.assertEqual((by["subagent_start"]["session_id"], by["subagent_start"]["parent_session_id"], by["subagent_start"]["subagent_type"]),
                         ("a1", "parent1", "Explore"))
        self.assertEqual((by["tool"]["session_id"], by["tool"]["parent_session_id"]), ("a1", "parent1"))
        self.assertEqual((by["subagent_stop"]["session_id"], by["subagent_stop"]["text"]), ("a1", "found 3 files"))

    def test_subagent_stop_never_pulls_the_parents_messages(self):
        self.link()
        Fake.inbox.append({"from": "joebro", "text": "for the parent"})
        r = self.run_cli("report", "claude", stdin=json.dumps({"hook_event_name": "SubagentStop", "session_id": "p", "agent_id": "a1"}))
        self.assertEqual(r.stdout, "")
        self.assertEqual(len(Fake.inbox), 1)

    def test_codex_spawn_agent_tool_reports_a_child_that_ends_with_its_parent(self):
        self.link()
        self.run_cli("report", "codex", stdin=json.dumps({"hook_event_name": "PreToolUse", "session_id": "c1", "cwd": "/w/proj",
                                                           "tool_name": "spawn_agent", "tool_use_id": "t9", "tool_input": {"message": "review the diff"}}))
        import time
        for _ in range(60):
            evs = [x[3] for x in Fake.log if x[1] == "/api/coding-agents/event"]
            if len(evs) >= 2:
                break
            time.sleep(0.05)
        kinds = {e["event"]: e for e in evs}
        self.assertIn("tool", kinds)
        sub = kinds["subagent_start"]
        self.assertEqual((sub["session_id"], sub["parent_session_id"], sub["ends_with_parent"], sub["source"], sub["host"]), ("c1:sub:t9", "c1", True, "codex", "mac"))

    def test_plugin_hooks_json_lists_subagent_hooks(self):
        hooks = json.load(open(os.path.join(ROOT, "claude-code", "hooks", "hooks.json")))["hooks"]
        self.assertIn("SubagentStart", hooks)
        self.assertIn("SubagentStop", hooks)

    def test_hook_is_silent_and_does_nothing_when_unlinked(self):
        r = self.run_cli("report", "claude", stdin=json.dumps({"hook_event_name": "Stop", "session_id": "s1"}))
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(Fake.log, [])

    def test_tool_event_is_reported_in_background(self):
        self.link()
        r = self.run_cli("report", "claude", stdin=json.dumps({"hook_event_name": "PreToolUse", "session_id": "s1", "cwd": "/w/proj",
                                                                "tool_name": "Edit", "tool_input": {"file_path": "/w/proj/src/app.py"}}))
        self.assertEqual(r.stdout, "")
        ev = self.wait_for("/api/coding-agents/event")[0][3]
        self.assertEqual((ev["event"], ev["tool"], ev["text"], ev["host"], ev["source"]), ("tool", "Edit", "app.py", "mac", "claude"))

    def test_stop_hook_hands_over_queued_message(self):
        self.link()
        Fake.inbox.append({"from": "JoeBro", "text": "also run the tests"})
        r = self.run_cli("report", "claude", stdin=json.dumps({"hook_event_name": "Stop", "session_id": "s1"}))
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertEqual(out["reason"], "also run the tests")
        self.assertEqual(self.wait_for("/api/coding-agents/event")[0][3]["event"], "prompt")

    def test_legacy_alias_and_opencode_pull(self):
        self.link()
        Fake.inbox.append({"from": "Codex", "text": "rebase first"})
        r = self.run_cli("pull", "opencode", "s9", argv0="joebro-agent-report")
        self.assertEqual(json.loads(r.stdout), [{"from": "Codex", "text": "rebase first"}])

    def test_ping_names_the_harness(self):
        self.link()
        r = self.run_cli("ping", "Deploy finished", env={"CLAUDECODE": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        body = self.wait_for("/api/coding-agents/ping")[0][3]
        self.assertEqual((body["message"], body["source"], body["host"]), ("Deploy finished", "claude", "mac"))
        self.assertEqual(self.run_cli("ping", argv0="joebro-ping").returncode != 0, True)

    def test_mcp_handshake_lists_and_calls_tools(self):
        self.link()
        reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "coding_agents_list", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "nope"}}]
        r = self.run_cli("mcp", stdin="\n".join(json.dumps(x) for x in reqs) + "\n")
        out = [json.loads(l) for l in r.stdout.splitlines()]
        self.assertEqual([o["id"] for o in out], [1, 2, 3, 4])
        self.assertEqual(out[0]["result"]["protocolVersion"], "2025-06-18")
        names = {t["name"] for t in out[1]["result"]["tools"]}
        self.assertTrue({"joebro_ping", "coding_agent_send", "joebro_plugin_install"} <= names)
        self.assertEqual(json.loads(out[2]["result"]["content"][0]["text"])["agents"][0]["status"], "running")
        self.assertIn("error", out[3])

    def repo(self):
        d = os.path.join(tempfile.mkdtemp(), "proj")
        os.makedirs(d)
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(["git", "-C", d, "remote", "add", "origin", "git@github.com:acme/proj.git"], check=True)
        return os.path.realpath(d)

    def test_session_start_injects_the_memory_brief_once(self):
        self.link()
        d = self.repo()
        for source in ("claude", "codex"):
            r = self.run_cli("report", source, stdin=json.dumps({"hook_event_name": "SessionStart", "session_id": "s1", "cwd": d}))
            out = json.loads(r.stdout)["hookSpecificOutput"]
            self.assertEqual(out["hookEventName"], "SessionStart")
            self.assertIn("make test", out["additionalContext"])
        get = [x for x in Fake.log if x[1].startswith("/api/shared-memory/brief")][0][1]
        self.assertIn("remote=git%40github.com%3Aacme%2Fproj.git", get)
        # no per-turn injection: a prompt or a tool call prints nothing
        for ev in ({"hook_event_name": "UserPromptSubmit", "prompt": "hi"}, {"hook_event_name": "PreToolUse", "tool_name": "Bash"}):
            self.assertEqual(self.run_cli("report", "claude", stdin=json.dumps(dict(ev, session_id="s1", cwd=d))).stdout, "")
        off = self.run_cli("report", "claude", stdin=json.dumps({"hook_event_name": "SessionStart", "session_id": "s1", "cwd": d}),
                           env={"JOEBRO_MEMORY": "off"})
        self.assertEqual(off.stdout, "")

    def test_memory_tools_send_project_and_provenance(self):
        self.link()
        d = self.repo()
        req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "memory_remember", "arguments": {"text": "Run tests with make test.", "topic": "testing"}}})
        r = self.run_cli("mcp", stdin=req + "\n", cwd=d, env={"CLAUDECODE": "1"})
        out = json.loads(json.loads(r.stdout)["result"]["content"][0]["text"])
        self.assertEqual(out, {"ok": True, "fact": {"id": "sm_1", "text": "Run tests with make test.", "topic": "testing", "strength": 0.5},
                               "outcome": "added"})
        body = [x for x in Fake.log if x[1] == "/api/shared-memory"][0][3]
        self.assertEqual((body["path"], body["remote"], body["agent"], body["host"], body["source"]),
                         (d, "git@github.com:acme/proj.git", "claude", "mac", "mcp"))

    def test_memory_import_keeps_instructions_and_moves_learned_memory(self):
        self.link()
        d = self.repo()
        open(os.path.join(d, "CLAUDE.md"), "w").write("# Proj\n- Run tests with make test.\n" * 20)
        open(os.path.join(d, "AGENTS.md"), "w").write("# Proj\n- Use tabs.\n" * 20)
        os.makedirs(os.path.join(d, ".opencode"))
        open(os.path.join(d, ".opencode", "AGENTS.md"), "w").write("- OpenCode rule one is here.\n")
        mem = os.path.join(self.home, ".claude", "projects", d.replace("/", "-").replace("_", "-").replace(".", "-"), "memory")
        os.makedirs(mem)
        open(os.path.join(mem, "MEMORY.md"), "w").write("- The user prefers small commits.\n")
        dry = self.run_cli("memory", "import", cwd=d)
        self.assertIn("Nothing on disk was changed", dry.stdout)
        sent = [x for x in Fake.log if x[1] == "/api/shared-memory/import"][0][3]
        self.assertEqual([f["agent"] for f in sent["files"]], ["claude"])        # learned memory only
        r = self.run_cli("memory", "import", "--write", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        for name, rule in (("CLAUDE.md", "make test"), ("AGENTS.md", "Use tabs")):
            text = open(os.path.join(d, name)).read()
            self.assertTrue(text.startswith("# Proj") and rule in text and text.count("joebro:memory:start") == 1)
        self.assertTrue(os.path.exists(os.path.join(d, ".opencode", "AGENTS.md")))
        self.assertFalse(os.path.exists(os.path.join(mem, "MEMORY.md")))
        self.assertTrue(os.path.exists(os.path.join(mem, "MEMORY.md.before-joebro")))
        self.assertEqual(os.listdir(os.path.join(d, ".joebro", "memory", "imported")), ["claude-memory_MEMORY.md"])
        again = self.run_cli("memory", "import", "--write", cwd=d)          # idempotent: one pointer block
        self.assertIn("No learned agent memory found", again.stdout)
        self.assertEqual(open(os.path.join(d, "AGENTS.md")).read().count("joebro:memory:start"), 1)
        Fake.log.clear()
        self.run_cli("memory", "import", "--include-instructions", cwd=d)
        sent = [x for x in Fake.log if x[1] == "/api/shared-memory/import"][0][3]
        self.assertEqual(sorted(f["agent"] for f in sent["files"]), ["claude", "codex", "opencode"])
        self.assertNotIn("joebro:memory", "".join(f["text"] for f in sent["files"]))

    def test_install_wires_the_mcp_server_for_codex_and_opencode(self):
        os.makedirs(os.path.join(self.home, ".codex"))
        os.makedirs(os.path.join(self.home, ".config", "opencode"))
        open(os.path.join(self.home, ".codex", "config.toml"), "w").write('model = "gpt-5"\n')
        open(os.path.join(self.home, ".config", "opencode", "opencode.json"), "w").write('{"theme": "dark"}')
        for _ in range(2):
            self.assertEqual(self.run_cli("install").returncode, 0)
        toml = open(os.path.join(self.home, ".codex", "config.toml")).read()
        self.assertEqual(toml.count("[mcp_servers.joebro]"), 1)
        self.assertTrue(toml.startswith('model = "gpt-5"'))
        oc = json.load(open(os.path.join(self.home, ".config", "opencode", "opencode.json")))
        self.assertEqual((oc["theme"], oc["mcp"]["joebro"]["command"][1]), ("dark", "mcp"))
        self.run_cli("install", "--uninstall")
        self.assertNotIn("joebro", open(os.path.join(self.home, ".codex", "config.toml")).read())
        self.assertNotIn("joebro", json.load(open(os.path.join(self.home, ".config", "opencode", "opencode.json")))["mcp"])

    def test_plugin_init_then_push_sends_text_files(self):
        self.link()
        d = os.path.join(self.home, "my-plugin")
        r = self.run_cli("plugin", "init", "my-plugin", d)
        self.assertEqual(r.returncode, 0, r.stderr)
        m = json.load(open(os.path.join(d, "joebro-plugin.json")))
        self.assertEqual((m["schema"], m["id"]), ("joebro.plugin/1", "my-plugin"))
        os.makedirs(os.path.join(d, "__pycache__"))
        open(os.path.join(d, "__pycache__", "x.pyc"), "wb").write(b"\0")
        r = self.run_cli("plugin", "push", d)
        self.assertEqual(json.loads(r.stdout)["plugin"]["files"], ["joebro-plugin.json", "tools.py", "ui/index.html"])
        self.assertNotEqual(self.run_cli("plugin", "init", "Bad Id").returncode, 0)

    def test_install_merges_hooks_without_touching_others_and_uninstalls(self):
        os.makedirs(os.path.join(self.home, ".claude"))
        settings = os.path.join(self.home, ".claude", "settings.json")
        json.dump({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "/usr/bin/other-hook"}]}]}, "theme": "dark"},
                  open(settings, "w"))
        for _ in range(2):   # idempotent
            self.assertEqual(self.run_cli("install", "--claude").returncode, 0)
        d = json.load(open(settings))
        self.assertEqual(d["theme"], "dark")
        cmds = [h["command"] for g in d["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(cmds, ["/usr/bin/other-hook", os.path.join(self.home, ".local", "bin", "joebro-agents") + " report claude"])
        self.assertTrue(os.path.islink(os.path.join(self.home, ".local", "bin", "joebro-ping")))
        self.run_cli("install", "--claude", "--uninstall")
        d = json.load(open(settings))
        self.assertEqual([h["command"] for g in d["hooks"]["Stop"] for h in g["hooks"]], ["/usr/bin/other-hook"])
        self.assertNotIn("SessionStart", d["hooks"])

    def test_agy_hooks_transcript_handover_subagent_question_and_memory(self):
        self.link()
        d = self.repo()
        # SessionStart injects Shared Memory brief via injectSteps.systemMessage
        r = self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "SessionStart", "conversationId": "ag1", "cwd": d, "modelName": "gemini-4-neon-high"
        }))
        out = json.loads(r.stdout)
        self.assertIn("make test", out["injectSteps"][0]["systemMessage"]["systemMessage"])
        # PreInvocation invocationNum=0 reports user prompt
        self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "PreInvocation", "conversationId": "ag1", "cwd": d, "invocationNum": 0,
            "lastUserInput": "fix the build", "modelName": "gemini-4-neon-high"
        }))
        # PreToolUse with invoke_subagent caches Role on parent; child's own hooks read conversation_summaries.db
        import sqlite3
        gdir = os.path.join(self.home, ".gemini", "antigravity-cli")
        os.makedirs(gdir, exist_ok=True)
        con = sqlite3.connect(os.path.join(gdir, "conversation_summaries.db"))
        con.execute("CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY, parent_conversation_id TEXT, agent_name TEXT, title TEXT)")
        con.execute("INSERT INTO conversation_summaries VALUES('ag_sub1', 'ag1', 'research', '')")
        con.commit(); con.close()
        self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "PreToolUse", "conversationId": "ag1", "cwd": d,
            "toolCall": {"id": "c1", "name": "invoke_subagent", "args": {"TypeName": "research", "Role": "Codebase Researcher", "Prompt": "find hooks"}}
        }))
        self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "SessionStart", "conversationId": "ag_sub1", "cwd": d
        }))
        self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "PreToolUse", "conversationId": "ag_sub1", "cwd": d,
            "toolCall": {"id": "sc1", "name": "read_file", "args": {"Path": "/w/proj/a.py"}}
        }))
        self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "Stop", "conversationId": "ag_sub1", "cwd": d, "terminationReason": "NO_TOOL_CALL"
        }))
        # PreToolUse with ask_question reports waiting
        self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "PreToolUse", "conversationId": "ag1", "cwd": d,
            "toolCall": {"id": "c2", "name": "ask_question", "args": {"questions": [{"question": "Which branch?"}]}}
        }))
        # Mid-turn PreInvocation delivers queued inbox message via injectSteps.userMessage
        Fake.inbox.append({"from": "JoeBro", "text": "use main"})
        r_mid = self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "PreInvocation", "conversationId": "ag1", "cwd": d, "invocationNum": 1, "lastUserInput": "fix the build"
        }))
        self.assertEqual(json.loads(r_mid.stdout), {"injectSteps": [{"userMessage": "use main"}]})
        # Stop reads PLANNER_RESPONSE from transcriptPath and hands over queued message via decision:continue
        tpath = os.path.join(self.home, "transcript_full.jsonl")
        with open(tpath, "w") as f:
            f.write(json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "fix the build"}) + "\n")
            f.write(json.dumps({"step_index": 4, "type": "PLANNER_RESPONSE", "content": "Build is green now."}) + "\n")
        Fake.inbox.append({"from": "JoeBro", "text": "also run lint"})
        r_stop = self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "Stop", "conversationId": "ag1", "cwd": d, "transcriptPath": tpath,
            "terminationReason": "NO_TOOL_CALL", "executionNum": 0, "continuationActive": False
        }))
        self.assertEqual(json.loads(r_stop.stdout), {"decision": "continue", "reason": "also run lint"})
        # Next PreInvocation(invocationNum=0) right after Stop continue does NOT duplicate lastUserInput
        r_after = self.run_cli("report", "agy", stdin=json.dumps({
            "hookEventName": "PreInvocation", "conversationId": "ag1", "cwd": d, "invocationNum": 0,
            "lastUserInput": "fix the build"
        }))
        self.assertEqual(r_after.stdout, "")
        import time
        for _ in range(60):
            evs = [x[3] for x in Fake.log if x[1] == "/api/coding-agents/event" and x[3].get("source") == "agy"]
            if len(evs) >= 8:
                break
            time.sleep(0.05)
        kinds = [e["event"] for e in evs]
        self.assertIn("start", kinds)
        self.assertIn("tool", kinds)
        self.assertIn("subagent_start", kinds)
        self.assertIn("subagent_stop", kinds)
        self.assertIn("waiting", kinds)
        waiting_ev = next(e for e in evs if e["event"] == "waiting")
        self.assertEqual(waiting_ev["text"], "Question: Which branch?")
        sub_ev = next(e for e in evs if e["event"] == "subagent_start")
        self.assertEqual((sub_ev["session_id"], sub_ev["parent_session_id"], sub_ev["subagent_type"], sub_ev["name"]),
                         ("ag_sub1", "ag1", "research", "Codebase Researcher"))
        said_ev = next((e for e in evs if e.get("said")), None)
        self.assertIsNotNone(said_ev)
        self.assertEqual(said_ev["said"], "Build is green now.")

    def test_agy_install_merges_hooks_and_mcp_without_touching_others(self):
        gcfg = os.path.join(self.home, ".gemini", "config")
        os.makedirs(gcfg)
        hooks_p = os.path.join(gcfg, "hooks.json")
        mcp_p = os.path.join(gcfg, "mcp_config.json")
        json.dump({"other-hook": {"Stop": [{"type": "command", "command": "/bin/true"}]}}, open(hooks_p, "w"))
        json.dump({"mcpServers": {"other": {"command": "node", "args": ["s.js"]}}}, open(mcp_p, "w"))
        for _ in range(2):
            self.assertEqual(self.run_cli("install", "--agy").returncode, 0)
        h = json.load(open(hooks_p))
        self.assertIn("other-hook", h)
        self.assertIn("joebro", h)
        self.assertEqual(h["joebro"]["PreToolUse"][0]["matcher"], "*")
        self.assertIn("report agy", h["joebro"]["Stop"][0]["command"])
        m = json.load(open(mcp_p))
        self.assertIn("other", m["mcpServers"])
        self.assertEqual(m["mcpServers"]["joebro"]["env"]["JOEBRO_HARNESS"], "agy")
        self.assertEqual(self.run_cli("install", "--agy", "--uninstall").returncode, 0)
        h2 = json.load(open(hooks_p))
        self.assertIn("other-hook", h2)
        self.assertNotIn("joebro", h2)
        m2 = json.load(open(mcp_p))
        self.assertIn("other", m2["mcpServers"])
        self.assertNotIn("joebro", m2["mcpServers"])

    def test_agy_harness_detection_and_nightworker(self):
        self.link()
        r = self.run_cli("ping", "Antigravity done", env={"ANTIGRAVITY_AGENT": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        body = self.wait_for("/api/coding-agents/ping")[0][3]
        self.assertEqual(body["source"], "agy")
        sys.path.insert(0, os.path.join(ROOT, "runtime"))
        import jb_nightworker as nw
        self.assertEqual(nw.NAMES["agy"], "Antigravity")
        argv = nw.agent_argv("agy", "do work", model="gemini-4-neon-high", resume_id="conv-1")
        self.assertEqual(argv[:4], ["agy", "-p", "do work", "--output-format"])
        self.assertIn("--model", argv)
        self.assertIn("gemini-4-neon-high", argv)
        self.assertEqual(argv[-2:], ["--resume", "conv-1"])
        sargv = nw.session_argv("agy", prompt="hi", model="gemini-4-neon-high", resume_id="conv-1", permission="full")
        self.assertIn("--dangerously-skip-permissions", sargv)
        self.assertIn("--prompt-interactive", sargv)
        self.assertIn("hi", sargv)
        parsed = nw.parse_output(json.dumps({"conversation_id": "conv-9", "status": "SUCCESS", "response": "SUMMARY: All set.\nLEARNED: Use pytest for unit tests."}))
        self.assertEqual(parsed["session_id"], "conv-9")
        self.assertIn("All set.", parsed["summary"])
        self.assertEqual(parsed["learned"], ["Use pytest for unit tests."])


    def test_stop_nudge_is_off_by_default_and_opt_in_via_env(self):
        self.link()
        d = self.repo()
        for i in range(4):
            self.run_cli("report", "claude", stdin=json.dumps({
                "hook_event_name": "PreToolUse", "session_id": "nudge_off_1", "cwd": d,
                "tool_name": "Edit", "tool_input": {"file_path": f"/w/proj/f{i}.py"}
            }))
        r_off = self.run_cli("report", "claude", stdin=json.dumps({"hook_event_name": "Stop", "session_id": "nudge_off_1", "cwd": d}))
        self.assertEqual(r_off.stdout, "")

        for i in range(4):
            self.run_cli("report", "claude", env={"JOEBRO_MEMORY_NUDGE": "1"}, stdin=json.dumps({
                "hook_event_name": "PreToolUse", "session_id": "nudge_on_1", "cwd": d,
                "tool_name": "Edit", "tool_input": {"file_path": f"/w/proj/f{i}.py"}
            }))
        r_on = self.run_cli("report", "claude", env={"JOEBRO_MEMORY_NUDGE": "1"}, stdin=json.dumps({"hook_event_name": "Stop", "session_id": "nudge_on_1", "cwd": d}))
        self.assertEqual(json.loads(r_on.stdout)["decision"], "block")
        self.assertIn("memory_remember", json.loads(r_on.stdout)["reason"])

    def test_mcp_wait_does_not_block_other_mcp_calls(self):
        self.link()
        # Start a 5s wait on running agent code:mac:claude:s1 followed immediately by coding_agents_list.
        # coding_agents_list (id=2) must answer BEFORE coding_agent_wait (id=1) times out!
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "coding_agent_wait", "arguments": {"id": "code:mac:claude:s1", "timeout_s": 5}}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "coding_agents_list", "arguments": {}}},
        ]
        r = self.run_cli("mcp", stdin="\n".join(json.dumps(x) for x in reqs) + "\n")
        out = [json.loads(l) for l in r.stdout.splitlines()]
        self.assertEqual([o["id"] for o in out], [2, 1])


if __name__ == "__main__":
    unittest.main()
