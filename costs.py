"""Gross GitHub-hosted compute scenarios, in integer thousandths of USD."""
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal

from workflow import IDENT, Problem, expand, parse, resolve

# GitHub Docs snapshot in SOURCES.md. Literal allowlist, never prefix matching.
STANDARD = {
    2: "ubuntu-slim",
    5: "ubuntu-22.04-arm ubuntu-24.04-arm ubuntu-26.04-arm",
    6: "ubuntu-latest ubuntu-22.04 ubuntu-24.04 ubuntu-26.04",
    10: ("windows-latest windows-2022 windows-2025 windows-2025-vs2026 "
         "windows-11-arm windows-11-vs2026-arm"),
    62: "macos-latest macos-15 macos-26 macos-15-intel macos-26-intel xcode-27",
}
LARGER = {
    77: "macos-latest-large macos-15-large macos-26-large",
    102: "macos-latest-xlarge macos-15-xlarge macos-26-xlarge xcode-27-xlarge",
}
RATES = {label: (kind, rate) for kind, table in
         (("standard", STANDARD), ("larger", LARGER))
         for rate, labels in table.items() for label in labels.split()}
RATES["self-hosted"] = ("self-hosted", 0)


def runner(spec, row):
    if isinstance(spec, dict):
        if spec.keys() != {"labels"}:
            raise Problem("runner group or unsupported selector")
        spec = spec["labels"]
    labels = spec if isinstance(spec, list) else [spec]
    if not 1 <= len(labels) <= 32:
        raise Problem("empty or oversized runs-on")
    values = [resolve(label, row) for label in labels]
    if any(not isinstance(s, str) or len(s) > 128 or "${{" in s for s in values):
        raise Problem("dynamic or missing runs-on")
    # Normalize only resolved runner labels, never literal matrix data.
    values = [s.lower() if s.isascii() else s for s in values]
    if "self-hosted" in values:
        return "self-hosted"
    if len(values) != 1 or values[0] not in RATES:
        raise Problem("unknown or ambiguous runs-on")
    return str(values[0])


@dataclass
class Group:
    line: int
    condition: str
    kind: str
    rate: int
    default: bool
    count: int = 0
    gross: int = 0
    timed: int = 0
    minutes: Counter = field(default_factory=Counter)

    def add(self, job, row, label, seconds):
        if self.kind != "self-hosted":
            raw = resolve(job.get("timeout-minutes", "360"), row)
            if not isinstance(raw, (str, Decimal)) or not re.fullmatch("[1-9][0-9]{0,8}", str(raw)):
                raise Problem("dynamic or invalid timeout-minutes")
            cap = 15 if label == "ubuntu-slim" else 360
            t = min(int(raw), cap)
            self.minutes[t] += 1
            self.gross += t * self.rate
            if seconds:
                self.timed += min(t, (seconds + 59) // 60) * self.rate
        self.count += 1


def condition(job):
    if "if" in job:
        expr = job["if"]
        if not isinstance(expr, str):
            raise Problem("unsupported job condition")
        if re.fullmatch(r"\s*(?:false|\$\{\{\s*false\s*}})\s*", expr, re.I):
            return "skipped"
        return "conditional"
    return "needs" if "needs" in job else "modeled"


def skipped_jobs(jobs):
    """Propagate known skips through the default success check, in any order."""
    blocked = set()
    dependents = {}
    for name, job in jobs.items():
        if not isinstance(job, dict) or not isinstance(job.get("if", ""), str):
            continue  # analyze reports invalid jobs
        if condition(job) == "skipped":
            blocked.add(name.lower())
            continue
        # A status function can override the default check, e.g. always().
        # Leave such expressions contingent instead of evaluating them.
        expr = job.get("if", "").strip()
        if expr.startswith("${{") and expr.endswith("}}"):
            expr = expr[3:-2].strip()
        if (re.search(r"\b(always|cancelled|failure|success)\s*\(", expr, re.I)
                and not re.fullmatch(r"success\s*\(\s*\)", expr, re.I)):
            continue
        needs = job.get("needs", [])
        for parent in needs if isinstance(needs, list) else [needs]:
            if isinstance(parent, str):
                dependents.setdefault(parent.lower(), set()).add(name.lower())
    pending = list(blocked)
    while pending:
        for child in dependents.get(pending.pop(), ()):
            if child not in blocked:
                blocked.add(child)
                pending.append(child)
    return blocked


def analyze(text, visibility, seconds=None):
    root = parse(text)
    jobs = root.get("jobs") if isinstance(root, dict) else None
    if not isinstance(jobs, dict) or not 1 <= len(jobs) <= 256:
        raise Problem("expected 1 to 256 jobs")
    groups, issues, skipped, controls = {}, [], [], {}
    blocked = skipped_jobs(jobs)
    total = 0
    cache = {}
    for name, job in jobs.items():
        line = jobs.lines[name]
        if not IDENT.fullmatch(name) or not isinstance(job, dict):
            raise Problem(f"invalid job ID or mapping at line {line}")
        try:
            if any(k.lower() in ("if", "needs", "strategy", "timeout-minutes",
                                 "uses", "runs-on") and not k.islower() for k in job):
                raise Problem("use lowercase job keys")
            state = condition(job)
            if name.lower() in blocked:
                skipped.append(name)
                controls.update(control_points(name, job))
                continue
            if "uses" in job:
                raise Problem("reusable workflow")
            strategy = job.get("strategy")
            key = id(strategy)
            if key not in cache:
                try:
                    cache[key] = expand(job)
                except Problem as exc:
                    cache[key] = str(exc)
            rows = cache[key]
            if isinstance(rows, str):
                raise Problem(rows)
            total += len(rows)
        except Problem as exc:
            issues.append(f"{name} L{line} - {exc}")
            continue
        if total > 2048:
            raise Problem("workflow exceeds 2048 legs")
        errors = Counter()
        for row in rows:
            try:
                label = runner(job.get("runs-on"), row)
                key = (str(name), label)
                kind, rate = RATES[label]
                if kind == "standard" and visibility == "public":
                    kind, rate = "public standard", 0
                group = groups.get(key) or Group(
                    line, state, kind, rate, "timeout-minutes" not in job)
                group.add(job, row, label, seconds)
                groups[key] = group
            except Problem as exc:
                errors[str(exc)] += 1
        for reason, n in errors.items():
            issues.append(f"{name} L{line} - {reason} ({n} of {len(rows)} legs)")
        if not errors:
            controls.update(control_points(name, job))
    return groups, issues, skipped, controls


def control_points(name, job):
    """Keep line numbers and inputs locally. Only expose dimensions or fixed descriptions."""
    points = {}
    for key in ("if", "needs", "timeout-minutes", "runs-on"):
        if key in job:
            value = job[key]
            caption = "set"
            if key == "timeout-minutes":
                if not isinstance(value, str):
                    continue
                if re.fullmatch(r"[1-9][0-9]{0,8}", value):
                    caption = str(value) + "m"
            points[name, key] = (job.lines[key], caption, value)
    # A skipped job can have a dynamic matrix. Do not expand it for the diff.
    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
    if not isinstance(matrix, dict):
        return points
    for key, values in matrix.items():
        if not IDENT.fullmatch(key) or not isinstance(values, list):
            continue
        points[name, "matrix." + key] = (matrix.lines[key], str(len(values)), values)
    return points


def edits(old, new):
    result = []
    for job, field in sorted(old.keys() | new.keys()):
        a, b = old.get((job, field)), new.get((job, field))
        if a and b and a[2] == b[2]:
            continue
        side, line = ("head", b[0]) if b else ("base", a[0])
        if not a or not b:
            detail = "added" if b else "removed"
        elif a[1] != b[1]:
            detail = f"{a[1]} -> {b[1]}"
            if field.startswith("matrix."):
                detail += " entries"
        else:
            detail = "changed"
        result.append(f"{job} {field} ({side} L{line})  {detail}")
    return result


def usd(amount):
    if amount is None:
        return None
    sign = "-" if amount < 0 else ""
    return f"{sign}{abs(amount) // 1000}.{abs(amount) % 1000:03d}"


def describe(g):
    if not g:
        return None
    return dict(line=g.line, condition=g.condition, kind=g.kind, legs=g.count,
                effective_timeout_counts={str(k): v for k, v in sorted(g.minutes.items())},
                default_timeout=g.default, usd_per_minute=usd(g.rate),
                gross_usd=usd(g.gross))


def compare(base, head, visibility, runs=None, seconds=None, limit=None):
    old, new, issues, skipped = {}, {}, [], {}
    points = {}
    for side, text in (("base", base), ("head", head)):
        if text is None:
            continue
        try:
            groups, problems, skipped[side], points[side] = analyze(text, visibility, seconds)
            (old if side == "base" else new).update(groups)
            issues.extend(f"{side} {p}" for p in problems)
        except Problem as exc:
            issues.append(f"{side} {exc}")

    def totals(field):
        a, b = [sum(getattr(g, field) for g in table.values()) for table in (old, new)]
        return dict(base_usd=usd(a), head_usd=usd(b), delta_usd=usd(b - a),
                    monthly_delta_usd=usd((b - a) * runs) if runs else None)

    gross = None if issues else totals("gross")
    conditional = None
    if not issues and any(g.condition != "modeled" for table in (old, new) for g in table.values()):
        conditional = {side: usd(sum(g.gross for g in table.values() if g.condition != "modeled"))
                       for side, table in (("base_usd", old), ("head_usd", new))}
    rows = []
    for job, label in sorted(old.keys() | new.keys()):
        before, after = old.get((job, label)), new.get((job, label))
        diff = (after.gross if after else 0) - (before.gross if before else 0)
        rows.append(dict(job=job, runner=label, base=describe(before), head=describe(after),
                         delta_usd=None if issues else usd(diff)))
    status = "unresolved" if issues else "ok"
    if not issues and limit is not None:
        change = sum(g.gross for g in new.values()) - sum(g.gross for g in old.values())
        if change > limit:
            status = "over"
    changes = [] if issues or base is None else edits(points["base"], points["head"])
    return dict(visibility=visibility, status=status, runs_per_month=runs, changes=changes,
                limit_usd=usd(limit), timeout=gross, seconds_per_leg=seconds,
                duration=totals("timed") if seconds and not issues else None,
                conditional_timeout=conditional, rows=rows, skipped=skipped, unresolved=issues)
