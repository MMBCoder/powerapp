"""wdl - parser and evaluator for the subset of Workflow Definition Language used by the CDP flows.

Purpose: let tools/validate_flows.py (a) statically check every expression that ships in the
flows (syntax, known functions, references to actions/variables/parameters) and (b) EXECUTE the
critical expressions - ticket generation, ticket validity, HTML encoding, list addressing -
against test vectors.

Fidelity notes
  * if(), and(), or() are evaluated EAGERLY here. Power Automate does not document short-circuit
    evaluation for and()/or(), so the flows must be safe either way; an eager evaluator proves it.
  * convertTimeZone() uses Windows time zone IDs (as Power Automate does), mapped to IANA zones and
    computed with zoneinfo (needs the 'tzdata' package on Windows). Results are cross-checked
    against .NET-computed vectors in PowerAutomate/Expressions/ticket-test-vectors.json.
  * formatDateTime()/convertTimeZone() support the .NET custom format tokens used by the flows.
  * formatNumber() supports zero-placeholder patterns ('000000'): minimum width, never truncates.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

# --------------------------------------------------------------------------- tokenizer / parser

_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>'(?:[^']|'')*')
  | (?P<number>-?\d+(?:\.\d+)?)
  | (?P<ident>[A-Za-z_$][A-Za-z0-9_$]*)
  | (?P<punct>\?\[|\?\.|[()\[\],.])
""", re.VERBOSE)


class WdlSyntaxError(Exception):
    pass


class WdlEvalError(Exception):
    pass


@dataclass
class Node:
    kind: str                     # 'lit', 'call', 'index', 'member'
    value: Any = None             # literal value / function name / member name
    args: list = field(default_factory=list)
    target: Any = None            # for index/member
    optional: bool = False


def tokenize(text: str) -> list[tuple[str, str]]:
    pos, out = 0, []
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise WdlSyntaxError(f"unexpected character {text[pos]!r} at {pos} in: {text}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        out.append((kind, m.group(kind)))
    return out


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self, value=None, kind=None):
        tok = self.peek()
        if tok[0] is None or (value is not None and tok[1] != value) or (kind is not None and tok[0] != kind):
            raise WdlSyntaxError(f"expected {value or kind} but found {tok[1]!r} in: {self.text}")
        self.i += 1
        return tok

    def parse(self) -> Node:
        node = self.expr()
        if self.i != len(self.toks):
            raise WdlSyntaxError(f"trailing tokens {self.toks[self.i:]} in: {self.text}")
        return node

    def expr(self) -> Node:
        node = self.primary()
        while True:
            kind, val = self.peek()
            if val in ("[", "?["):
                self.take()
                idx = self.expr()
                self.take("]")
                node = Node("index", args=[idx], target=node, optional=(val == "?["))
            elif val in (".", "?."):
                self.take()
                _, name = self.take(kind="ident")
                node = Node("member", value=name, target=node, optional=(val == "?."))
            else:
                return node

    def primary(self) -> Node:
        kind, val = self.peek()
        if kind == "string":
            self.take()
            return Node("lit", val[1:-1].replace("''", "'"))
        if kind == "number":
            self.take()
            return Node("lit", float(val) if "." in val else int(val))
        if kind == "ident":
            self.take()
            if val in ("true", "false", "null") and self.peek()[1] != "(":
                return Node("lit", {"true": True, "false": False, "null": None}[val])
            self.take("(")
            args = []
            if self.peek()[1] != ")":
                args.append(self.expr())
                while self.peek()[1] == ",":
                    self.take(",")
                    args.append(self.expr())
            self.take(")")
            return Node("call", val, args)
        raise WdlSyntaxError(f"unexpected token {val!r} in: {self.text}")


def parse(expression: str) -> Node:
    return _Parser(expression).parse()


def split_template(value: str) -> list[tuple[str, str]]:
    """Split a JSON string value into ('text', s), ('expr', e) or ('whole', e) parts (WDL rules).

    '@expr'          whole-value expression (result keeps its type)
    '@@...'          escaped literal starting with '@'
    '...@{expr}...'  string interpolation anywhere in the value
    """
    if not isinstance(value, str):
        return [("text", value)]
    if value.startswith("@@"):
        return [("text", value[1:])]
    if value.startswith("@") and not value.startswith("@{"):
        return [("whole", value[1:])]
    if "@{" not in value:
        return [("text", value)]
    parts, i, n = [], 0, len(value)
    buf = ""
    while i < n:
        if value.startswith("@{", i):
            if buf:
                parts.append(("text", buf))
                buf = ""
            j, depth, in_str = i + 2, 1, False
            while j < n:
                c = value[j]
                if in_str:
                    if c == "'":
                        if j + 1 < n and value[j + 1] == "'":
                            j += 1
                        else:
                            in_str = False
                elif c == "'":
                    in_str = True
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j >= n:
                raise WdlSyntaxError(f"unterminated @{{ in: {value[:120]}")
            parts.append(("expr", value[i + 2:j]))
            i = j + 1
        else:
            buf += value[i]
            i += 1
    if buf:
        parts.append(("text", buf))
    return parts


def expressions_in(value: str) -> list[str]:
    """All expressions contained in a JSON string value (whole-value or interpolated)."""
    if not isinstance(value, str):
        return []
    return [e for k, e in split_template(value) if k in ("expr", "whole")]


def walk_calls(node: Node):
    if node.kind == "call":
        yield node
        for a in node.args:
            yield from walk_calls(a)
    elif node.kind in ("index", "member"):
        yield from walk_calls(node.target)
        for a in node.args:
            yield from walk_calls(a)


# --------------------------------------------------------------------------- time zones / formats

WINDOWS_TO_IANA = {
    "UTC": "UTC", "Coordinated Universal Time": "UTC", "GMT Standard Time": "Europe/London", "Greenwich Standard Time": "Atlantic/Reykjavik",
    "W. Europe Standard Time": "Europe/Berlin", "Central Europe Standard Time": "Europe/Budapest", "Romance Standard Time": "Europe/Paris",
    "Central European Standard Time": "Europe/Warsaw", "E. Europe Standard Time": "Europe/Chisinau", "FLE Standard Time": "Europe/Kiev",
    "GTB Standard Time": "Europe/Bucharest", "Russian Standard Time": "Europe/Moscow", "Turkey Standard Time": "Europe/Istanbul",
    "Israel Standard Time": "Asia/Jerusalem", "Arabian Standard Time": "Asia/Dubai", "Arab Standard Time": "Asia/Riyadh",
    "Pakistan Standard Time": "Asia/Karachi", "India Standard Time": "Asia/Kolkata", "Sri Lanka Standard Time": "Asia/Colombo",
    "Nepal Standard Time": "Asia/Kathmandu", "Bangladesh Standard Time": "Asia/Dhaka", "SE Asia Standard Time": "Asia/Bangkok",
    "Singapore Standard Time": "Asia/Singapore", "China Standard Time": "Asia/Shanghai", "Taipei Standard Time": "Asia/Taipei",
    "Tokyo Standard Time": "Asia/Tokyo", "Korea Standard Time": "Asia/Seoul", "AUS Eastern Standard Time": "Australia/Sydney",
    "E. Australia Standard Time": "Australia/Brisbane", "W. Australia Standard Time": "Australia/Perth", "New Zealand Standard Time": "Pacific/Auckland",
    "Eastern Standard Time": "America/New_York", "Central Standard Time": "America/Chicago", "Mountain Standard Time": "America/Denver",
    "US Mountain Standard Time": "America/Phoenix", "Pacific Standard Time": "America/Los_Angeles", "Alaskan Standard Time": "America/Anchorage",
    "Hawaiian Standard Time": "Pacific/Honolulu", "Atlantic Standard Time": "America/Halifax", "E. South America Standard Time": "America/Sao_Paulo",
    "Argentina Standard Time": "America/Buenos_Aires", "Mexico Standard Time": "America/Mexico_City", "South Africa Standard Time": "Africa/Johannesburg",
    "Egypt Standard Time": "Africa/Cairo", "W. Central Africa Standard Time": "Africa/Lagos", "E. Africa Standard Time": "Africa/Nairobi",
}

_DOTNET_TOKENS = [("yyyy", "%Y"), ("yy", "%y"), ("MMMM", "%B"), ("MMM", "%b"), ("MM", "%m"), ("dd", "%d"),
                  ("HH", "%H"), ("mm", "%M"), ("ss", "%S"), ("fff", "%f3")]


def dotnet_format(dt: datetime, fmt: str) -> str:
    out, i = "", 0
    while i < len(fmt):
        if fmt[i] in "'\"":
            q = fmt[i]
            j = fmt.index(q, i + 1)
            out += fmt[i + 1:j]
            i = j + 1
            continue
        for token, py in _DOTNET_TOKENS:
            if fmt.startswith(token, i):
                out += dt.strftime("%f")[:3] if py == "%f3" else dt.strftime(py)
                i += len(token)
                break
        else:
            if fmt[i] in "dfFghHKmMstyz":
                raise WdlEvalError(f"unsupported .NET format token at {fmt[i:]!r}")
            out += fmt[i]
            i += 1
    return out


def parse_iso(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        raise WdlEvalError(f"The template language function expects a timestamp but got {value!r}")
    v = value.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(v)
    except ValueError as exc:
        raise WdlEvalError(f"invalid timestamp {value!r}") from exc
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def to_zone(name: str) -> ZoneInfo:
    iana = WINDOWS_TO_IANA.get(name)
    if iana is None:
        raise WdlEvalError(f"The time zone '{name}' is not a recognised Windows time zone ID")
    return ZoneInfo(iana)


# --------------------------------------------------------------------------- evaluator


@dataclass
class Context:
    variables: dict = field(default_factory=dict)
    parameters: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)      # action name -> outputs object (with 'body','headers','statusCode')
    actions: dict = field(default_factory=dict)      # action name -> {'status':..., 'error':...}
    trigger: dict = field(default_factory=dict)      # triggerOutputs()
    items: dict = field(default_factory=dict)        # loop name -> current item
    item: Any = None                                  # item() inside Query/Select/Foreach
    now: datetime = datetime(2026, 12, 13, 6, 24, 30, tzinfo=timezone.utc)
    run_name: str = "08584812345678901234567890CU00"


def _s(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (dict, list)):
        return json.dumps(v, separators=(",", ":"))
    return str(v)


def _need_str(fn: str, v: Any) -> str:
    if v is None:
        raise WdlEvalError(f"The template language function '{fn}' expects its parameter to be a string. The provided value is of type 'Null'.")
    if not isinstance(v, str):
        raise WdlEvalError(f"The template language function '{fn}' expects a string but got {type(v).__name__}")
    return v


def _empty(v: Any) -> bool:
    return v is None or v == "" or v == [] or v == {}


def _eq(a: Any, b: Any) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return a.lower() == b.lower()  # WDL equals() is case-insensitive for strings
    return a == b


class Evaluator:
    def __init__(self, ctx: Context):
        self.ctx = ctx

    def eval_value(self, value: Any) -> Any:
        """Evaluate a JSON value (string template, or object/array containing templates)."""
        if isinstance(value, dict):
            return {k: self.eval_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.eval_value(v) for v in value]
        if not isinstance(value, str):
            return value
        parts = split_template(value)
        if len(parts) == 1 and parts[0][0] == "whole":
            return self.eval_expr(parts[0][1])
        if len(parts) == 1 and parts[0][0] == "text":
            return parts[0][1]
        return "".join(p if k == "text" else _s(self.eval_expr(p)) for k, p in parts)

    def eval_expr(self, expression: str) -> Any:
        return self.ev(parse(expression))

    def ev(self, n: Node) -> Any:
        if n.kind == "lit":
            return n.value
        if n.kind == "index":
            target = self.ev(n.target)
            key = self.ev(n.args[0])
            return self._index(target, key, n.optional)
        if n.kind == "member":
            return self._index(self.ev(n.target), n.value, n.optional)
        fn = getattr(self, "f_" + n.value, None)
        if fn is None:
            raise WdlEvalError(f"function '{n.value}' is not implemented by the test evaluator")
        return fn(*[self.ev(a) for a in n.args])

    @staticmethod
    def _index(target: Any, key: Any, optional: bool) -> Any:
        if target is None:
            if optional:
                return None
            raise WdlEvalError(f"cannot index null with {key!r}")
        if isinstance(target, dict):
            if isinstance(key, str) and "/" in key and key not in target:   # triggerOutputs()?['body/ID']
                cur = target
                for part in key.split("/"):
                    cur = cur.get(part) if isinstance(cur, dict) else None
                return cur
            for k, v in target.items():
                if isinstance(k, str) and isinstance(key, str) and k.lower() == key.lower():
                    return v
            if optional:
                return None
            raise WdlEvalError(f"property {key!r} does not exist")
        if isinstance(target, list) and isinstance(key, int):
            return target[key] if 0 <= key < len(target) else None
        raise WdlEvalError(f"cannot index {type(target).__name__} with {key!r}")

    # ---- workflow functions
    def f_variables(self, name):
        if name not in self.ctx.variables:
            raise WdlEvalError(f"variable '{name}' is not initialised")
        return self.ctx.variables[name]

    def f_parameters(self, name):
        if name not in self.ctx.parameters:
            raise WdlEvalError(f"parameter '{name}' is not defined")
        return self.ctx.parameters[name]

    def f_outputs(self, name):
        return self.ctx.outputs.get(name)

    def f_body(self, name):
        o = self.ctx.outputs.get(name)
        return o.get("body") if isinstance(o, dict) and "body" in o else o

    def f_actions(self, name):
        return self.ctx.actions.get(name, {"status": "Skipped"})

    def f_result(self, name):
        return self.ctx.actions.get(name, {}).get("result", [])

    def f_triggerOutputs(self):
        return self.ctx.trigger

    def f_triggerBody(self):
        return self.ctx.trigger.get("body")

    def f_items(self, loop):
        if loop not in self.ctx.items:
            raise WdlEvalError(f"items('{loop}') used outside that loop")
        return self.ctx.items[loop]

    def f_item(self):
        return self.ctx.item

    def f_workflow(self):
        return {"run": {"name": self.ctx.run_name}, "name": "test-flow"}

    # ---- logic (EAGER on purpose; as strict about types as the real engine)
    @staticmethod
    def _need_bool(fn, x):
        if not isinstance(x, bool):
            raise WdlEvalError(f"The template language function '{fn}' expects boolean parameters; got {type(x).__name__} {x!r}")
        return x

    def f_if(self, cond, a, b):
        return a if self._need_bool("if", cond) else b

    def f_and(self, *xs):
        return all(self._need_bool("and", x) for x in xs)

    def f_or(self, *xs):
        return any(self._need_bool("or", x) for x in xs)

    def f_not(self, x):
        return not self._need_bool("not", x)

    def f_equals(self, a, b):
        return _eq(a, b)

    def f_greater(self, a, b):
        return a > b

    def f_greaterOrEquals(self, a, b):
        return a >= b

    def f_less(self, a, b):
        return a < b

    def f_lessOrEquals(self, a, b):
        return a <= b

    def f_empty(self, x):
        # Real engine: "The template language function 'empty' expects its parameter to be an
        # object, an array or a string. The provided value is of type 'Integer'." Null is allowed.
        if x is not None and not isinstance(x, (str, list, dict)):
            raise WdlEvalError(f"The template language function 'empty' expects an object, an array or a string; got {type(x).__name__} {x!r}")
        return _empty(x)

    def f_coalesce(self, *xs):
        for x in xs:
            if x is not None:
                return x
        return None

    # ---- strings
    def f_concat(self, *xs):
        # Project convention, stricter than strictly necessary: numbers and booleans go through
        # string() first, so no expression depends on implicit conversion.
        for x in xs:
            if isinstance(x, (bool, int, float)):
                raise WdlEvalError(f"concat() argument {x!r} is a {type(x).__name__}; wrap it in string()")
        return "".join(_s(x) for x in xs)

    def f_string(self, x):
        return _s(x)

    def f_trim(self, s):
        return _need_str("trim", s).strip()

    def f_toLower(self, s):
        return _need_str("toLower", s).lower()

    def f_toUpper(self, s):
        return _need_str("toUpper", s).upper()

    def f_startsWith(self, s, p):
        return _need_str("startsWith", s).lower().startswith(_need_str("startsWith", p).lower())

    def f_endsWith(self, s, p):
        return _need_str("endsWith", s).lower().endswith(_need_str("endsWith", p).lower())

    def f_contains(self, coll, value):
        if isinstance(coll, str):
            return _need_str("contains", value) in coll          # case-sensitive
        if isinstance(coll, (list, dict)):
            return value in coll
        raise WdlEvalError("contains() expects a string, array or object")

    def f_replace(self, s, old, new):
        return _need_str("replace", s).replace(_need_str("replace", old), _need_str("replace", new))

    def f_substring(self, s, start, length=None):
        s = _need_str("substring", s)
        if start < 0 or start > len(s):
            raise WdlEvalError("substring start index out of range")
        if length is None:
            return s[start:]
        if length < 0 or start + length > len(s):
            raise WdlEvalError("The template language function 'substring' parameters are out of range: 'start index' and 'length' must be within the string.")
        return s[start:start + length]

    def f_split(self, s, sep):
        return _need_str("split", s).split(_need_str("split", sep))

    def f_length(self, x):
        if not isinstance(x, (str, list, dict)):
            raise WdlEvalError(f"length() expects a string or an array; got {type(x).__name__} {x!r}")
        return len(x)

    def f_indexOf(self, s, sub):
        return _need_str("indexOf", s).lower().find(_need_str("indexOf", sub).lower())

    def f_decodeUriComponent(self, s):
        return urllib.parse.unquote(_need_str("decodeUriComponent", s))

    def f_encodeUriComponent(self, s):
        return urllib.parse.quote(_need_str("encodeUriComponent", s), safe="")

    def f_uriScheme(self, s):
        p = urllib.parse.urlparse(_need_str("uriScheme", s))
        if not p.scheme or not p.netloc:
            raise WdlEvalError(f"uriScheme(): '{s}' is not an absolute URI")
        return p.scheme

    def f_uriHost(self, s):
        p = urllib.parse.urlparse(_need_str("uriHost", s))
        if not p.netloc:
            raise WdlEvalError(f"uriHost(): '{s}' is not an absolute URI")
        return p.hostname

    def f_join(self, arr, sep):
        if not isinstance(arr, list):
            raise WdlEvalError("join() expects an array")
        return _need_str("join", sep).join(_s(a) for a in arr)

    # ---- numbers / conversion
    def f_int(self, x):
        if isinstance(x, bool) or x is None:
            raise WdlEvalError(f"int() cannot convert {x!r}")
        if isinstance(x, (int, float)):
            return int(x)
        try:
            return int(str(x).strip())
        except ValueError as exc:
            raise WdlEvalError(f"int() cannot convert {x!r}") from exc

    def f_add(self, a, b):
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or isinstance(a, bool) or isinstance(b, bool):
            raise WdlEvalError(f"add() expects numbers, got {a!r}, {b!r}")
        return a + b

    def f_sub(self, a, b):
        return self.f_add(a, -b)

    @staticmethod
    def _numbers(fn, a, b):
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or isinstance(a, bool) or isinstance(b, bool):
            raise WdlEvalError(f"{fn}() expects numbers, got {a!r}, {b!r}")

    def f_mul(self, a, b):
        self._numbers("mul", a, b)
        return a * b

    def f_div(self, a, b):
        """Integer division (truncated toward zero, like .NET) when both are integers."""
        self._numbers("div", a, b)
        if b == 0:
            raise WdlEvalError("div() by zero")
        if isinstance(a, int) and isinstance(b, int):
            q = abs(a) // abs(b)
            return q if (a >= 0) == (b > 0) else -q
        return a / b

    def f_mod(self, a, b):
        """Remainder with the sign of the dividend (.NET % semantics)."""
        self._numbers("mod", a, b)
        if b == 0:
            raise WdlEvalError("mod() by zero")
        if isinstance(a, int) and isinstance(b, int):
            return a - b * self.f_div(a, b)
        import math
        return math.fmod(a, b)

    def f_min(self, *xs):
        return min(xs)

    def f_max(self, *xs):
        return max(xs)

    def f_formatNumber(self, n, fmt, locale=None):
        if not isinstance(n, (int, float)) or isinstance(n, bool):
            raise WdlEvalError(f"formatNumber() expects a number, got {n!r}")
        if not re.fullmatch(r"0+", fmt):
            raise WdlEvalError(f"formatNumber pattern {fmt!r} not supported by the test evaluator")
        return str(int(round(n))).zfill(len(fmt))

    def f_json(self, s):
        return json.loads(_need_str("json", s))

    def f_base64(self, s):
        import base64
        return base64.b64encode(_s(s).encode("utf-8")).decode("ascii")

    def f_createArray(self, *xs):
        return list(xs)

    def f_union(self, *colls):
        if all(isinstance(c, list) for c in colls):
            out = []
            for c in colls:
                for x in c:
                    if x not in out:
                        out.append(x)
            return out
        if all(isinstance(c, dict) for c in colls):
            out = {}
            for c in colls:
                out.update(c)
            return out
        raise WdlEvalError("union() expects arrays or objects")

    def f_first(self, coll):
        if coll is None:
            raise WdlEvalError("first() of null")
        return coll[0] if len(coll) else None

    def f_last(self, coll):
        if coll is None:
            raise WdlEvalError("last() of null")
        return coll[-1] if len(coll) else None

    def f_setProperty(self, obj, prop, value):
        if not isinstance(obj, dict):
            raise WdlEvalError("setProperty() expects an object")
        out = dict(obj)
        out[prop] = value
        return out

    # ---- dates
    def f_utcNow(self, fmt=None):
        return dotnet_format(self.ctx.now, fmt) if fmt else self.ctx.now.strftime("%Y-%m-%dT%H:%M:%S.0000000Z")

    def f_addMinutes(self, ts, minutes, fmt=None):
        dt = parse_iso(ts) + timedelta(minutes=minutes)
        return dotnet_format(dt, fmt) if fmt else dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0000000Z")

    def f_addDays(self, ts, days, fmt=None):
        dt = parse_iso(ts) + timedelta(days=days)
        return dotnet_format(dt, fmt) if fmt else dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0000000Z")

    def f_formatDateTime(self, ts, fmt="o", locale=None):
        dt = parse_iso(ts)
        return dotnet_format(dt.astimezone(timezone.utc), fmt)

    def f_convertTimeZone(self, ts, source, dest, fmt=None):
        dt = parse_iso(ts)
        if source not in ("UTC", "Coordinated Universal Time"):
            dt = dt.replace(tzinfo=to_zone(source))
        local = dt.astimezone(to_zone(dest))
        return dotnet_format(local, fmt) if fmt else local.strftime("%Y-%m-%dT%H:%M:%S.0000000")

    def f_decodeBase64(self, s):
        import base64
        return base64.b64decode(_need_str("decodeBase64", s)).decode("utf-8")


# Documented WDL functions (Azure Logic Apps / Power Automate expression reference). Used by the
# static validator to reject misspelled or invented function names.
KNOWN_FUNCTIONS = set("""
action actionBody actionOutputs actions add addDays addHours addMinutes addProperty addSeconds addToTime and array base64 base64ToBinary
base64ToString binary body bool chunk coalesce concat contains convertFromUtc convertTimeZone convertToUtc createArray dataUri
dataUriToBinary dataUriToString dateDifference dayOfMonth dayOfWeek dayOfYear decimal decodeBase64 decodeDataUri decodeUriComponent div
empty encodeUriComponent endsWith equals first float formatDateTime formatNumber getFutureTime getPastTime greater greaterOrEquals guid
if indexOf int intersection isFloat isInt item items iterationIndexes join json last lastIndexOf length less lessOrEquals listCallbackUrl
max min mod mul multipartBody not nthIndexOf or outputs parameters parseDateTime rand range removeProperty replace result reverse
setProperty skip slice sort split startOfDay startOfHour startOfMonth startsWith string sub substring subtractFromTime take ticks toLower
toUpper trigger triggerBody triggerFormDataMultiValues triggerFormDataValue triggerMultipartBody triggerOutputs trim union uriComponent
uriComponentToBinary uriComponentToString uriHost uriPath uriPathAndQuery uriPort uriQuery uriScheme utcNow variables workflow xml xpath
""".split())
