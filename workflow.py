"""Read one bounded YAML document as data and expand literal Actions matrices."""
import itertools
import math
import re
from decimal import Decimal

from vendor.pyyaml import events as ev
from vendor.pyyaml.error import YAMLError
from vendor.pyyaml.parser import Parser
from vendor.pyyaml.reader import Reader
from vendor.pyyaml.scanner import Scanner


class Problem(ValueError):
    """Only fixed explanations and line numbers are safe to display."""


class Plain(str):
    """Preserve style so an unquoted number differs from a version string."""


class Mapping(dict):
    def __init__(self):
        super().__init__()
        self.lines = {}


class Document(Reader, Scanner, Parser):
    # Consume syntax events only. Never load constructors, tags or objects.
    def __init__(self, text):
        Reader.__init__(self, text)
        Scanner.__init__(self)
        Parser.__init__(self)
        self.anchors = {}
        self.remaining = 20000

    def node(self, depth=0):
        self.remaining -= 1
        if depth > 48 or self.remaining < 0:
            raise Problem("YAML nesting or node limit exceeded")
        e = self.get_event()
        line = e.start_mark.line + 1
        if isinstance(e, ev.AliasEvent):
            if e.anchor not in self.anchors:
                raise Problem(f"unknown or recursive alias at line {line}")
            return self.anchors[e.anchor]  # shared, read-only, never deep copied
        if e.tag or (e.anchor and e.anchor in self.anchors):
            raise Problem(f"unsupported tag or duplicate anchor at line {line}")
        if isinstance(e, ev.ScalarEvent):
            value = e.value if e.style else Plain(e.value)
        elif isinstance(e, ev.SequenceStartEvent):
            value = []
            while not self.check_event(ev.SequenceEndEvent):
                value.append(self.node(depth + 1))
            self.get_event()
        elif isinstance(e, ev.MappingStartEvent):
            value = Mapping()
            seen = set()
            while not self.check_event(ev.MappingEndEvent):
                n = self.peek_event().start_mark.line + 1
                key = self.node(depth + 1)
                if (not isinstance(key, str) or not key or key == "<<"
                        or key.casefold() in seen):
                    raise Problem(f"duplicate or unsupported key at line {n}")
                seen.add(key.casefold())
                value.lines[key] = n
                value[key] = self.node(depth + 1)
            self.get_event()
        else:
            raise Problem(f"expected YAML value at line {line}")
        if e.anchor:
            if e.anchor in self.anchors:
                raise Problem(f"duplicate anchor at line {line}")
            self.anchors[e.anchor] = value
        return value


def parse(text):
    try:
        data = Document(text)
        data.get_event()
        if not data.check_event(ev.DocumentStartEvent):
            raise Problem("empty YAML file")
        data.get_event()
        result = data.node()
        data.get_event()
        if not data.check_event(ev.StreamEndEvent):
            raise Problem("expected a single YAML document")
        return result
    except (YAMLError, UnicodeError, OverflowError, RecursionError, IndexError) as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise Problem("invalid YAML" + where) from None


IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,99}")
REFERENCE = re.compile(r"\$\{\{\s*matrix\.([A-Za-z_][A-Za-z0-9_-]*)\s*}}", re.I)


def literal(value):
    if not isinstance(value, str) or not value or len(value) > 256 or "${{" in value:
        raise Problem("dynamic, empty or complex matrix value")
    if isinstance(value, Plain):
        if value.lower() in ("null", "~", ".nan", ".inf", "-.inf", "+.inf"):
            raise Problem("ambiguous matrix literal")
        if value.lower() in ("true", "false"):
            return value.lower() == "true"
        if re.fullmatch(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?", value):
            if len(value) > 15:
                raise Problem("ambiguous matrix number")
            return Decimal(value)
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,}", value):
            return str(value)  # e.g. unquoted 3.12.16 is a string
        if re.fullmatch(r"[-+.]?[0-9][0-9eE+._-]*|0[xo][0-9a-fA-F]+", value):
            raise Problem("quote numeric versions in matrix")
    return str(value)


def matches(row, patch):
    return all(type(row[k]) is type(v) and row[k] == v for k, v in patch.items())


def expand(job):
    strategy = job.get("strategy", {})
    if not isinstance(strategy, dict):
        raise Problem("dynamic strategy")
    if any(k.lower() == "matrix" and k != "matrix" for k in strategy):
        raise Problem("use a lowercase matrix key")
    if "matrix" not in strategy:
        return [{}]
    matrix = strategy["matrix"]
    if not isinstance(matrix, dict) or not matrix or len(matrix) > 34:
        raise Problem("dynamic, empty or oversized matrix")
    axes = {}
    for key, values in matrix.items():
        if key in ("include", "exclude"):
            continue
        if (not IDENT.fullmatch(key) or key.lower() in ("include", "exclude")
                or not isinstance(values, list) or not 1 <= len(values) <= 256):
            raise Problem("unsupported matrix axis or size")
        axes[key] = [literal(v) for v in values]
    if math.prod(map(len, axes.values())) > 256:
        raise Problem("matrix exceeds 256 combinations before exclusions")

    def entries(name):
        entries = matrix.get(name, [])
        if not isinstance(entries, list) or len(entries) > 256:
            raise Problem("dynamic or oversized matrix " + name)
        for item in entries:
            if (not isinstance(item, dict) or not 1 <= len(item) <= 32
                    or not all(IDENT.fullmatch(k) for k in item)):
                raise Problem("unsupported matrix " + name)
            yield {k: literal(v) for k, v in item.items()}

    rows = [dict(zip(axes, v)) for v in itertools.product(*axes.values())] if axes else []
    for exclude in entries("exclude"):
        if not exclude.keys() <= axes.keys():
            raise Problem("exclude refers to an unknown axis")
        rows = [r for r in rows if not matches(r, exclude)]

    # Only original axes constrain matches. Earlier overlays may be replaced.
    # New combinations never become targets for subsequent includes.
    extra = []
    fields = set(axes)
    for patch in entries("include"):
        fields.update(patch)
        if len(fields) > 64 or len({k.casefold() for k in fields}) != len(fields):
            raise Problem("too many or ambiguous matrix keys")
        original = {k: v for k, v in patch.items() if k in axes}
        targets = [r for r in rows if matches(r, original)]
        if not targets:
            extra.append(patch)
        for row in targets:
            row.update(patch)
    if not 1 <= len(rows) + len(extra) <= 256:
        raise Problem("empty matrix or more than 256 jobs")
    return rows + extra


def resolve(value, row):
    if isinstance(value, str) and len(value) <= 256 and (ref := REFERENCE.fullmatch(value)):
        return row.get(ref[1])
    return value
