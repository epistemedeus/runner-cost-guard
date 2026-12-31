"""Runner Cost Guard CLI and composite action entry point."""
import argparse
import json
import os
from pathlib import Path
import re
import sys

# Run with -I -S -B so the checkout being analyzed cannot supply modules.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from costs import compare, usd
from workflow import Problem


def read_file(name, action):
    path = Path(name)
    if action:
        if path.is_absolute() or ".." in path.parts or len(path.parts) > 64:
            raise Problem("use a relative path inside the workspace")
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise Problem("symlinks are unsupported")
    if not path.is_file():
        raise Problem("expected a regular file")
    with path.open("rb") as stream:
        raw = stream.read(262145)
    if len(raw) > 262144:
        raise Problem("file exceeds 256 KiB")
    return raw.decode("utf-8-sig")


def inputs(action):
    if action:
        return {k: os.environ.get("RCG_" + k.upper(), "") for k in
                ("head", "base", "visibility", "runs", "seconds", "limit")}
    parser = argparse.ArgumentParser(description=(
        "Compare gross GitHub-hosted compute at job timeouts, before allowances."))
    parser.add_argument("head", help="proposed workflow YAML file")
    parser.add_argument("--base", default="", help="previous YAML, omitted means new workflow")
    parser.add_argument("--visibility", required=True, choices=["private", "public"])
    parser.add_argument("--limit", default="", help="maximum gross increase per run in USD")
    parser.add_argument("--runs", default="", help="assumed workflow runs per month")
    parser.add_argument("--seconds", default="", help="also model this runtime per leg")
    parser.add_argument("--json", action="store_true")
    return vars(parser.parse_args())


def positive(value):
    if not value:
        return None
    if not re.fullmatch("[1-9][0-9]{0,6}", value):
        raise Problem("runs and seconds must be positive integers up to 9999999")
    return int(value)


def budget(value):
    if not value:
        return None
    if not re.fullmatch(r"[0-9]{1,9}(\.[0-9]{1,3})?", value):
        raise Problem("limit must be nonnegative USD with up to three decimal places")
    dollars, _, fraction = value.partition(".")
    return int(dollars) * 1000 + int(fraction.ljust(3, "0"))


def calculate(options, action):
    if options["visibility"] not in ("private", "public"):
        raise Problem("set visibility to private or public")
    files = {}
    for key in ("head", "base"):
        if key == "base" and not options[key]:
            files[key] = None
            continue
        try:
            files[key] = read_file(options[key], action)
        except Problem as exc:
            raise Problem(f"{key} - {exc}") from None
        except (OSError, ValueError, UnicodeError):
            raise Problem(f"{key} - cannot read UTF-8 workflow") from None
    return compare(**files, visibility=options["visibility"],
                   runs=positive(options["runs"]), seconds=positive(options["seconds"]),
                   limit=budget(options["limit"]))


def signed(amount):
    if amount.startswith("-"):
        return "-$" + amount[1:]
    return ("+" if amount != "0.000" else "") + "$" + amount


def shape(group):
    if not group:
        return "0"
    parts = [f"{count} x {minutes}m" for minutes, count in
             group["effective_timeout_counts"].items()]
    desc = " + ".join(parts) if parts else str(group["legs"])
    if parts and group["default_timeout"]:
        desc += " default"
    if group["condition"] != "modeled":
        desc += " " + group["condition"]
    return desc


def report(result):
    lines = [f"Runner Cost Guard | {result['visibility']} | {result['status'].upper()}",
             "Gross hosted compute before allowances. Assumes all modeled legs run."]
    if not result["timeout"]:
        lines.append("No total or delta. Resolve these inputs first.")
        lines.extend("  " + issue for issue in result["unresolved"])
    for field, scenario in (("timeout", "At timeouts"),
                            ("duration", f"At {result['seconds_per_leg']}s per leg")):
        total = result[field]
        if total:
            lines.append(f"{scenario}  ${total['base_usd']} -> ${total['head_usd']}  "
                         f"({signed(total['delta_usd'])}/run)")
            if result["runs_per_month"]:
                lines.append(f"  {result['runs_per_month']} runs/month  "
                             + signed(total["monthly_delta_usd"]) + "/month")
    if part := result["conditional_timeout"]:
        lines.append(f"Included at timeouts from jobs with if or needs  "
                     f"${part['base_usd']} -> ${part['head_usd']}  (may skip)")
    if result["limit_usd"] is not None:
        lines.append("Timeout increase limit  $" + result["limit_usd"] + "/run")
        if (result["status"] == "ok" and result["duration"]
                and int(result["duration"]["delta_usd"].replace(".", ""))
                > int(result["limit_usd"].replace(".", ""))):
            lines.append("The duration increase exceeds this amount. Only the timeout change is gated.")
    for side, names in result["skipped"].items():
        if names:
            lines.append(f"Skipped ({side})  " + ", ".join(names))

    def order(row):
        return -int((row["delta_usd"] or "0").replace(".", ""))

    for row in sorted(result["rows"], key=order):
        old, new = row["base"], row["head"]
        group = new or old
        ref = ("head" if new else "base") + f" L{group['line']}"
        delta = signed(row["delta_usd"]) if result["timeout"] else "partial"
        lines.append(f"{delta}  {row['job']} / {row['runner']} ({ref})  "
                     f"{shape(old)} -> {shape(new)}  "
                     f"{group['kind']} ${group['usd_per_minute']}/min")
    if result["changes"]:
        lines.append("Changed inputs")
        lines.extend("  " + change for change in result["changes"][:10])
        if len(result["changes"]) > 10:
            lines.append("  More changes in CLI JSON.")
    if result["timeout"]:
        for row in sorted(result["rows"], key=order):
            g = row["head"]
            if not g or order(row) >= 0 or len(g["effective_timeout_counts"]) != 1:
                continue
            if row["base"] and row["base"]["legs"] == g["legs"]:
                per_minute = int(g["usd_per_minute"].replace(".", "")) * g["legs"]
                lines.append(f"Each timeout minute across {row['job']} / {row['runner']} "
                             f"changes the scenario by ${usd(per_minute)}/run within runner limits.")
                break
            if g["legs"] > 1:
                leg = int(g["gross_usd"].replace(".", "")) // g["legs"]
                lines.append(f"One fewer {row['job']} / {row['runner']} leg lowers "
                             f"the timeout scenario by ${usd(leg)}/run.")
                break
    lines.append("Actual charges depend on execution and plan. Self-hosted infrastructure excluded.")
    return "\n".join(lines)


def publish(result, message):
    total = result.get("timeout") or {}
    fields = {"status": result["status"], "base_usd": total.get("base_usd"),
              "head_usd": total.get("head_usd"), "delta_usd": total.get("delta_usd"),
              "monthly_delta_usd": total.get("monthly_delta_usd")}
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        for name, value in fields.items():
            print(f"{name}={value or ''}", file=out)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print("### Runner Cost Guard\n\n```text", message, "```", sep="\n", file=summary)


def main():
    action = sys.argv[1:] == ["--action"]
    options = inputs(action)
    try:
        result = calculate(options, action)
        message = report(result)
    except Problem as exc:
        result = {"status": "unresolved", "timeout": None, "unresolved": [str(exc)]}
        message = f"Runner Cost Guard | UNRESOLVED\n{exc}"
    if action:
        publish(result, message)
    print(json.dumps(result, indent=2) if options.get("json") else message)
    return {"ok": 0, "over": 1, "unresolved": 2}[result["status"]]


if __name__ == "__main__":
    sys.exit(main())
