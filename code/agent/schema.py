"""Visible limits, typed tool schemas and strict argument validation for the Phase 6 loop.

Design notes:
    * Every limit the loop enforces is a named constant here so traces can report
      its consumption and reviewers can see it without reading control flow.
    * One *flat* envelope is used for the local grammar-constrained model:
      ``{"calls": [{"tool": <enum>, <every argument field, nullable>}, ...]}``.
      The same logical tools are exposed to Groq as separate function
      declarations (`groq_tool_declarations`). Both paths feed the identical
      dispatcher through `normalize_call`, so there is a single validation path.
    * `validate_tool_args` is deliberately small and explicit (type, required,
      enum, additionalProperties=false). It never coerces: a wrong type is an
      error, not a guess.
"""

from __future__ import annotations

import re
from typing import Any, Sequence

# --------------------------------------------------------------------------- #
# Visible loop limits (Phase 6 section 3). Traces record consumption of each.
# --------------------------------------------------------------------------- #
MAX_MODEL_TURNS = 6            # normal model turns, including the submission turn
MAX_CREATIVE_REQUESTS = 3      # inspect_creative calls per case
MAX_SCHEMA_REPAIRS = 1         # one repair call shared by the whole case
MAX_CALLS_PER_TURN = 3         # independent tool requests the model may batch
MAX_TOOL_RESULT_CHARS = 5500   # compact tool return cap (never cut mid-object)
RULE_VERSION = "phase6.v1"
SCHEMA_VERSION = "phase6.schema.v1"

TOOL_NAMES = ("inspect_records", "inspect_creative", "evaluate_options", "submit_plan")
# `open_case` is a mandatory Python initialisation, never a model choice.

FOCUS_VALUES = (
    "performance",      # raw counts, selected/rejected revisions, metric facts
    "comparisons",      # completed A/B arms (both arms, spend, outcomes, pooling)
    "peers",            # approved peer evidence and comparability flags
    "limits",           # active/future ad limits and scope eligibility
    "clauses",          # exact cited clauses available for semantic claims
    "tests",            # visible test-slot obligations and budget remaining
)

CLAIM_TYPES = (
    "indivisible_block", "signed_contribution", "incentive_cost", "min_allocation",
    "mandatory_rollout", "creative_restriction", "language_requirement",
    "named_market", "at_most_one_group", "tie_preference",
)
MODALITIES = ("auto", "image", "video", "audio", "text")
DELIVERABLES = ("creative_recommendation", "proposed_test")

# Argument fields shared by the flat local envelope (all nullable per call).
_NULLABLE = lambda s: {"anyOf": [s, {"type": "null"}]}  # noqa: E731

_STR = {"type": "string"}
_INT = {"type": "integer"}
_STR_LIST = {"type": "array", "items": _STR, "maxItems": 12}


def _claim_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "clause_id": _STR,
            "claim_type": {"type": "string", "enum": list(CLAIM_TYPES)},
            "quantity_index": _NULLABLE(_INT),
            "ad_handle": _NULLABLE(_STR),
            "scope_handle": _NULLABLE(_STR),
            "text_value": _NULLABLE(_STR),
        },
        "required": ["clause_id", "claim_type", "quantity_index", "ad_handle", "scope_handle", "text_value"],
        "additionalProperties": False,
    }


def _slot_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "slot_id": _STR,
            "arm_names": _STR_LIST,
            "price_clause_id": _NULLABLE(_STR),
            "price_quantity_index": _NULLABLE(_INT),
            "pricing_mode": _NULLABLE({"type": "string", "enum": ["per_arm", "total"]}),
            "min_recipients_per_arm": _NULLABLE(_INT),
            "deadline_clause_id": _NULLABLE(_STR),
        },
        "required": [
            "slot_id", "arm_names", "price_clause_id", "price_quantity_index",
            "pricing_mode", "min_recipients_per_arm", "deadline_clause_id",
        ],
        "additionalProperties": False,
    }


def _creative_rec_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "ad_handle": _NULLABLE(_STR),
            "element": _STR,
            "proposed_change": _STR,
            "observation_id": _NULLABLE(_STR),
        },
        "required": ["ad_handle", "element", "proposed_change", "observation_id"],
        "additionalProperties": False,
    }


def _test_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "control_arm": _STR,
            "treatment_arm": _STR,
            "varied": _STR_LIST,
            "held_fixed": _STR_LIST,
            "decision_rule": _STR,
            "slot_id": _NULLABLE(_STR),
        },
        "required": ["control_arm", "treatment_arm", "varied", "held_fixed", "decision_rule", "slot_id"],
        "additionalProperties": False,
    }


def _rationale_point_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"text": _STR, "fact_ids": {"type": "array", "items": _STR, "maxItems": 8}},
        "required": ["text", "fact_ids"],
        "additionalProperties": False,
    }


# Field-name -> JSON schema for every typed argument across the four model tools.
ARG_FIELDS: dict[str, dict[str, Any]] = {
    # inspect_records
    "handles": _STR_LIST,
    "focus": {"type": "string", "enum": list(FOCUS_VALUES)},
    # inspect_creative
    "ad_handles": _STR_LIST,
    "question": _STR,
    "card_index": {"type": "integer", "minimum": 1, "description": "One-based carousel card. Omit for all authorized cards."},
    "modality": {"type": "string", "enum": list(MODALITIES)},
    "start_ms": {"type": "integer", "minimum": 0, "description": "Original-video interval start. Omit both times for the initial full creative inspection."},
    "end_ms": {"type": "integer", "minimum": 1, "description": "Original-video interval end, strictly greater than start_ms. Omit both times for initial inspection."},
    # evaluate_options
    "claims": {"type": "array", "items": _claim_schema(), "maxItems": 12},
    "test_slots": {"type": "array", "items": _slot_schema(), "maxItems": 4},
    # submit_plan
    "option_handle": _STR,
    "deliverables": {"type": "array", "items": {"type": "string", "enum": list(DELIVERABLES)}, "maxItems": 2},
    "creative_recommendations": {"type": "array", "items": _creative_rec_schema(), "maxItems": 4},
    "proposed_test": _test_schema(),
    "rationale_points": {"type": "array", "items": _rationale_point_schema(), "maxItems": 8},
}

# Required (non-null) fields per tool. Everything else is optional-null.
TOOL_REQUIRED: dict[str, tuple[str, ...]] = {
    "inspect_records": ("handles", "focus"),
    "inspect_creative": ("ad_handles", "question"),
    "evaluate_options": (),
    "submit_plan": ("option_handle", "deliverables", "rationale_points"),
}
TOOL_ALLOWED: dict[str, frozenset[str]] = {
    "inspect_records": frozenset({"handles", "focus"}),
    "inspect_creative": frozenset({"ad_handles", "question", "card_index", "modality", "start_ms", "end_ms"}),
    "evaluate_options": frozenset({"claims", "test_slots"}),
    "submit_plan": frozenset({
        "option_handle", "deliverables", "creative_recommendations", "proposed_test", "rationale_points",
    }),
}

TOOL_DESCRIPTIONS = {
    "inspect_records": (
        "Read exact cited records for case-local handles from the open_case menu. "
        "focus selects performance, comparisons, peers, limits, clauses or tests."
    ),
    "inspect_creative": (
        "Observe one or two ad handles (image, uniform video frames, or audio) with a specific question. "
        "Returns grounded observations with source handles and original timestamps. No funding authority."
    ),
    "evaluate_options": (
        "Compute rollout options. claims cite exact clause_ids returned by inspect_records(focus=clauses); "
        "Python derives every number. test_slots describe separate test pricing/deadline clauses."
    ),
    "submit_plan": (
        "Submit the final plan for the active option_handle. Python owns IDs, numbers and serialization. "
        "Write rationale text with {fact_id} placeholders for numbers; never type digits yourself."
    ),
}


def local_envelope_schema(
    *,
    allowed_ad_handles: Sequence[str] | None = None,
    allowed_observation_ids: Sequence[str] | None = None,
    allowed_slot_ids: Sequence[str] | None = None,
    allowed_fact_ids: Sequence[str] | None = None,
    active_option_handle: str | None = None,
    required_deliverables: Sequence[str] | None = None,
) -> dict[str, Any]:
    """JSON schema for one local grammar-constrained model turn (per-tool discriminated union).

    When session allowlists are supplied, constrains handle/ID enums to the
    handles actually returned in this case (mirroring Phase 5's handle allowlist)
    without restricting the model's tool choice or reasoning.
    """
    branches: list[dict[str, Any]] = []
    for tool in TOOL_NAMES:
        if tool == "submit_plan" and active_option_handle is None and allowed_fact_ids is not None:
            # Cannot submit before evaluate_options has produced an active handle.
            continue
        props: dict[str, Any] = {"tool": {"type": "string", "enum": [tool]}}
        for fname in sorted(TOOL_ALLOWED[tool]):
            sch = ARG_FIELDS[fname]
            if tool == "inspect_creative" and fname in ("start_ms", "end_ms", "card_index") and not allowed_observation_ids:
                # Inspect the full authorized creative first. A small model must
                # not invent a zero-width window before seeing any observation.
                sch = {"type": "null"}
            if tool == "submit_plan":
                if fname == "option_handle" and active_option_handle is not None:
                    sch = {"type": "string", "enum": [active_option_handle]}
                elif fname == "creative_recommendations":
                    if required_deliverables is not None and "creative_recommendation" not in required_deliverables:
                        sch = {"type": "array", "items": _creative_rec_schema(), "maxItems": 0}
                    else:
                        rec_sch = _creative_rec_schema()
                        if allowed_ad_handles is not None:
                            rec_sch["properties"]["ad_handle"] = _NULLABLE({"type": "string", "enum": list(allowed_ad_handles)}) if allowed_ad_handles else {"type": "null"}
                        if allowed_observation_ids is not None:
                            rec_sch["properties"]["observation_id"] = _NULLABLE({"type": "string", "enum": list(allowed_observation_ids)}) if allowed_observation_ids else {"type": "null"}
                        sch = {"type": "array", "items": rec_sch, "minItems": 1, "maxItems": 3}
                elif fname == "proposed_test":
                    if required_deliverables is not None and "proposed_test" not in required_deliverables:
                        sch = {"type": "null"}
                    else:
                        t_sch = _test_schema()
                        if allowed_slot_ids is not None:
                            t_sch["properties"]["slot_id"] = _NULLABLE({"type": "string", "enum": list(allowed_slot_ids)}) if allowed_slot_ids else {"type": "null"}
                        sch = t_sch
                elif fname == "rationale_points" and allowed_fact_ids:
                    rp_sch = _rationale_point_schema()
                    rp_sch["properties"]["fact_ids"] = {
                        "type": "array",
                        "items": {"type": "string", "enum": list(allowed_fact_ids)},
                        "minItems": 1,
                        "maxItems": 6,
                    }
                    sch = {"type": "array", "items": rp_sch, "minItems": 1, "maxItems": 4}
                elif fname == "deliverables" and required_deliverables is not None:
                    sch = {
                        "type": "array",
                        "items": {"type": "string", "enum": list(required_deliverables)} if required_deliverables else {"type": "string"},
                        "minItems": len(required_deliverables),
                        "maxItems": len(required_deliverables),
                    }
            props[fname] = sch if (fname in TOOL_REQUIRED[tool] or (tool == "submit_plan" and fname in ("creative_recommendations", "proposed_test") and required_deliverables is not None)) else _NULLABLE(sch)
        branches.append({
            "type": "object",
            "properties": props,
            "required": list(props.keys()),
            "additionalProperties": False,
        })
    return {
        "type": "object",
        "properties": {
            "calls": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_CALLS_PER_TURN,
                "items": {"anyOf": branches},
            }
        },
        "required": ["calls"],
        "additionalProperties": False,
    }


def groq_tool_declarations() -> list[dict[str, Any]]:
    """OpenAI-style function declarations for the optional explicit Groq provider."""
    decls: list[dict[str, Any]] = []
    for tool in TOOL_NAMES:
        props = {f: ARG_FIELDS[f] for f in sorted(TOOL_ALLOWED[tool])}
        decls.append({
            "type": "function",
            "function": {
                "name": tool,
                "description": TOOL_DESCRIPTIONS[tool],
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": list(TOOL_REQUIRED[tool]),
                    "additionalProperties": False,
                },
            },
        })
    return decls


class ToolArgumentError(ValueError):
    """Raised when a model-supplied tool name or argument violates the typed contract."""


def _check_type(value: Any, schema: dict[str, Any], path: str) -> None:
    if "anyOf" in schema:
        errs: list[str] = []
        for sub in schema["anyOf"]:
            try:
                _check_type(value, sub, path)
                return
            except ToolArgumentError as exc:
                errs.append(str(exc))
        raise ToolArgumentError(f"{path}: matches no allowed alternative ({'; '.join(errs)})")
    t = schema.get("type")
    if t == "null":
        if value is not None:
            raise ToolArgumentError(f"{path}: expected null.")
        return
    if t == "string":
        if not isinstance(value, str):
            raise ToolArgumentError(f"{path}: expected string, got {type(value).__name__}.")
        if "enum" in schema and value not in schema["enum"]:
            raise ToolArgumentError(f"{path}: {value!r} not in {schema['enum']}.")
        return
    if t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ToolArgumentError(f"{path}: expected integer, got {type(value).__name__}.")
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolArgumentError(f"{path}: must be at least {schema['minimum']}.")
        return
    if t == "array":
        if not isinstance(value, list):
            raise ToolArgumentError(f"{path}: expected array, got {type(value).__name__}.")
        if len(value) > schema.get("maxItems", 10**6):
            raise ToolArgumentError(f"{path}: more than {schema['maxItems']} items.")
        for i, item in enumerate(value):
            _check_type(item, schema["items"], f"{path}[{i}]")
        return
    if t == "object":
        if not isinstance(value, dict):
            raise ToolArgumentError(f"{path}: expected object, got {type(value).__name__}.")
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in value:
                raise ToolArgumentError(f"{path}.{req}: required field missing (use null when unknown).")
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(props))
            if extra:
                raise ToolArgumentError(f"{path}: unexpected fields {extra}.")
        for k, v in value.items():
            _check_type(v, props[k], f"{path}.{k}")
        return
    raise ToolArgumentError(f"{path}: unsupported schema type {t!r}.")


def validate_tool_args(tool: str, args: Any) -> dict[str, Any]:
    """Validate `args` for `tool`; returns the non-null argument mapping.

    Raises `ToolArgumentError` with an actionable, sanitized message. Never
    coerces values: wrong types, unknown tools, unknown fields and missing
    required fields are all explicit errors.
    """
    if not isinstance(tool, str) or tool not in TOOL_NAMES:
        raise ToolArgumentError(f"unknown tool {tool!r}; allowed={list(TOOL_NAMES)}.")
    if not isinstance(args, dict):
        raise ToolArgumentError(f"{tool}: arguments must be an object, got {type(args).__name__}.")
    allowed = TOOL_ALLOWED[tool]
    clean: dict[str, Any] = {}
    for k, v in args.items():
        if k not in ARG_FIELDS:
            raise ToolArgumentError(f"{tool}: unknown argument {k!r}.")
        if v is None:
            continue
        if k not in allowed:
            raise ToolArgumentError(f"{tool}: argument {k!r} is not accepted by this tool.")
        _check_type(v, ARG_FIELDS[k], f"{tool}.{k}")
        clean[k] = v
    for req in TOOL_REQUIRED[tool]:
        if req not in clean:
            raise ToolArgumentError(f"{tool}: required argument {req!r} missing or null.")
    return clean


def normalize_call(raw: Any) -> tuple[str, dict[str, Any]]:
    """Normalize one local-envelope call or Groq function call into `(tool, validated_args)`."""
    if not isinstance(raw, dict):
        raise ToolArgumentError(f"call must be an object, got {type(raw).__name__}.")
    if "function" in raw and isinstance(raw["function"], dict):  # Groq/OpenAI tool_call envelope
        import json
        name = raw["function"].get("name")
        arg_text = raw["function"].get("arguments", "{}")
        try:
            args = json.loads(arg_text) if isinstance(arg_text, str) else arg_text
        except ValueError as exc:
            raise ToolArgumentError(f"{name}: arguments are not valid JSON ({exc}).") from exc
        return name, validate_tool_args(name, args)
    tool = raw.get("tool")
    args = {k: v for k, v in raw.items() if k != "tool"}
    return tool, validate_tool_args(tool, args)


_DIGIT_RE = re.compile(r"\d")


def contains_digit(text: str) -> bool:
    """True when `text` contains any ASCII digit (numeric prose must use fact placeholders)."""
    return bool(_DIGIT_RE.search(text))
