#!/usr/bin/env python3
"""Independent cross-model second coder (Claude) for CTIpedia LLM stages.

Purpose
-------
The production pipeline codes every LLM stage with the OpenAI model configured in
``API_RUNTIME_PROFILE_v4.json``.  This utility re-codes the *byte-identical*
requests (same system prompt, same user prompt/evidence packet, same JSON schema)
with an independent model family (Anthropic Claude) so that

* cross-model agreement can be quantified (``evaluate_cross_model_agreement.py``),
* disagreements on exclusion/routing decisions can be routed to human triage,
* model-family sensitivity of the Phase-4 aggregates can be reported (review L6).

Design rules (see ``protocol/Cross_Model_Second_Coder_Protocol.md``)
-------------------------------------------------------------------
1. Independence: the second coder never sees the primary model's output.
2. Stage-conditional inputs: the second coder receives the primary pipeline's
   upstream inputs (e.g. the Phase-2 evidence packet built from the primary
   pipeline's Phase-1 decision).  It is *not* a parallel end-to-end pipeline.
3. No prompt tuning against agreement: prompts are taken verbatim from the
   primary request file.  Only provider-specific schema keywords that the
   Anthropic structured-output grammar does not support are stripped and logged;
   the pipeline's Pydantic/contract validators still enforce them on import.
4. Import compatibility: ``convert`` writes OpenAI-Batch-shaped result lines with
   the original ``custom_id`` so that the existing ``--mode import-responses``
   code path of every phase script can import the second-coder output unchanged
   into a *separate* output directory.

Sub-commands
------------
export    OpenAI batch request JSONL  -> Anthropic Message Batches request JSONL
submit    create Anthropic batches (requires ANTHROPIC_API_KEY; --dry-run supported)
status    print batch processing status
download  download batch results JSONL
convert   Anthropic results JSONL -> OpenAI-Batch-shaped responses JSONL + audit report

No API call is made by ``export``, ``convert`` or ``submit --dry-run``.
"""
from __future__ import annotations

import argparse
import copy
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

TOOL_VERSION = "ctipedia_claude_second_coder_v2"
# Tier-matched second coder (2026-10-16): the primary run does not use the largest
# OpenAI tier for every stage, so neither does the second coder.  Phase 1 runs on the
# smallest OpenAI tier (gpt-5.6-luna) and is mirrored by Claude Haiku 5.5; Phase 2 and
# Phase 3 run on the mid tier (gpt-5.6-terra) and are mirrored by Claude Sonnet 5.5.
# Opus is not needed for classification/extraction against a fixed schema.
STAGE_DEFAULT_MODELS = {
    "phase1": "claude-haiku-5-5",
    "phase2": "claude-sonnet-5-5",
    "phase3_rq1": "claude-sonnet-5-5",
    "phase3_rq2": "claude-sonnet-5-5",
    "phase3_rq3": "claude-sonnet-5-5",
}
DEFAULT_MODEL = STAGE_DEFAULT_MODELS["phase2"]  # fallback when a stage is unknown
# The primary request sends reasoning.effort=medium; the second coder sends the same
# level explicitly (Sonnet 5.5 would otherwise default to high).
DEFAULT_EFFORT = "medium"
ALLOWED_EFFORTS = {"low", "medium", "high", "xhigh", "max"}

# Anthropic batch constraints (https://platform.claude.com/docs/en/build-with-claude/batch-processing):
# <= 100,000 requests or <= 256 MB per batch; custom_id must match ^[a-zA-Z0-9_-]{1,64}$.
MAX_REQUESTS_PER_BATCH = 100_000
# S500 13.11.2026 (OpenAI Phase-1 batches expired after 24 h): a Message Batch request that was not processed in time
# ends "expired" (a cancelled batch: "canceled"). It is not billed. download --wait sends such requests again in a
# new batch, up to this many rounds, and keeps the latest result per request; the replaced rows are kept apart.
UNFINISHED_RESULT_TYPES = {"expired", "canceled"}
DEFAULT_RESEND_ROUNDS = 2
MAX_BATCH_BYTES = 200 * 1024 * 1024  # safety margin below 256 MB
CUSTOM_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

# Structured outputs (https://platform.claude.com/docs/en/build-with-claude/structured-outputs):
# numeric/string/array-size constraints are not supported; minItems only 0 or 1;
# objects require additionalProperties=false; complexity limits apply.
UNSUPPORTED_SCHEMA_KEYWORDS = {
    "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum",
    "exclusiveMaximum", "multipleOf", "maxItems", "uniqueItems", "minProperties",
    "maxProperties", "patternProperties", "if", "then", "else", "not",
}
SUPPORTED_STRING_FORMATS = {"date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid"}
MAX_UNION_PARAMETERS = 16
MAX_OPTIONAL_PARAMETERS = 24
# The compiled grammar has further, unpublished size limits. A/B run 09.11.2026: the RQ1 schema
# (16 arrays of enum values, 257 enum values) was refused with "The compiled grammar is too large";
# Phase 2 (2 enum arrays, 48 values) worked. RQ1 was refused again with all enums moved into the
# descriptions ("relaxed"), so the structure itself is too large. Above these bounds the schema goes into
# the prompt instead (prompt-JSON fallback, no grammar); the answer is checked on import against the
# same JSON schema as the primary run. "relaxed" stays available as an explicit mode.
MAX_GRAMMAR_ENUM_ARRAYS = 4
MAX_GRAMMAR_ENUM_VALUES = 150

# Indicative Batch API prices per million tokens (50% of the standard price), from
# https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-10-16).
# Haiku 5.5 is priced per request by prompt length: prompts above 100,000 input
# tokens (including cache reads/writes) pay the higher tier.  Only used for the cost
# estimate in reports; override with --price-in/--price-out.
BATCH_PRICE_PER_MTOK = {
    "claude-opus-5-5": (2.0, 10.0),
    "claude-sonnet-5-5": (1.0, 5.0),
    "claude-haiku-5-5": (0.05, 0.25),
}
BATCH_PRICE_LONG_PROMPT_PER_MTOK = {
    "claude-haiku-5-5": (100_000, 0.25, 1.25),  # (threshold prompt tokens, input, output)
}


def default_model_for_stage(stage: str) -> str:
    return STAGE_DEFAULT_MODELS.get(stage, DEFAULT_MODEL)


def request_batch_cost(model: str, usage: dict[str, Any]) -> float | None:
    """Indicative Batch cost of one request; cache tokens are priced as input."""
    if model not in BATCH_PRICE_PER_MTOK:
        return None
    price_in, price_out = BATCH_PRICE_PER_MTOK[model]
    prompt_tokens = sum(int(usage.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    long_tier = BATCH_PRICE_LONG_PROMPT_PER_MTOK.get(model)
    if long_tier and prompt_tokens > long_tier[0]:
        price_in, price_out = long_tier[1], long_tier[2]
    return prompt_tokens / 1e6 * price_in + int(usage.get("output_tokens") or 0) / 1e6 * price_out


# --------------------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------------------

def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8-sig") as f:
        for line_no, line in enumerate(f, 1):
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(f"{path}:{line_no}: invalid JSON: {exc}") from exc
    return out


def write_jsonl(path: str | Path, rows: Iterable[dict[str, Any]]) -> int:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with Path(path).open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n


def write_json(path: str | Path, obj: Any) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def git_revision(start: Path) -> str | None:
    try:
        return subprocess.run(["git", "-C", str(start), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    except Exception:
        return None


def anthropic_custom_id(original_custom_id: str) -> str:
    """Deterministic, provider-compliant custom_id (record IDs can exceed 64 chars)."""
    return "x" + hashlib.sha256(original_custom_id.encode("utf-8")).hexdigest()[:24]


def record_id_from_custom_id(custom_id: str) -> str:
    """Strip the stage prefixes used by the pipeline (phase2:, rq1:, rq2:, rq3:, record:)."""
    return re.sub(r"^(?:phase2|rq1|rq2|rq3|record):", "", custom_id)


# --------------------------------------------------------------------------------------
# OpenAI request parsing
# --------------------------------------------------------------------------------------

def _content_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") in {"input_text", "text"}:
            parts.append(str(block.get("text") or ""))
    return "\n".join(parts)


def parse_openai_request_line(line: dict[str, Any]) -> dict[str, Any]:
    """Extract system prompt, user prompt, schema and budget from a pipeline batch line."""
    custom_id = str(line.get("custom_id") or "").strip()
    if not custom_id:
        raise ValueError("OpenAI batch line without custom_id")
    body = line.get("body") or {}
    messages = body.get("input") or []
    system = "\n\n".join(_content_text(m) for m in messages if m.get("role") in {"system", "developer"})
    user = "\n\n".join(_content_text(m) for m in messages if m.get("role") == "user")
    if not user.strip():
        raise ValueError(f"{custom_id}: request without user content")
    fmt = ((body.get("text") or {}).get("format") or {})
    schema = fmt.get("schema") if fmt.get("type") == "json_schema" else None
    return {
        "custom_id": custom_id,
        "record_id": record_id_from_custom_id(custom_id),
        "system": system,
        "user": user,
        "schema": schema,
        "schema_name": fmt.get("name"),
        "primary_model": body.get("model"),
        "primary_reasoning_effort": (body.get("reasoning") or {}).get("effort"),
        "primary_max_output_tokens": body.get("max_output_tokens"),
    }


# --------------------------------------------------------------------------------------
# Schema adaptation for Anthropic structured outputs
# --------------------------------------------------------------------------------------

def adapt_schema_for_anthropic(schema: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return (adapted_schema, removed_constraints).

    Constraints that the Anthropic grammar does not accept are removed and logged.
    The pipeline's own validators (Pydantic models, enum checks, contracts) still
    enforce the original semantics when the converted responses are imported.
    """
    adapted = copy.deepcopy(schema)
    removed: list[dict[str, Any]] = []

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            # A/B run 09.11.2026: {"type": ["string", "null"], "enum": [...]} is refused ("Enum value 'EX1' does not
            # match declared type"); the equivalent anyOf form is accepted (Phase 2 uses it).
            types = node.get("type")
            if isinstance(types, list) and "enum" in node:
                concrete = [t for t in types if t != "null"]
                values = [v for v in node["enum"] if v is not None]
                branch: dict[str, Any] = {"type": concrete[0] if len(concrete) == 1 else concrete, "enum": values}
                node.pop("type")
                node.pop("enum")
                node["anyOf"] = [branch] + ([{"type": "null"}] if "null" in types else [])
                removed.append({"path": path, "keyword": "type_list_with_enum", "replaced_with": "anyOf"})
            for key in list(node.keys()):
                if key in UNSUPPORTED_SCHEMA_KEYWORDS:
                    removed.append({"path": path, "keyword": key, "value": node[key]})
                    del node[key]
            if "minItems" in node and isinstance(node["minItems"], int) and node["minItems"] > 1:
                removed.append({"path": path, "keyword": "minItems", "value": node["minItems"], "replaced_with": 1})
                node["minItems"] = 1
            if node.get("format") and node.get("type") == "string" and node["format"] not in SUPPORTED_STRING_FORMATS:
                removed.append({"path": path, "keyword": "format", "value": node["format"]})
                del node["format"]
            is_object = node.get("type") == "object" or (isinstance(node.get("type"), list) and "object" in node["type"])
            if is_object and "properties" in node and node.get("additionalProperties") is not False:
                removed.append({"path": path, "keyword": "additionalProperties", "value": node.get("additionalProperties"), "replaced_with": False})
                node["additionalProperties"] = False
            for key, value in node.items():
                walk(value, f"{path}/{key}")
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, f"{path}[{i}]")

    walk(adapted, "#")
    return adapted, removed


def schema_complexity(schema: dict[str, Any]) -> dict[str, int]:
    unions = optional = objects = 0

    def walk(node: Any) -> None:
        nonlocal unions, optional, objects
        if isinstance(node, dict):
            t = node.get("type")
            if isinstance(t, list) and len(t) > 1:
                unions += 1
            if "anyOf" in node:
                unions += 1
            if "properties" in node:
                objects += 1
                req = set(node.get("required") or [])
                optional += sum(1 for p in node["properties"] if p not in req)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return {"union_parameters": unions, "optional_parameters": optional, "objects": objects}


def structured_output_supported(complexity: dict[str, int]) -> bool:
    return complexity["union_parameters"] <= MAX_UNION_PARAMETERS and complexity["optional_parameters"] <= MAX_OPTIONAL_PARAMETERS


def enum_load(schema: dict[str, Any]) -> dict[str, int]:
    """Enum nodes, enum values and arrays whose items are enums: the main drivers of the grammar size."""
    enums = values = arrays = 0

    def walk(node: Any) -> None:
        nonlocal enums, values, arrays
        if isinstance(node, dict):
            if isinstance(node.get("enum"), list):
                enums += 1
                values += len(node["enum"])
            items = node.get("items")
            if node.get("type") == "array" and isinstance(items, dict) and ("enum" in items or "anyOf" in items):
                arrays += 1
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return {"enum_nodes": enums, "enum_values": values, "enum_arrays": arrays}


def grammar_heavy(schema: dict[str, Any]) -> bool:
    load = enum_load(schema)
    return load["enum_arrays"] > MAX_GRAMMAR_ENUM_ARRAYS or load["enum_values"] > MAX_GRAMMAR_ENUM_VALUES


def relax_enums(schema: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Move every enum into the field description ("Allowed values: a | b | c"); returns (schema, enums moved)."""
    relaxed = copy.deepcopy(schema)
    moved = 0

    def walk(node: Any) -> None:
        nonlocal moved
        if isinstance(node, dict):
            if isinstance(node.get("enum"), list):
                values = node.pop("enum")
                shown = " | ".join("null" if v is None else str(v) for v in values)
                note = f"Allowed values: {shown}"
                node["description"] = (str(node["description"]).rstrip(". ") + ". " + note) if node.get("description") else note
                if "type" not in node:
                    kinds = {type(v).__name__ for v in values if v is not None}
                    node["type"] = "string" if kinds <= {"str"} else node.get("type", "string")
                moved += 1
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(relaxed)
    return relaxed, moved


PROMPT_JSON_FALLBACK = (
    "\n\n[OUTPUT FORMAT]\nReturn exactly one JSON object and nothing else. "
    "It must validate against the following JSON Schema (all listed properties are required; "
    "no additional properties):\n{schema}"
)


def build_anthropic_params(
    parsed: dict[str, Any],
    *,
    model: str,
    effort: str,
    max_tokens: int,
    structured: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build Messages API params; returns (params, audit)."""
    schema = parsed.get("schema")
    audit: dict[str, Any] = {"structured_output": False, "prompt_json_fallback": False, "removed_schema_constraints": [],
                             "enums_moved_to_description": 0}
    user_text = parsed["user"]
    output_config: dict[str, Any] = {"effort": effort}
    if schema:
        adapted, removed = adapt_schema_for_anthropic(schema)
        complexity = schema_complexity(adapted)
        audit.update({"removed_schema_constraints": removed, "schema_complexity": complexity, "enum_load": enum_load(adapted)})
        use_structured = structured in {"on", "relaxed"} or (
            structured == "auto" and structured_output_supported(complexity) and not grammar_heavy(adapted))
        if use_structured and structured == "relaxed":
            adapted, moved = relax_enums(adapted)
            audit["enums_moved_to_description"] = moved
        if use_structured:
            output_config["format"] = {"type": "json_schema", "schema": adapted}
            audit["structured_output"] = True
        else:
            user_text = user_text + PROMPT_JSON_FALLBACK.format(schema=json.dumps(schema, ensure_ascii=False))
            audit["prompt_json_fallback"] = True
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": int(max_tokens),
        "messages": [{"role": "user", "content": user_text}],
        "output_config": output_config,
    }
    if parsed.get("system"):
        params["system"] = parsed["system"]
    return params, audit


# --------------------------------------------------------------------------------------
# export
# --------------------------------------------------------------------------------------

def load_id_filter(path: str | None) -> set[str] | None:
    if not path:
        return None
    ids = set()
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        value = line.strip().split(",")[0].strip().strip('"')
        if value and value.lower() != "record_id":
            ids.add(value)
    return ids


def cmd_export(args: argparse.Namespace) -> dict[str, Any]:
    if not args.model:
        args.model = default_model_for_stage(args.stage)
    if args.effort not in ALLOWED_EFFORTS:
        raise SystemExit(f"--effort must be one of {sorted(ALLOWED_EFFORTS)}")
    if "latest" in args.model.lower():
        raise SystemExit("Unpinned 'latest' aliases are not allowed for analytical runs")
    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    source_rows = read_jsonl(args.openai_batch_jsonl)
    id_filter = load_id_filter(args.ids_file)

    requests: list[dict[str, Any]] = []
    id_map: dict[str, str] = {}
    audit_rows: list[dict[str, Any]] = []
    prompt_hashes: set[str] = set()
    schema_hashes: set[str] = set()
    removed_counter: Counter[str] = Counter()
    skipped = 0
    for line in source_rows:
        parsed = parse_openai_request_line(line)
        if id_filter is not None and parsed["record_id"] not in id_filter:
            skipped += 1
            continue
        primary_budget = int(parsed.get("primary_max_output_tokens") or 4000)
        max_tokens = int(args.max_tokens or max(args.min_max_tokens, args.max_tokens_factor * primary_budget))
        params, audit = build_anthropic_params(parsed, model=args.model, effort=args.effort, max_tokens=max_tokens, structured=args.structured)
        acid = anthropic_custom_id(parsed["custom_id"])
        if acid in id_map and id_map[acid] != parsed["custom_id"]:
            raise RuntimeError(f"custom_id hash collision for {parsed['custom_id']} and {id_map[acid]}")
        if not CUSTOM_ID_RE.match(acid):
            raise RuntimeError(f"generated custom_id is not provider compliant: {acid}")
        id_map[acid] = parsed["custom_id"]
        requests.append({"custom_id": acid, "params": params})
        prompt_hashes.add(sha256_text(parsed["system"]))
        if parsed.get("schema"):
            schema_hashes.add(sha256_text(canonical_json(parsed["schema"])))
        for item in audit["removed_schema_constraints"]:
            removed_counter[item["keyword"]] += 1
        audit_rows.append({
            "custom_id": parsed["custom_id"], "anthropic_custom_id": acid, "record_id": parsed["record_id"],
            "user_prompt_sha256": sha256_text(parsed["user"]), "system_prompt_sha256": sha256_text(parsed["system"]),
            "primary_model": parsed.get("primary_model"), "primary_reasoning_effort": parsed.get("primary_reasoning_effort"),
            "primary_max_output_tokens": parsed.get("primary_max_output_tokens"), "max_tokens": max_tokens,
            "structured_output": audit["structured_output"], "prompt_json_fallback": audit["prompt_json_fallback"],
            "removed_schema_constraints": len(audit["removed_schema_constraints"]),
            "enums_moved_to_description": audit["enums_moved_to_description"],
        })

    n = write_jsonl(out / "anthropic_batch_requests.jsonl", requests)
    write_json(out / "custom_id_map.json", id_map)
    write_jsonl(out / "export_audit.jsonl", audit_rows)
    manifest = {
        "tool_version": TOOL_VERSION,
        "created_utc": _now(),
        "stage": args.stage,
        "source_openai_batch_jsonl": str(args.openai_batch_jsonl),
        "source_sha256": sha256_file(args.openai_batch_jsonl),
        "source_requests": len(source_rows),
        "exported_requests": n,
        "skipped_by_id_filter": skipped,
        "ids_file": args.ids_file,
        "ids_file_sha256": sha256_file(args.ids_file) if args.ids_file else None,
        "secondary_model": args.model,
        "secondary_model_is_stage_default": args.model == default_model_for_stage(args.stage),
        "secondary_effort": args.effort,
        "structured_mode": args.structured,
        "structured_requests": sum(1 for r in audit_rows if r["structured_output"]),
        "prompt_json_fallback_requests": sum(1 for r in audit_rows if r["prompt_json_fallback"]),
        # relaxed: allowed values in the descriptions instead of the grammar (schemas above the grammar bounds)
        "relaxed_enum_requests": sum(1 for r in audit_rows if r["enums_moved_to_description"]),
        "removed_schema_constraints_by_keyword": dict(removed_counter),
        "system_prompt_hashes": sorted(prompt_hashes),
        "schema_hashes": sorted(schema_hashes),
        "requests_sha256": sha256_file(out / "anthropic_batch_requests.jsonl"),
        "git_revision": git_revision(Path(__file__).resolve().parent),
        "independence_rule": "secondary coder receives the primary request verbatim and never the primary output",
    }
    write_json(out / "export_manifest.json", manifest)
    print(json.dumps({k: manifest[k] for k in ["stage", "exported_requests", "skipped_by_id_filter", "secondary_model", "secondary_effort", "structured_requests", "relaxed_enum_requests", "prompt_json_fallback_requests", "removed_schema_constraints_by_keyword"]}, indent=2))
    return manifest


# --------------------------------------------------------------------------------------
# submit / status / download (network)
# --------------------------------------------------------------------------------------

def chunk_requests(requests: list[dict[str, Any]], max_requests: int = MAX_REQUESTS_PER_BATCH, max_bytes: int = MAX_BATCH_BYTES) -> list[list[dict[str, Any]]]:
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    size = 0
    for req in requests:
        b = len(json.dumps(req, ensure_ascii=False).encode("utf-8"))
        if b > max_bytes:
            raise ValueError(f"single request {req.get('custom_id')} exceeds batch byte limit")
        if current and (len(current) >= max_requests or size + b > max_bytes):
            chunks.append(current)
            current, size = [], 0
        current.append(req)
        size += b
    if current:
        chunks.append(current)
    return chunks


def _client():
    try:
        import anthropic  # type: ignore
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise SystemExit("The 'anthropic' package is required: python -m pip install anthropic") from exc
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise SystemExit("ANTHROPIC_API_KEY is not set")
    return anthropic.Anthropic()


def cmd_submit(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.output_dir)
    requests = read_jsonl(out / "anthropic_batch_requests.jsonl")
    chunks = chunk_requests(requests)
    plan = {
        "requests": len(requests),
        "batch_count": len(chunks),
        "approx_bytes": sum(len(json.dumps(r, ensure_ascii=False).encode("utf-8")) for r in requests),
        "approx_input_tokens_at_2_5_chars_per_token": int(sum(len(json.dumps(r["params"], ensure_ascii=False)) for r in requests) / 2.5),
    }
    if args.dry_run:
        print(json.dumps({"dry_run": True, **plan}, indent=2))
        return plan
    ids_path = out / "anthropic_batch_ids.json"
    if ids_path.exists() and not args.force:
        raise SystemExit(f"{ids_path} exists; refusing to resubmit (use --force deliberately)")
    client = _client()
    batch_ids = []
    for i, chunk in enumerate(chunks, 1):
        batch = client.messages.batches.create(requests=chunk)
        batch_ids.append({"batch_id": batch.id, "part": i, "requests": len(chunk), "created_utc": _now()})
        print(f"submitted part {i}/{len(chunks)}: {batch.id} ({len(chunk)} requests)")
    write_json(ids_path, {"submitted_utc": _now(), "batches": batch_ids, **plan})
    return {"batches": batch_ids}


def cmd_status(args: argparse.Namespace) -> list[dict[str, Any]]:
    out = Path(args.output_dir)
    info = json.loads((out / "anthropic_batch_ids.json").read_text(encoding="utf-8"))
    client = _client()
    rows = []
    for b in info["batches"]:
        batch = client.messages.batches.retrieve(b["batch_id"])
        counts = getattr(batch, "request_counts", None)
        rows.append({
            "batch_id": batch.id,
            "processing_status": getattr(batch, "processing_status", None),
            "request_counts": counts.model_dump() if hasattr(counts, "model_dump") else counts,
        })
    print(json.dumps(rows, indent=2, default=str))
    return rows


def _result_type(row: dict[str, Any]) -> str:
    return str((row.get("result") or {}).get("type") or "")


def cmd_download(args: argparse.Namespace) -> int:
    out = Path(args.output_dir)
    ids_path = out / "anthropic_batch_ids.json"
    client = _client()
    target = out / "anthropic_batch_results_raw.jsonl"
    max_rounds = int(getattr(args, "resend_rounds", DEFAULT_RESEND_ROUNDS) or 0)
    while True:
        info = json.loads(ids_path.read_text(encoding="utf-8"))
        rows: list[tuple[int, dict[str, Any]]] = []
        index: dict[str, int] = {}
        superseded: list[dict[str, Any]] = []
        for b in info["batches"]:
            rnd = int(b.get("resend_round") or 0)
            while True:
                batch = client.messages.batches.retrieve(b["batch_id"])
                if getattr(batch, "processing_status", None) == "ended":
                    break
                if not args.wait:
                    raise SystemExit(f"batch {b['batch_id']} not ended yet; rerun with --wait or later")
                time.sleep(args.poll_seconds)
            for result in client.messages.batches.results(b["batch_id"]):
                row = json.loads(result.model_dump_json())
                cid = str(row.get("custom_id") or "")
                pos = index.get(cid)
                if pos is not None and rnd > rows[pos][0] and _result_type(rows[pos][1]) in UNFINISHED_RESULT_TYPES:
                    superseded.append(rows[pos][1])  # a resent request: the new result replaces the expired one
                    rows[pos] = (rnd, row)
                    continue
                if cid and pos is None:
                    index[cid] = len(rows)
                rows.append((rnd, row))  # a duplicate within the same round stays visible to convert
        unfinished = [cid for cid, pos in index.items() if _result_type(rows[pos][1]) in UNFINISHED_RESULT_TYPES]
        done_rounds = max((int(b.get("resend_round") or 0) for b in info["batches"]), default=0)
        if not (unfinished and args.wait and done_rounds < max_rounds):
            break
        req_path = out / "anthropic_batch_requests.jsonl"
        manifest_path = out / "export_manifest.json"
        if manifest_path.exists():
            want = json.loads(manifest_path.read_text(encoding="utf-8")).get("requests_sha256")
            if want and want != sha256_file(req_path):
                raise SystemExit(f"{req_path} changed since the export; the {len(unfinished)} unfinished requests are not resent")
        todo = set(unfinished)
        requests = [r for r in read_jsonl(req_path) if r.get("custom_id") in todo]
        for chunk in chunk_requests(requests):
            batch = client.messages.batches.create(requests=chunk)
            info["batches"].append({"batch_id": batch.id, "part": len(info["batches"]) + 1, "requests": len(chunk),
                                    "created_utc": _now(), "resend_round": done_rounds + 1})
            # recorded before the wait: an interrupted download resumes with this batch instead of sending again
            write_json(ids_path, info)
        print(f"resend round {done_rounds + 1}: {len(requests)} expired/cancelled request(s) sent again")
    n = write_jsonl(target, [row for _, row in rows])
    sup_path = out / "anthropic_batch_results_superseded.jsonl"
    if superseded:
        write_jsonl(sup_path, superseded)
    elif sup_path.exists():
        sup_path.unlink()
    left = [cid for cid, pos in index.items() if _result_type(rows[pos][1]) in UNFINISHED_RESULT_TYPES]
    print(f"downloaded {n} results -> {target}" + (f"; {len(superseded)} expired result(s) replaced by a resend" if superseded else "")
          + (f"; {len(left)} still expired/cancelled (quarantined at convert)" if left else ""))
    return n


# --------------------------------------------------------------------------------------
# convert
# --------------------------------------------------------------------------------------

def _json_object_from_text(text: str) -> tuple[Any, bool]:
    """Parse the answer; for prompt-JSON answers also accept a fenced block or text around one object.
    Returns (parsed, extracted) - extracted is True when anything around the object was dropped."""
    try:
        return json.loads(text), False
    except json.JSONDecodeError:
        pass
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    candidate = fenced.group(1) if fenced else text[text.find("{"): text.rfind("}") + 1] if "{" in text and "}" in text else ""
    if candidate:
        return json.loads(candidate), True  # raises JSONDecodeError when this is no JSON either
    raise json.JSONDecodeError("no JSON object in the answer", text, 0)


def _message_text(message: dict[str, Any]) -> str:
    return "\n".join(
        str(block.get("text") or "")
        for block in message.get("content") or []
        if isinstance(block, dict) and block.get("type") == "text"
    ).strip()


def convert_results(
    raw_results: list[dict[str, Any]],
    id_map: dict[str, str],
    *,
    secondary_model: str,
    price_in: float | None = None,
    price_out: float | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    quarantine: list[dict[str, Any]] = []
    result_types: Counter[str] = Counter()
    stop_reasons: Counter[str] = Counter()
    returned_models: Counter[str] = Counter()
    usage_in = usage_out = cache_read = cache_write = 0
    extracted_from_text = 0
    cost_total = 0.0
    cost_known = secondary_model in BATCH_PRICE_PER_MTOK
    seen: set[str] = set()
    for row in raw_results:
        acid = str(row.get("custom_id") or "")
        original = id_map.get(acid)
        result = row.get("result") or {}
        rtype = str(result.get("type") or "unknown")
        result_types[rtype] += 1
        if original is None:
            quarantine.append({"anthropic_custom_id": acid, "reason": "unknown_custom_id"})
            continue
        if original in seen:
            quarantine.append({"custom_id": original, "reason": "duplicate_result"})
            continue
        seen.add(original)
        if rtype != "succeeded":
            quarantine.append({"custom_id": original, "reason": f"result_{rtype}", "error": result.get("error")})
            continue
        message = result.get("message") or {}
        stop = str(message.get("stop_reason") or "")
        stop_reasons[stop] += 1
        returned_models[str(message.get("model") or "")] += 1
        usage = message.get("usage") or {}
        usage_in += int(usage.get("input_tokens") or 0)
        usage_out += int(usage.get("output_tokens") or 0)
        cache_read += int(usage.get("cache_read_input_tokens") or 0)
        cache_write += int(usage.get("cache_creation_input_tokens") or 0)
        request_cost = request_batch_cost(str(message.get("model") or secondary_model), usage)
        if request_cost is None:
            request_cost = request_batch_cost(secondary_model, usage)
        if request_cost is not None:
            cost_total += request_cost
        if stop not in {"end_turn", "stop_sequence"}:
            quarantine.append({"custom_id": original, "reason": f"stop_reason_{stop or 'missing'}", "usage": usage})
            continue
        text = _message_text(message)
        try:
            parsed, extracted = _json_object_from_text(text)
            extracted_from_text += int(extracted)
        except json.JSONDecodeError as exc:
            quarantine.append({"custom_id": original, "reason": "invalid_json", "error": str(exc), "text_head": text[:300]})
            continue
        if not isinstance(parsed, dict):
            quarantine.append({"custom_id": original, "reason": "json_not_object"})
            continue
        converted.append({
            "custom_id": original,
            "response": {
                "status_code": 200,
                "body": {
                    "id": message.get("id"),
                    "object": "response",
                    "provider": "anthropic",
                    "model": message.get("model"),
                    "configured_model": secondary_model,
                    "stop_reason": stop,
                    "usage": usage,
                    "output_text": json.dumps(parsed, ensure_ascii=False),
                },
            },
        })
    missing = sorted(set(id_map.values()) - seen)
    for original in missing:
        quarantine.append({"custom_id": original, "reason": "missing_result"})
    cost = None
    if price_in is not None and price_out is not None:
        # explicit override: flat prices, cache tokens counted as input
        cost = round((usage_in + cache_read + cache_write) / 1e6 * price_in + usage_out / 1e6 * price_out, 2)
    elif cost_known:
        cost = round(cost_total, 2)
    report = {
        "tool_version": TOOL_VERSION,
        "converted_utc": _now(),
        "secondary_model_configured": secondary_model,
        "returned_model_ids": dict(returned_models),
        "returned_model_differs_from_configured": any(m and m != secondary_model for m in returned_models),
        "requests_expected": len(id_map),
        "results_received": len(raw_results),
        "converted": len(converted),
        "quarantined": len(quarantine),
        "json_extracted_from_text": extracted_from_text,
        "quarantine_reasons": dict(Counter(q["reason"] for q in quarantine)),
        "result_types": dict(result_types),
        "stop_reasons": dict(stop_reasons),
        "usage_tokens": {"input": usage_in, "output": usage_out, "cache_read": cache_read, "cache_write": cache_write},
        "indicative_cost_usd_cache_priced_as_input": cost,
    }
    return converted, quarantine, report


def cmd_convert(args: argparse.Namespace) -> dict[str, Any]:
    out = Path(args.output_dir)
    id_map = json.loads((out / "custom_id_map.json").read_text(encoding="utf-8"))
    raw_path = Path(args.raw_results) if args.raw_results else out / "anthropic_batch_results_raw.jsonl"
    manifest_path = out / "export_manifest.json"
    model = args.model
    if not model and manifest_path.exists():
        model = json.loads(manifest_path.read_text(encoding="utf-8")).get("secondary_model")
    if not model:
        raise SystemExit("secondary model unknown: pass --model or keep export_manifest.json in --output-dir")
    converted, quarantine, report = convert_results(read_jsonl(raw_path), id_map, secondary_model=model, price_in=args.price_in, price_out=args.price_out)
    write_jsonl(out / "secondary_quarantine.jsonl", quarantine)
    report["raw_results_sha256"] = sha256_file(raw_path)
    write_json(out / "secondary_conversion_report.json", report)
    print(json.dumps(report, indent=2))
    conv_path = out / "secondary_responses_openai_compatible.jsonl"
    credit = [q for q in quarantine if "credit balance" in json.dumps(q.get("error") or "", ensure_ascii=False).lower()]
    if (not converted and quarantine) or credit:
        # A/B run 09.11.2026: every answer of a stage came back "errored"; the empty converted file marked the
        # stage as done, the import then wrote empty masters and the agreement compared 0 records. Without a
        # single usable answer the stage stays open: no converted file, a clear stop with the first API error.
        # S500 18.11.2026 (Phase-3 RQ1: "credit balance is too low" for all 43): the batch ids stayed, so a restart
        # downloaded the same errored batch and stopped again. The stage's batch files now move aside, and the next
        # start sends the stage again (errored requests are not billed). A credit error in only some answers keeps
        # the stage open too, so no stage is counted with answers missing for lack of credit.
        if conv_path.exists():
            conv_path.unlink()
        aside = out / f"_errored_{_dt.datetime.now(_dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        aside.mkdir(parents=True, exist_ok=True)
        moved = []
        for name in ("anthropic_batch_ids.json", "anthropic_batch_results_superseded.jsonl"):
            if (out / name).exists():
                (out / name).rename(aside / name); moved.append(name)
        if raw_path.parent.resolve() == out.resolve() and raw_path.exists():
            raw_path.rename(aside / raw_path.name); moved.append(raw_path.name)
        for name in ("secondary_quarantine.jsonl", "secondary_conversion_report.json"):
            if (out / name).exists():
                (aside / name).write_bytes((out / name).read_bytes())
        first = next((q.get("error") for q in quarantine if q.get("error")), None)
        raise SystemExit(f"No usable Claude answer: {len(quarantine)} of {report.get('results_received')} quarantined "
                         f"({report.get('quarantine_reasons')}){f', {len(credit)} for lack of credit' if credit else ''}. "
                         f"First API error: {json.dumps(first, ensure_ascii=False)[:600]}. "
                         f"The stage stays open; its batch files ({', '.join(moved) or 'none'}) moved to {aside}; "
                         f"the next start sends the stage again"
                         + (" (top up the Anthropic credit first: console.anthropic.com, Plans & Billing)." if credit else "."))
    write_jsonl(conv_path, converted)
    if quarantine and args.fail_on_quarantine:
        raise SystemExit(f"{len(quarantine)} quarantined results; see secondary_quarantine.jsonl")
    return report


# --------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)

    ex = sub.add_parser("export", help="convert primary OpenAI batch requests to Anthropic batch requests")
    ex.add_argument("--openai-batch-jsonl", required=True)
    ex.add_argument("--stage", required=True, choices=["phase1", "phase2", "phase3_rq1", "phase3_rq2", "phase3_rq3"])
    ex.add_argument("--output-dir", required=True)
    ex.add_argument("--ids-file", help="optional record_id list (txt/csv first column) restricting the export")
    ex.add_argument("--model", default=None, help="pinned Claude model; default is tier-matched per stage: " + ", ".join(f"{k}={v}" for k, v in STAGE_DEFAULT_MODELS.items()))
    ex.add_argument("--effort", default=DEFAULT_EFFORT)
    ex.add_argument("--max-tokens", type=int, default=None, help="fixed max_tokens; default = max(min, factor*primary budget)")
    ex.add_argument("--min-max-tokens", type=int, default=16000)
    ex.add_argument("--max-tokens-factor", type=float, default=3.0, help="adaptive thinking counts toward max_tokens")
    ex.add_argument("--structured", choices=["auto", "on", "relaxed", "off"], default=os.getenv("CTIPEDIA_XMODEL_STRUCTURED", "auto"),
                    help="auto: grammar, allowed values in descriptions above the grammar bounds; relaxed: always so; on: full grammar; "
                         "off: schema in the prompt (env CTIPEDIA_XMODEL_STRUCTURED)")

    sb = sub.add_parser("submit", help="create Anthropic message batches (network)")
    sb.add_argument("--output-dir", required=True)
    sb.add_argument("--dry-run", action="store_true")
    sb.add_argument("--force", action="store_true")

    st = sub.add_parser("status", help="show batch status (network)")
    st.add_argument("--output-dir", required=True)

    dl = sub.add_parser("download", help="download batch results (network)")
    dl.add_argument("--output-dir", required=True)
    dl.add_argument("--wait", action="store_true")
    dl.add_argument("--poll-seconds", type=int, default=60)
    dl.add_argument("--resend-rounds", type=int, default=DEFAULT_RESEND_ROUNDS, help="with --wait: send expired/cancelled requests again, up to this many rounds")

    cv = sub.add_parser("convert", help="convert Anthropic results to the pipeline's import format")
    cv.add_argument("--output-dir", required=True)
    cv.add_argument("--raw-results")
    cv.add_argument("--model")
    cv.add_argument("--price-in", type=float)
    cv.add_argument("--price-out", type=float)
    cv.add_argument("--fail-on-quarantine", action="store_true")

    args = ap.parse_args(argv)
    {"export": cmd_export, "submit": cmd_submit, "status": cmd_status, "download": cmd_download, "convert": cmd_convert}[args.command](args)


if __name__ == "__main__":
    main()
