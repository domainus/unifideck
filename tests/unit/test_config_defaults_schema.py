"""The shipped defaults must satisfy their own config schema.

Regression guard for the class of bug where ``defaults/config.json``
is changed but ``py_modules/unifideck/config/schema.json`` is not, so
the plugin fails validation at boot on EVERY install and drops into
"degraded mode". This actually shipped: a commit switched
``ui.locale`` to the ``"auto"`` sentinel, but the schema pattern
``^[a-z]{2}(-[A-Z]{2})?$`` rejected ``"auto"``.

Kept jsonschema-free on purpose: it walks the schema's ``pattern``
constraints and checks the shipped default values against them with
``re`` directly, so it guards the regression in any environment
(the vendored jsonschema is not importable under every local Python
ABI). ``ui.locale == "auto"`` is asserted explicitly as the specific
value that regressed.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest


def _load(relative: str) -> Any:
    # Imported lazily (not at module top level) so it resolves during
    # test *execution* rather than *collection*: ``tests/unit/`` has no
    # ``__init__.py``, so the dotted ``tests.unit._repo_root`` import is
    # only reliable once pytest has finished setting up sys.path. A
    # collection-time top-level import raised ``ModuleNotFoundError: No
    # module named 'tests'`` under CI's Python 3.12. Mirrors the lazy
    # import already used by test_validate_event_schemas.py and
    # _tooling/test_flake8_config.py.
    from tests.unit._repo_root import find_repo_file

    path = find_repo_file(relative)
    if path is None:  # environment problem, but surface loudly (no skip)
        pytest.fail(
            f"could not locate {relative} from the repo root — "
            "test environment is missing the checkout",
        )
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _resolve_ref(root_schema: dict[str, Any], node: Any) -> Any:
    """Resolve a local ``#/$defs/...`` reference if present."""
    if not isinstance(node, dict) or "$ref" not in node:
        return node
    ref = node["$ref"]
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return node
    target: Any = root_schema
    for part in ref[2:].split("/"):
        if not isinstance(target, dict) or part not in target:
            return node
        target = target[part]
    return target


def _iter_string_constraints(
    root_schema: dict[str, Any],
    schema_node: Any,
    data_node: Any,
    path: str,
) -> list[tuple[str, str, str | None, int | None]]:
    """Walk schema ``properties`` (resolving local ``$ref``s) in lockstep with data.

    Yields ``(dotted_path, value, pattern, min_length)`` for every string leaf
    where the schema declares ``pattern`` or ``minLength``.
    """
    found: list[tuple[str, str, str | None, int | None]] = []
    resolved = _resolve_ref(root_schema, schema_node)
    if not isinstance(resolved, dict):
        return found

    pattern = resolved.get("pattern")
    min_length = resolved.get("minLength")
    if isinstance(data_node, str) and (
        isinstance(pattern, str) or isinstance(min_length, int)
    ):
        found.append(
            (
                path,
                data_node,
                pattern if isinstance(pattern, str) else None,
                min_length if isinstance(min_length, int) else None,
            ),
        )

    props = resolved.get("properties")
    if isinstance(props, dict) and isinstance(data_node, dict):
        for key, sub_schema in props.items():
            if key in data_node:
                child = f"{path}.{key}" if path else key
                found.extend(
                    _iter_string_constraints(
                        root_schema, sub_schema, data_node[key], child,
                    ),
                )
    return found


def test_shipped_defaults_satisfy_schema_string_constraints():
    """Every pattern- and minLength-constrained default value satisfies the schema."""
    schema = _load("py_modules/unifideck/config/schema.json")
    defaults = _load("defaults/config.json")

    constraints = _iter_string_constraints(
        schema, schema, defaults, path="",
    )
    # Sanity: we actually exercised at least the ui.locale key.
    assert any(p == "ui.locale" for p, _, _, _ in constraints), (
        "ui.locale not covered — schema/defaults structure changed"
    )

    violations: list[str] = []
    for p, value, pattern, min_length in constraints:
        if pattern is not None and re.match(pattern, value) is None:
            violations.append(f"{p}={value!r} !~ {pattern!r}")
        if min_length is not None and len(value) < min_length:
            violations.append(f"{p}={value!r} len < {min_length}")

    assert not violations, (
        "shipped defaults violate their own schema constraint(s): "
        + "; ".join(violations)
    )


def test_xbox_pc_source_default_empty_string_is_allowed():
    """stores.microsoft.xbox_pc.source defaults to '' (GitHub release source)
    and must not fail schema validation at boot."""
    schema = _load("py_modules/unifideck/config/schema.json")
    defaults = _load("defaults/config.json")

    assert defaults["stores"]["microsoft"]["xbox_pc"]["source"] == ""
    ms_schema = _resolve_ref(schema, schema["properties"]["stores"]["properties"]["microsoft"])
    source_schema = _resolve_ref(
        schema, ms_schema["properties"]["xbox_pc"]["properties"]["source"],
    )
    assert source_schema.get("type") == "string"
    assert source_schema.get("minLength", 0) == 0


def test_ui_locale_default_is_auto_and_allowed():
    """The specific value that regressed: ui.locale defaults to the
    'auto' sentinel and the schema pattern permits it."""
    schema = _load("py_modules/unifideck/config/schema.json")
    defaults = _load("defaults/config.json")

    assert defaults["ui"]["locale"] == "auto"
    pattern = schema["properties"]["ui"]["properties"]["locale"]["pattern"]
    assert re.match(pattern, "auto") is not None
    # A concrete BCP-47 tag must still validate…
    assert re.match(pattern, "en-US") is not None
    # …and garbage must still be rejected.
    assert re.match(pattern, "not-a-locale") is None


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
