import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import n8n_workflow_check as tool  # noqa: E402


def node(name, kind="n8n-nodes-base.set", params=None, **extra):
    return {"id": f"id-{name}", "name": name, "type": kind, "position": [0, 0], "parameters": params or {}, **extra}


def link(*targets, kind="main"):
    return {kind: [[{"node": t, "type": kind, "index": 0} for t in targets]]}


def flow(*nodes, connections=None, **extra):
    return {"nodes": list(nodes), "connections": connections or {}, **extra}


def rules(workflow, level=None):
    return sorted({f["rule"] for f in tool.check(workflow) if level in (None, f["level"])})


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = tool.main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()


class CheckTests(unittest.TestCase):
    def test_healthy_workflow(self):
        good = flow(node("A"), node("B", params={"v": "={{ $('A').item.json.x }}"}), connections={"A": link("B")})
        self.assertEqual(tool.check(good), [])

    def test_lost_node_types(self):
        self.assertEqual(rules(flow(node("Chat", tool.NOOP, {"model": "gpt"}))), ["placeholder-node"])
        self.assertEqual(rules(flow(node("Memory", tool.NOOP), node("Agent"),
                                    connections={"Memory": link("Agent", kind="ai_memory")})), ["placeholder-node"])
        self.assertEqual(rules(flow(node("Do nothing", tool.NOOP))), [])

    def test_connections(self):
        broken = flow(node("A"), connections={"A": link("Gone"), "Ghost": link("A")})
        self.assertEqual(rules(broken), ["missing-source", "missing-target"])

    def test_duplicate_names(self):
        self.assertEqual(rules(flow(node("A"), node("A", id="other"))), ["duplicate-name"])
        self.assertEqual(rules(flow(node("A"), node("B", id="id-A"))), ["duplicate-id"])
        self.assertEqual(rules(flow(node("A", id=""), node("B", id=""))), [])

    def test_sharing_warnings(self):
        shared = flow(node("A", credentials={"slackApi": {"id": "7", "name": "Mine"}},
                           params={"doc": "1" + "aB3" * 14 + "x"}), pinData={"A": [{}]})
        self.assertEqual(rules(shared, "warning"), ["credential-id", "pinned-data", "resource-id"])

    def test_missing_source_says_what_it_breaks(self):
        renamed = tool.check(flow(node("Start"), node("A"), connections={"Old start": link("A")}))
        self.assertIn("'A' no longer gets its input", renamed[0]["message"])
        leftover = tool.check(flow(node("Start"), node("A"), connections={"Start": link("A"), "Ghost": {"main": [[]]}}))
        self.assertEqual([f["rule"] for f in leftover], ["missing-source"])
        self.assertNotIn("input", leftover[0]["message"])

    def test_malformed(self):
        for change in ({"position": None}, {"position": [1]}, {"position": [1, True]}, {"type": ""}, {"parameters": []},
                       {"id": 7}, {"disabled": None}, {"typeVersion": "1"}):
            self.assertIn("malformed", rules(flow({**node("A"), **change})), change)
        for index in (-1, 1.5, 1001, "0", None, float("inf"), float("nan")):
            bad = flow(node("A"), node("B"), connections={"A": {"main": [[{"node": "B", "type": "main", "index": index}]]}})
            self.assertEqual(rules(bad), ["malformed"], index)
        self.assertEqual(rules(flow(node("A"), node("B"), connections={"A": {"main": [None, [], link("B")["main"][0]]}})), [])

    def test_words_that_look_like_keys(self):
        for text in ("task-ticket-status-updated-by-customer", "sk-reminder-for-new-customers", ".risk-email-header-container-2025"):
            self.assertEqual(rules(flow(node("A", params={"css": text}))), [], text)
        self.assertEqual(rules(flow(node("A", params={"key": "Bearer sk-" + "a8Kd3Lq9Zx7Vb2Nm5Rt1"}))), ["secret"])

    def test_secrets(self):
        key = "AIza" + "Sy4kQ9zXw7LmN2pRt6Vb" + "1Hc8Jd5Gf3Ks0Aq"
        findings = tool.check(flow(node("A", params={"list": [{"key": key}]})))
        self.assertEqual([f["rule"] for f in findings], ["secret"])
        self.assertNotIn(key, json.dumps(findings))
        for stand_in in ("sk-" + "x" * 30, "sk-your-api-key-goes-here-123"):
            self.assertEqual(rules(flow(node("A", params={"key": stand_in}))), [])


class ReferenceTests(unittest.TestCase):
    def missing(self, params, **extra):
        return [(f["node"], f["level"]) for f in tool.check(flow(node("N", params=params, **extra)))
                if f["rule"] == "missing-reference"]

    def test_every_way_to_read_a_node(self):
        for text in ("$('Gone').item.json.a", '$("Gone").all()', '$node["Gone"].json.a', '$items("Gone", 0, 1)',
                     "`Hi ${ $('Gone').first().json.a }`", "a ? $('Gone').item : 1", "[1].map(i => $('Gone').item)",
                     "$ ('Gone').item", '$node?.["Gone"]?.json', '$item("0").$node["Gone"].json.a'):
            self.assertEqual(self.missing({"v": "={{ " + text + " }}"}), [("N", "error")], text)
            self.assertEqual(self.missing({"jsCode": "return " + text}), [("N", "error")], text)

    def test_several_expressions_in_one_value(self):
        text = "=a {{ {x: {y: 1}} }} b {{ $('Gone').item }} c {{ $('N').item }}"
        self.assertEqual(self.missing({"v": text}), [("N", "error")])

    def test_escaped_quote_in_a_name(self):
        self.assertEqual(tool.live_references(r"$('Bob\'s node').item"), {"Bob's node"})

    def test_not_node_reads(self):
        for params in (
            {"jsCode": "// every $('Node Name') must match\nreturn 1"},
            {"jsCode": "/* $('Gone') */ return 1"},
            {"jsCode": "const t = \"use {{ $('Gone').item }}\"; return t"},
            {"jsCode": "const $ = cheerio.load(html); return $('#main').text()"},
            {"jsCode": "page.map((i, $) => $('title').text())"},
            {"jsCode": "page.map($ => $('title').text())"},
            {"jsCode": "function read(html, $) { return $('title').text() }"},
            {"jsCode": "return $$('title').text() + my$('body')"},
            {"query": "{{ $('Gone').item }}"},
            {"jsonBody": "={ \"pageFunction\": \"const $ = context.jQuery; $('title').text()\" }"},
            {"text": "Write $('Gone') to read a node"},
            {"jsCode": r"return s.replace(/['\"]/g, '') + \"$('Gone')\""},
        ):
            self.assertEqual(self.missing(params), [], params)

    def test_regex_does_not_hide_what_follows(self):
        self.assertEqual(self.missing({"jsCode": "const r = /['\"`]/g; return $('Gone').all()"}), [("N", "error")])
        self.assertEqual(self.missing({"jsCode": "const r = a / b; return $('Gone').all()"}), [("N", "error")])

    def test_sql_resolves_without_an_expression_mark(self):
        sql = flow(node("N", "n8n-nodes-base.postgres", {"query": "select '{{ $('Gone').item.json.a }}'"}))
        self.assertEqual(rules(sql), ["missing-reference"])

    def test_dollar_amounts_do_not_hide_reads(self):
        self.assertEqual(self.missing({"v": "={{ $('Gone').item.json['Price ($)'] }}"}), [("N", "error")])

    def test_unconnected_nodes_are_warnings(self):
        workflow = flow(node("Start"), node("A"), node("Spare", params={"v": "={{ $('Gone').item }}"}),
                        connections={"Start": link("A")})
        self.assertEqual(rules(workflow, "error"), [])
        self.assertEqual(rules(workflow, "warning"), ["missing-reference"])

    def test_survivable_reads_are_warnings(self):
        self.assertEqual(self.missing({"jsCode": "try { $items('Gone') } catch (e) {}"}), [("N", "warning")])
        self.assertEqual(self.missing({"v": "={{ $('Gone').item }}"}, disabled=True), [("N", "warning")])


class HostileInputTests(unittest.TestCase):
    """Files come from strangers. Nothing in one may crash the check or be printed raw."""

    def test_odd_shapes(self):
        for odd in (None, [], "x", 7, {"main": None}, {"main": [None]}, {"main": [[None, 3, {"node": None}]]}, {"main": 5}):
            tool.check(flow(node("A"), connections={"A": odd}))
            tool.check({"nodes": [node("A"), None, 4], "connections": odd})
        for field in ("name", "type", "parameters", "credentials", "id", "notes"):
            for odd in (None, [], [1], {}, {"a": 1}, 7, True):
                broken = flow({**node("A", tool.NOOP), field: odd}, node("B"), connections={"A": link("B")})
                tool.check(broken)
                tool.compare(broken, flow(node("A"), node("B")))
                tool.compare(flow(node("A"), node("B")), broken)

    def test_unfinished_code(self):
        for code in ("$('", "`${", "`${`${", "/*", "//", "/[", "'\\", "$('a\\", "}}}}", "{{" * 50, "/" * 2000, "$(" * 2000):
            tool.live_references(code)

    def test_hostile_text_is_fast(self):
        started = time.monotonic()
        for text in ("$('a" * 50_000, "`${" * 50_000, "/[a" * 50_000, "( $" * 50_000, "}}" * 50_000):
            tool.references({"v": "=" + "{{" * 50_000 + text, "jsCode": text})
        self.assertLess(time.monotonic() - started, 5)

    def test_deep_nesting(self):
        deep = "[" * 200_000 + "]" * 200_000
        found, problem = tool.parse('{"nodes": [], "connections": ' + deep + "}")
        self.assertTrue(found or problem)

    def test_output_is_escaped(self):
        with tempfile.TemporaryDirectory() as folder:
            nasty = "A\n::error::fake\x1b[31m"
            Path(folder, "a.json").write_text(json.dumps(flow(node("X"), connections={nasty: link("X")})))
            for style in ("text", "github"):
                out = run(folder, "--format", style)[1]
                self.assertNotIn("\x1b", out)
                self.assertFalse(any(line.startswith("::error::fake") for line in out.splitlines()))


class FolderCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def write(self, name, content):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content, indent=2), encoding="utf-8")
        return path


class FileTests(FolderCase):
    def test_exit_codes(self):
        self.write("ok.json", flow(node("A")))
        self.assertEqual(run(self.folder)[0], 0)
        self.write("bad.json", flow(node("A"), node("A", id="2")))
        self.assertEqual(run(self.folder)[0], 1)
        self.assertEqual(run(self.folder, "--ignore", "duplicate-name")[0], 0)
        self.assertEqual(run(self.folder / "nope")[0], 2)

    def test_nothing_to_check(self):
        path = self.write("package.json", {"name": "x"})
        self.write("tsconfig.json", "{ // comment\n}")
        self.assertEqual(run(self.folder)[0], 2)
        self.assertEqual(run(path, "--allow-empty")[0], 0)

    def test_strict(self):
        self.write("a.json", flow(node("A"), pinData={"A": [{}]}))
        self.assertEqual(run(self.folder)[0], 0)
        self.assertEqual(run(self.folder, "--strict")[0], 1)

    def test_text_after_the_workflow(self):
        self.write("a.json", json.dumps(flow(node("A"))) + "\nMy workflow title")
        code, out, _ = run(self.folder)
        self.assertEqual(code, 1)
        self.assertIn("17 extra characters", out)

    def test_other_export_shapes(self):
        self.write("all.json", [flow(node("A")), flow(node("B"), node("B"))])
        self.write("template.json", {"workflow": flow(node("C"), node("C"))})
        self.write("bom.json", "\ufeff" + json.dumps(flow(node("D"), node("D"))))
        report = json.loads(run(self.folder, "--format", "json")[1])
        self.assertEqual((report["checked"], report["with_errors"]), (3, 3))


class SinceTests(FolderCase):
    def setUp(self):
        super().setUp()
        self.git("init", "-q", "-b", "main")
        self.good = flow(node("A", params={"x": 1}), node("Chat", "@n8n/n8n-nodes-langchain.agent", {"m": 1}), node("C"),
                         connections={"A": link("Chat"), "Chat": link("C")})
        self.write("flöw one.json", self.good)
        self.write("old-problem.json", flow(node("A"), node("A", id="2")))
        self.commit()

    def git(self, *args):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        subprocess.run(["git", "-C", str(self.folder), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       check=True, capture_output=True, env=env)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "change")

    def since(self, ref="HEAD"):
        code, out, err = run(self.folder, "--since", ref, "--format", "json")
        self.assertNotEqual(code, 2, err)
        return code, sorted({f["rule"] for found in json.loads(out)["findings"].values() for f in found})

    def test_nothing_changed(self):
        self.assertEqual(self.since(), (0, []))

    def test_old_problems_do_not_block_an_edit(self):
        self.write("old-problem.json", flow(node("A"), node("A", id="2"), node("B")))
        self.assertEqual(self.since(), (0, []))

    def test_damage_that_looks_valid(self):
        self.good["nodes"][1]["type"] = tool.NOOP
        self.good["nodes"][1]["parameters"] = {}
        self.write("flöw one.json", self.good)
        self.assertEqual(self.since(), (1, ["type-lost"]))
        self.good["connections"] = {}
        self.write("flöw one.json", self.good)
        self.assertEqual(self.since(), (1, ["connections-lost", "type-lost"]))

    def test_lost_settings_warn(self):
        self.good["nodes"][0]["parameters"] = {}
        self.write("flöw one.json", self.good)
        self.assertEqual(self.since(), (0, ["settings-lost"]))

    def test_ordinary_edits_pass(self):
        self.good["nodes"][0]["name"] = "Renamed"
        self.good["connections"] = {"Renamed": link("Chat"), "Chat": link("C")}
        self.write("flöw one.json", self.good)
        self.assertEqual(self.since(), (0, []))
        del self.good["nodes"][1]
        self.good["connections"] = {"Renamed": link("C")}
        self.write("flöw one.json", self.good)
        self.assertEqual(self.since(), (0, []))

    def test_moved_file_is_compared_with_its_old_self(self):
        self.git("mv", "flöw one.json", "moved.json")
        self.good["nodes"][1]["type"] = tool.NOOP
        self.write("moved.json", self.good)
        self.assertEqual(self.since(), (1, ["type-lost"]))

    def test_new_file_is_checked_in_full(self):
        self.write("sub/new.json", flow(node("A"), node("A", id="2")))
        self.assertEqual(self.since(), (1, ["duplicate-name"]))

    def test_work_merged_since_is_not_blamed_on_this_branch(self):
        self.git("checkout", "-qb", "feature")
        self.write("mine.json", flow(node("A")))
        self.commit()
        self.git("checkout", "-q", "main")
        self.write("old-problem.json", flow(node("A")))
        self.commit()
        self.git("checkout", "-q", "feature")
        self.assertEqual(self.since("main"), (0, []))

    def test_a_workflow_that_stops_being_one(self):
        for change in ({"nodes": None}, {"nodes": {}}, {"connections": ...}):
            with self.subTest(change=change):
                broken = {k: v for k, v in {**self.good, **change}.items() if v is not ...}
                self.write("flöw one.json", broken)
                self.assertEqual(self.since(), (1, ["malformed"]))

    def test_one_workflow_in_a_list_stops_being_one(self):
        self.write("list.json", [self.good, self.good])
        self.commit()
        self.write("list.json", [self.good, {**self.good, "nodes": None}])
        self.assertEqual(self.since(), (1, ["malformed"]))
        self.write("list.json", [self.good])  # Taking one out on purpose is fine.
        self.assertEqual(self.since(), (0, []))

    def test_other_json_is_still_ignored(self):
        self.write("config.json", {"nodes": None})
        self.commit()
        self.write("config.json", {"nodes": {}})
        self.assertEqual(self.since(), (0, []))

    def test_enabling_a_broken_node_is_an_error(self):
        code = node("Code", type="n8n-nodes-base.code", parameters={"jsCode": "return $('Missing').all();"}, disabled=True)
        self.write("off.json", flow(code))
        self.commit()
        self.write("off.json", flow({**code, "disabled": False}))
        self.assertEqual(self.since(), (1, ["missing-reference"]))
        self.commit()
        self.write("off.json", flow(code))  # Turning it off again is not a new problem.
        self.assertEqual(self.since(), (0, []))

    def test_bad_commit(self):
        for ref in ("nope", "--output=x"):
            self.assertEqual(run(self.folder, f"--since={ref}")[0], 2)


if __name__ == "__main__":
    unittest.main()
