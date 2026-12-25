"""Check this tool's verdicts against n8n itself.

    npm install n8n && python tests/compare_with_n8n.py node_modules/.bin/n8n

Each case is imported into a throwaway n8n and run. The expected columns are what n8n does and what the
checker says. Nothing here needs an account or makes a network request.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from n8n_workflow_check import check  # noqa: E402


def node(name, kind, params=None, version=1, **extra):
    return {"id": f"id-{name}", "name": name, "type": f"n8n-nodes-base.{kind}", "typeVersion": version,
            "position": [0, 0], "parameters": params or {}, **extra}


def value(name, text, **extra):
    fields = {"assignments": [{"id": "1", "name": "out", "value": text, "type": "string"}]}
    return node(name, "set", {"assignments": fields, "options": {}}, 3.4, **extra)


def code(name, script):
    return node(name, "code", {"jsCode": script}, 2)


def link(*names):
    return {"main": [[{"node": n, "type": "main", "index": 0} for n in names]]}


REFUSED = "refuses to import"
START, A = node("Start", "manualTrigger"), value("A", "hello")
CHAIN = {"Start": link("A"), "A": link("B")}


def b(last, *more):
    return [START, A, last, *more], CHAIN


# name: (nodes, connections), what n8n does, what the checker says
# Where n8n 1 and 2 differ, both are listed. n8n 2 checks the structure when it imports; n8n 1 did not.
CASES = {
    "read an earlier node": (b(value("B", "={{ $('A').item.json.out }}")), "runs", "clean"),
    "read a missing node": (b(value("B", "={{ $('Gone').item.json.out }}")), "fails", "error"),
    "read a missing node, old style": (b(value("B", '={{ $node["Gone"].json.out }}')), "fails", "error"),
    "read a missing node in code": (b(code("B", "return [{json: $('Gone').first().json}]")), "fails", "error"),
    "isExecuted does not guard it": (b(value("B", "={{ $('Gone').isExecuted ? 1 : 2 }}")), "fails", "error"),
    "?. does not guard it": (b(value("B", '={{ $node["Gone"]?.json || 1 }}')), "fails", "error"),
    "inside a template literal": (b(value("B", "={{ `x ${ $('Gone').item.json.out }` }}")), "fails", "error"),
    "html field without =": (b(node("B", "html", {"operation": "generateHtmlTemplate", "html": "{{ $('Gone').item }}"}, 1.2)), "fails", "error"),
    "try guards it": (b(code("B", "try { $('Gone').first() } catch (e) {} return [{json: {}}]")), "runs", "warning"),
    "disabled node": (b(value("B", "={{ $('Gone').item }}", disabled=True)), "runs", "warning"),
    "unconnected node": (b(value("B", "x"), value("Spare", "={{ $('Gone').item }}")), "runs", "warning"),
    "only in a comment": (b(code("B", "// $('Gone')\nreturn [{json: {}}]")), "runs", "clean"),
    "only in quoted text": (b(code("B", "return [{json: {t: \"{{ $('Gone').item }}\"}}]")), "runs", "clean"),
    "script has its own $": (b(code("B", "const f = ($) => $('title'); return [{json: {t: f(x => x)}}]")), "runs", "clean"),
    "plain text": (b(value("B", "{{ $('Gone').item }}")), "runs", "clean"),
    "outside the braces": (b(value("B", "=$('title') {{ 1 + 1 }}")), "runs", "clean"),
    "connection to a missing node": (([START, A], {"Start": link("A"), "A": link("Gone")}), ("fails", REFUSED), "error"),
    "renamed trigger": (([START, A], {"Old start": link("A")}), ("skips A", REFUSED), "error"),
    "leftover connection": (([START, A], {"Start": link("A"), "Ghost": link("A")}), ("runs", REFUSED), "error"),
    "duplicate names": (b(value("A", "second", id="a2"), value("B", "={{ $('A').item.json.out }}")), ("runs the second A only", REFUSED), "error"),
    "duplicate sticky notes": (b(value("B", "x"), node("Note", "stickyNote"), node("Note", "stickyNote", id="n2")), ("runs", REFUSED), "error"),
    "lost node type": (b(node("B", "noOp", {"model": "gpt", "text": "hi"})), "runs", "error"),  # B silently does nothing
}


def observe(output: str) -> str:
    start = output.find("{\n")
    if start < 0:
        return "fails"
    result = json.JSONDecoder().raw_decode(output[start:])[0]["data"]["resultData"]
    if result.get("error"):
        return "fails"
    if "A" not in result["runData"]:
        return "skips A"
    first = result["runData"]["A"][0]["data"]["main"][0][0]["json"].get("out")
    return "runs" if first == "hello" else "runs the second A only"


def main(n8n: str) -> int:
    wrong = 0
    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "N8N_USER_FOLDER": home, "N8N_DIAGNOSTICS_ENABLED": "false", "N8N_LOG_LEVEL": "info",
               "N8N_VERSION_NOTIFICATIONS_ENABLED": "false", "N8N_TEMPLATES_ENABLED": "false"}

        def run(*args):
            return subprocess.run([n8n, *args], env=env, capture_output=True, text=True, timeout=180)

        version = run("--version").stdout.strip()
        print("n8n", version)
        folder = Path(home, "cases")
        folder.mkdir()
        for i, (name, ((nodes, connections), _, _)) in enumerate(CASES.items()):
            workflow = {"id": f"case{i:012d}", "name": name, "active": False, "nodes": nodes,
                        "connections": connections, "settings": {"executionOrder": "v1"}}
            Path(folder, f"{i}.json").write_text(json.dumps(workflow))
        for i, (name, ((nodes, connections), expected, verdict)) in enumerate(CASES.items()):
            imported = run("import:workflow", f"--input={folder / f'{i}.json'}")
            text = imported.stdout + imported.stderr
            if "Successfully imported" in text:
                actual = observe(run("execute", f"--id=case{i:012d}", "--rawOutput").stdout)
            else:
                actual = REFUSED if "invalid" in text else f"unexpected: {text[-300:]}"
            if isinstance(expected, tuple):
                expected = expected[0 if version.startswith("1.") else 1]
            levels = {f["level"] for f in check({"nodes": nodes, "connections": connections})}
            said = "error" if "error" in levels else "warning" if levels else "clean"
            good = (actual, said) == (expected, verdict)
            wrong += not good
            print(f"{'ok  ' if good else 'WRONG'} {name}: n8n {actual}, checker {said}"
                  + ("" if good else f" (expected {expected}, {verdict})"))
    print(f"\n{len(CASES) - wrong} of {len(CASES)} as expected")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "n8n"))
