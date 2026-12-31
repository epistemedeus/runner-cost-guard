"""Offline unit tests and consumer contract replay. Run with python3 -I -S -B."""
from collections import Counter
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from costs import compare
from workflow import expand, parse


def quote(job, **kwargs):
    return compare(None, "jobs:\n  build:\n    " + job.replace("\n", "\n    "),
                   "private", **kwargs)


class Matrix(unittest.TestCase):
    def rows(self, matrix):
        return expand({"strategy": {"matrix": parse(matrix)}})

    def test_originals_only(self):
        # Same pattern as GitHub's documented overwrite and new-row example.
        rows = self.rows("""
        os: [ubuntu-latest, macos-latest]
        db: [one, two]
        include:
          - {flag: normal}
          - {flag: slow, db: one}
          - {os: ubuntu-latest, mode: test}
          - {os: windows-latest}
          - {os: windows-latest, db: one}
        """)
        self.assertEqual(len(rows), 6)
        self.assertEqual([r.get("flag") for r in rows],
                         ["slow", "normal", "slow", "normal", None, None])
        self.assertEqual([r.get("mode") for r in rows],
                         ["test", "test", None, None, None, None])
        self.assertEqual(rows[-2], {"os": "windows-latest"})

    def test_partial_exclusion_then_readd(self):
        rows = self.rows("""
        os: [ubuntu-latest, macos-latest]
        version: [1, 2]
        region: [a, b, c]
        exclude:
          - {os: macos-latest, version: 1}
          - {os: macos-latest, region: a}
        include:
          - {os: macos-latest, version: 1, region: a}
        """)
        self.assertEqual(Counter(r["os"] for r in rows), {"ubuntu-latest": 6, "macos-latest": 3})

    def test_version_as_in_setup_python(self):
        rows = self.rows("""
        os: [macos-latest, windows-latest]
        python: [3.11.17, 3.12.16, 3.13.14]
        exclude:
          - {os: macos-latest, python: '3.11.17'}
          - {os: windows-latest, python: '3.12.16'}
        """)
        self.assertEqual(len(rows), 4)
        self.assertNotIn({"os": "macos-latest", "python": "3.11.17"}, rows)

    def test_include_only_with_timeouts(self):
        q = quote("""strategy:
  matrix:
    include:
      - {host: macos-latest, cap: 1}
      - {host: ubuntu-latest, cap: 1}
      - {host: macos-latest, cap: 2}
runs-on: ${{ matrix.host }}
timeout-minutes: ${{ matrix.cap }}""")
        self.assertEqual(q["timeout"]["head_usd"], "0.192")
        self.assertEqual(q["rows"][0]["head"]["effective_timeout_counts"], {"1": 1, "2": 1})

    def test_mixed_partial(self):
        q = quote("""strategy:
  matrix:
    os: [ubuntu-latest, mystery, self-hosted]
runs-on: ${{ matrix.os }}""")
        self.assertIsNone(q["timeout"])
        self.assertIn("1 of 3 legs", q["unresolved"][0])
        self.assertEqual(len(q["rows"]), 2)
        self.assertTrue(all(r["delta_usd"] is None for r in q["rows"]))

    def test_limits(self):
        self.assertEqual(len(self.rows("a: [" + "a," * 256 + "]")), 256)
        for matrix in ("{a: []}", "{a: [" + "a," * 257 + "]}",
                       "{a: [1], exclude: [{a: 1}]}", "{a: [1], exclude: [{b: 1}]}",
                       "{a: [1], include: [2]}", "{a: [ {os: macos-latest} ]}",
                       "{a: [1], exclude: 'dynamic'}", "${{ fromJSON(inputs.jobs) }}"):
            q = quote("runs-on: ubuntu-latest\nstrategy:\n  matrix: " + matrix)
            self.assertEqual(q["status"], "unresolved", matrix)


class Pricing(unittest.TestCase):
    def test_exact_prices(self):
        for label, expected in [
            ("macos-latest", "0.062"), ("ubuntu-latest", "0.006"),
            ("ubuntu-24.04-arm", "0.005"), ("ubuntu-slim", "0.002"),
            ("windows-latest", "0.010"), ("windows-11-arm", "0.010"),
            ("macos-15-large", "0.077"), ("macos-latest-xlarge", "0.102"),
            ("self-hosted", "0.000"), ("[self-hosted, linux, x64]", "0.000")
        ]:
            q = quote(f"runs-on: {label}\ntimeout-minutes: 1")
            self.assertEqual(q["timeout"]["head_usd"], expected, label)

    def test_large_public(self):
        q = compare(None, """jobs:
  free: {runs-on: macos-latest}
  large: {runs-on: macos-latest-large, timeout-minutes: 2}
  xl: {runs-on: macos-26-xlarge, timeout-minutes: 1}
  owned: {runs-on: [self-hosted, ARM64]}
""", "public")
        self.assertEqual(q["timeout"]["head_usd"], "0.256")

    def test_defaults_and_caps(self):
        for label, expected in [("ubuntu-slim", "0.030"), ("ubuntu-latest", "2.160")]:
            for tail in ["", "\ntimeout-minutes: 400"]:
                q = quote(f"runs-on: {label}{tail}")
                self.assertEqual(q["timeout"]["head_usd"], expected)
        q = quote("runs-on: ubuntu-latest\nsteps:\n  - timeout-minutes: 2\n    run: echo")
        self.assertEqual(q["timeout"]["head_usd"], "2.160")

    def test_timeout_diff_and_rounding(self):
        a = "jobs: {test: {runs-on: macos-latest, timeout-minutes: 5}}"
        b = a.replace("5", "10")
        q = compare(a, b, "private", seconds=61, runs=50)
        self.assertEqual(q["timeout"]["delta_usd"], "0.310")
        self.assertEqual(q["duration"]["head_usd"], "0.124")
        self.assertEqual(q["duration"]["delta_usd"], "0.000")
        self.assertEqual(compare(b, a, "private")["timeout"]["delta_usd"], "-0.310")
        self.assertEqual(compare(a, b, "private", seconds=601)["duration"], q["timeout"] | {
            "monthly_delta_usd": None})

    def test_conditional_and_skipped(self):
        q = compare(None, """jobs:
  build:
    if: github.ref == 'refs/heads/main'
    runs-on: macos-latest
    timeout-minutes: 2
  skip:
    if: ${{ false }}
    runs-on: unknown
  unit:
    needs: build
    runs-on: ubuntu-latest
    timeout-minutes: 1
""", "private")
        self.assertEqual(q["timeout"]["head_usd"], "0.130")
        self.assertEqual(q["skipped"]["head"], ["skip"])
        self.assertEqual([r["head"]["condition"] for r in q["rows"]], ["conditional", "needs"])

    def test_gate_reenabled(self):
        base = """jobs:
  test:
    needs: [gate]
    runs-on: macOS-latest
    timeout-minutes: 15
    strategy: {matrix: {v: [1, 2]}}
  gate:
    if: false
    runs-on: ubuntu-latest
    timeout-minutes: 1
"""
        q = compare(base, base.replace("false", "true"), "private", limit=1000)
        self.assertEqual(q["status"], "over")
        self.assertEqual(q["timeout"]["delta_usd"], "1.866")
        self.assertEqual(q["changes"], ["gate if (head L8)  changed"])
        self.assertEqual(q["skipped"]["base"], ["test", "gate"])

    def test_skip_chain_and_override(self):
        q = compare(None, """jobs:
  test:
    if: ${{ success() }}
    needs: build
    strategy:
      matrix: ${{ fromJSON(inputs.matrix) }}
    runs-on: unknown
  build: {needs: [prep, gate], runs-on: ubuntu-latest}
  prep: {runs-on: ubuntu-slim, timeout-minutes: 1}
  gate:
    if: ${{ false }}
    runs-on: unknown
  cleanup:
    if: always()
    needs: test
    runs-on: macOS-latest-large
    timeout-minutes: 2
""", "public")
        self.assertEqual(q["skipped"]["head"], ["test", "build", "gate"])
        self.assertEqual(q["timeout"]["head_usd"], "0.154")

    def test_unresolved(self):
        for job in ("uses: ./.github/workflows/test.yml", "runs-on: macos-unknown",
                    "runs-on: [ubuntu-latest, linux]", "runs-on: {group: farm}",
                    "runs-on: ${{ needs.a.outputs.os }}", "runs-on: ${{ matrix.missing }}",
                    "runs-on: macos-${{ inputs.version }}", "runs-on: ubuntu-16-core",
                    "runs-on: ubuntu-latest\ntimeout-minutes: ${{ inputs.timeout }}",
                    "runs-on: windows-latest\ntimeout-minutes: 0", "runs-on: []",
                    "runs-on: macos-latest\ntimeout-minutes: 1.5"):
            self.assertIsNone(quote(job)["timeout"], job)

    def test_yaml_is_data(self):
        q = compare(None, """on: push
jobs:
  one:
    runs-on: &host ubuntu-latest
    timeout-minutes: 1
    steps:
      - run: |
          jobs:
            fake:
              runs-on: macos-latest
  two:
    runs-on: *host
    timeout-minutes: 2
""", "private")
        self.assertEqual(q["timeout"]["head_usd"], "0.018")
        self.assertIn("on", parse("on: push"))

    def test_bad_input_suppresses_delta(self):
        for data in ("", "jobs: [", "jobs: {}", "jobs: !custom object",
                     "jobs: &cycle [*cycle]", "jobs: {}\njobs: {}",
                     "jobs: {a: {runs-on: ubuntu-latest, runs-on: other}}",
                     "jobs: {a: {runs-on: ubuntu-latest}}\n---\njobs: {}"):
            q = compare(data, "jobs: {a: {runs-on: macos-latest}}", "private")
            self.assertEqual(q["status"], "unresolved")
            self.assertIsNone(q["timeout"])


class Consumer(unittest.TestCase):
    """Execute the declared Bash step with only its mapped inputs and runner files."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT.parent, prefix="guard test ")
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.ws = self.work / "workspace"
        shutil.copytree(ROOT / "examples", self.ws)
        self.env = {"PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
                    "HOME": str(self.work), "LANG": "C.UTF-8"}
        self.meta = parse((ROOT / "action.yml").read_text())

    def invoke(self, args, env, code):
        p = subprocess.run(args, cwd=self.ws, env=env, capture_output=True,
                           text=True, timeout=10, check=False)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        self.assertEqual(p.stderr, "")
        return p.stdout

    def cli(self, head, code=0, visibility="private", **opts):
        args = [sys.executable, "-I", "-S", "-B", str(ROOT / "guard.py"),
                "--visibility", visibility, "--json", head]
        for name, value in opts.items():
            args.extend(["--" + name, value])
        return json.loads(self.invoke(args, self.env, code))

    def action(self, code, **provided):
        declarations = self.meta["inputs"]
        self.assertLessEqual(provided.keys(), declarations.keys())
        values = {k: provided.get(k, v.get("default", "")) for k, v in declarations.items()}
        self.assertEqual(self.meta["runs"]["using"], "composite")
        step, = self.meta["runs"]["steps"]
        self.assertEqual(step["shell"], "bash")
        output, summary = self.work / "out", self.work / "summary"
        for path in (output, summary):
            path.write_text("")
        env = dict(self.env, GITHUB_ACTION_PATH=str(ROOT), GITHUB_WORKSPACE=str(self.ws),
                   GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary),
                   GITHUB_ACTIONS="true", RUNNER_OS="Linux", CI="true")
        for name, expression in step["env"].items():
            key = re.fullmatch(r"\$\{\{ inputs\.([a-z]+) }}", expression)[1]
            env[name] = values[key]
        script = self.work / "run.sh"
        script.write_text(step["run"] + "\n")
        log = self.invoke(["bash", "--noprofile", "--norc", "-e", "-o", "pipefail",
                           str(script)], env, code)
        self.assertIn(log, summary.read_text())
        fields = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(fields.keys(), self.meta["outputs"].keys())
        for key, spec in self.meta["outputs"].items():
            self.assertEqual(spec["value"], "${{ steps." + step["id"] + ".outputs." + key + " }}")
        return fields, log

    def test_readme_example(self):
        doc = (ROOT / "README.md").read_text()
        code = doc.split("```yaml\n")[1].split("```")[0]
        step = parse(code)["jobs"]["cost"]["steps"][-1]
        self.assertEqual(step["uses"], "epistemedeus/runner-cost-guard@v1.0.0")
        for key, fixture in (("base", "base.yml"), ("head", "proposed.yml")):
            target = self.ws / step["with"][key]
            target.parent.mkdir(parents=True)
            shutil.copyfile(self.ws / fixture, target)
        outputs, log = self.action(1, **step["with"])
        self.assertEqual(outputs["delta_usd"], "1.860")
        self.assertIn("test matrix.os (head L7)  1 -> 2 entries", log)

    def test_timeout_and_condition(self):
        before = """jobs:
  mac:
    runs-on: macos-latest
    timeout-minutes: 5
    if: github.event_name == 'push'
"""
        (self.ws / "before").write_text(before)
        (self.ws / "after").write_text(before.replace(": 5", ": 10"))
        out, log = self.action(1, visibility="private", head="after", base="before",
                               seconds="61", limit="0.309")
        self.assertEqual(out["delta_usd"], "0.310")
        self.assertIn("mac timeout-minutes (head L4)  5m -> 10m", log)
        self.assertIn("may skip", log)
        self.assertIn("changes the scenario by $0.062/run", log)
        self.assertIn("$0.124 -> $0.124", log)

    def test_passing_timeout_with_higher_duration_cost(self):
        for name, label, minutes in [("old", "ubuntu-latest", 120), ("new", "macos-latest", 5)]:
            (self.ws / name).write_text(
                f"jobs: {{lint: {{runs-on: {label}, timeout-minutes: {minutes}}}}}")
        out, log = self.action(0, visibility="private", base="old", head="new",
                               limit="0", seconds="61")
        self.assertEqual(out["delta_usd"], "-0.410")
        self.assertIn("+$0.112/run", log)
        self.assertIn("The duration increase exceeds this amount.", log)

    def test_no_workflow_execution_or_expression_echo(self):
        (self.ws / "example.yml").write_text("""jobs:
  build:
    runs-on: ${{ vars.INTERNAL_POOL }}
    steps:
      - run: echo test > unexpected.txt
""")
        out, log = self.action(2, visibility="private", head="example.yml")
        self.assertEqual(out["status"], "unresolved")
        self.assertNotIn("INTERNAL_POOL", log)
        self.assertFalse((self.ws / "unexpected.txt").exists())

    def test_return_of_mac_and_linux(self):
        # Three 15-minute legs compared to a Windows-only baseline.
        template = """jobs:
  test:
    runs-on: ${{ matrix.os }}
    timeout-minutes: 15
    strategy:
      matrix:
        os: [windows-latest]
"""
        (self.ws / "old").write_text(template)
        (self.ws / "new").write_text(template.replace(
            "[windows-latest]", "[ubuntu-latest, macos-latest, windows-latest]"))
        for vis, expected in (("private", "1.020"), ("public", "0.000")):
            out, log = self.action(0, visibility=vis, head="new", base="old")
            self.assertEqual(out["delta_usd"], expected)
            if vis == "private":
                self.assertIn("+$0.930  test / macos-latest", log)
                self.assertIn("+$0.090  test / ubuntu-latest", log)

    def test_merge_decision(self):
        common = dict(base="base.yml", runs="100", seconds="301", limit="1.000")
        for head, code, delta, status in (("proposed.yml", 1, "1.860", "over"),
                                          ("smoke.yml", 0, "0.930", "ok")):
            cli = self.cli(head, code, **common)
            outputs, log = self.action(code, head=head, visibility="private", **common)
            self.assertEqual(cli["timeout"]["delta_usd"], delta)
            self.assertEqual(outputs, {"status": status, **cli["timeout"]})
            self.assertIn("test / macos-latest", log)
            self.assertIn("301s per leg", log)
            if code:
                self.assertEqual(outputs["monthly_delta_usd"], "186.000")
                self.assertEqual(cli["duration"]["delta_usd"], "0.744")
                self.assertIn("One fewer", log)

    def test_no_hosted_charge(self):
        for head, vis in (("self-hosted.yml", "private"), ("proposed.yml", "public")):
            cli = self.cli(head, visibility=vis, limit="0")
            outputs, log = self.action(0, head=head, visibility=vis, limit="0")
            self.assertEqual(cli["timeout"]["head_usd"], "0.000")
            self.assertEqual(outputs["delta_usd"], "0.000")
            self.assertIn("self-hosted" if vis == "private" else "public standard", log)

    def test_unknown(self):
        self.assertIsNone(self.cli("unknown.yml", 2)["timeout"])
        outputs, log = self.action(2, head="unknown.yml", visibility="private")
        self.assertEqual(outputs["status"], "unresolved")
        self.assertEqual(outputs["delta_usd"], "")
        self.assertIn("unknown or ambiguous", log)

    def test_precision_boundary(self):
        (self.ws / "one.yml").write_text("jobs: {t: {runs-on: ubuntu-latest, timeout-minutes: 1}}")
        for limit, code in (("0.006", 0), ("0.005", 1)):
            self.assertEqual(self.cli("one.yml", code, limit=limit)["timeout"]["delta_usd"], "0.006")
            outputs, _ = self.action(code, head="one.yml", visibility="private", limit=limit)
            self.assertEqual(outputs["delta_usd"], "0.006")

    def test_input_handling(self):
        (self.ws / "link").symlink_to(self.ws / "base.yml")
        (self.ws / "big").write_bytes(b"a" * 262145)
        for head in ("../run.sh", "link", "big", "missing", "name with $(echo test)"):
            fields, log = self.action(2, head=head, visibility="private")
            self.assertEqual(fields["head_usd"], "")
            self.assertNotIn(head + "\n", log)
        self.action(2, head="base.yml")
        self.action(2, head="base.yml", visibility="private", limit="NaN")
        self.cli("base.yml", 2, runs="-1")
        self.cli("base.yml", 2, limit="0.0001")


if __name__ == "__main__":
    unittest.main(verbosity=2)
