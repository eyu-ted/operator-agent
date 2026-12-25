# Copied from halden-factory (Week 2, ours): factory/toolargs.py. Changed: the caller may pass its own synonyms;
# Factory tool names and first-name lookups are gone.
"""Fill a world tool's arguments from its own input schema (names are not published in advance).

Each argument is filled by exact name, then by a synonym of what we mean; an object argument is filled from its own
sub-schema. A required argument we cannot fill raises ToolArgError, so a mismatch is loud, never silent.
"""

from __future__ import annotations

from typing import Any

# what we mean -> argument names seen for it. The adapter that knows the real tools passes its own.
SYNONYMS: dict[str, list[str]] = {
    "person": ["person", "persona", "persona_id", "person_id", "who", "to", "recipient", "stakeholder"],
    "question": ["question", "text", "message", "prompt", "ask", "content", "body", "query"],
}


class ToolArgError(Exception):
    pass


def _type(prop: dict[str, Any]) -> str:
    t = prop.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "string")
    if t is None:
        for alt in prop.get("anyOf") or []:
            if alt.get("type") not in (None, "null"):
                return alt["type"]
    return t or "string"


def _deref(prop: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    """Follow a local "$ref": "#/$defs/Name" (also inside anyOf) to the schema it names."""
    for _ in range(5):
        ref = prop.get("$ref")
        if not ref:
            alts = [a for a in prop.get("anyOf") or [] if a.get("type") != "null"]
            if len(alts) == 1 and "$ref" in alts[0]:
                prop = alts[0]
                continue
            return prop
        node: Any = root
        for part in ref.lstrip("#/").split("/"):
            node = node.get(part, {}) if isinstance(node, dict) else {}
        prop = node or {}
    return prop


def _coerce(v: Any, prop: dict[str, Any]) -> Any:
    t = _type(prop)
    if isinstance(v, (dict, list)) and t in ("string", "object"):
        return v  # never flatten a structured value into text
    if t == "string" and not isinstance(v, str):
        return str(v)
    if t == "integer" and isinstance(v, str) and v.isdigit():
        return int(v)
    if t == "array" and not isinstance(v, list):
        return [v]
    return v


def build_args(schema: dict[str, Any] | None, values: dict[str, Any], tool: str = "",
               root: dict[str, Any] | None = None, synonyms: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """``values`` (by meaning) as the arguments ``schema`` declares. Raises ToolArgError if a required one is left."""
    synonyms = SYNONYMS if synonyms is None else synonyms
    values = {k: v for k, v in values.items() if v is not None}
    root = root or schema or {}
    if not schema:
        return values
    if not schema.get("properties"):
        # a tool that declares no arguments (like `view`) refuses any we send ("check unexpected")
        closed = "properties" in schema or schema.get("additionalProperties") is False
        return {} if closed else values
    props: dict[str, Any] = {k: _deref(v, root) for k, v in schema["properties"].items()}
    args: dict[str, Any] = {}
    used: set[str] = set()
    for p, prop in props.items():
        if p in values:
            args[p] = _coerce(values[p], prop)
            used.add(p)
    for p, prop in props.items():
        if p in args:
            continue
        for meaning, names in synonyms.items():
            if meaning not in used and meaning in values and p.lower() in names:
                args[p] = _coerce(values[meaning], prop)
                used.add(meaning)
                break
        else:
            if _type(prop) == "object" and prop.get("properties"):
                sub = build_args(prop, values, f"{tool}.{p}", root, synonyms)
                if sub:
                    args[p] = sub
    missing = [r for r in schema.get("required") or [] if r not in args]
    if missing:
        raise ToolArgError(f"{tool}: cannot fill required {missing} from {sorted(values)}")
    return args


def people_of(view: Any) -> list[dict[str, str]]:
    """Find the people we may ask in the world's `view` answer: [{id, name, role}]."""
    found: list[dict[str, str]] = []

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            name = x.get("name") or x.get("display_name") or x.get("full_name")
            pid = x.get("id") or x.get("person_id") or x.get("persona_id") or x.get("handle") or x.get("slug")
            role = x.get("role") or x.get("title") or x.get("job") or ""
            if isinstance(name, str) and (pid or role):
                found.append({"id": str(pid or name), "name": name, "role": str(role)})
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(view)
    out, seen = [], set()
    for p in found:
        if p["id"] not in seen:
            seen.add(p["id"])
            out.append(p)
    return out
