#!/usr/bin/env python3
"""No-API self-test for the cross-model second coder and agreement evaluation."""
from __future__ import annotations

import json
import random
import tempfile
from pathlib import Path

import numpy as np
from openpyxl import Workbook

import claude_second_coder as csc
import evaluate_cross_model_agreement as xm
from slr_core import build_batch_jsonl, build_openai_responses_request


def _schemas() -> dict[str, dict]:
    from phase1_screen_tka_v5_8 import phase1_schema
    from phase2_fulltext_gate_v2_budgeted import phase2_schema
    import phase3_extract_rq1_definitions as r1
    import phase3_extract_rq2_process_instances as r2
    import phase3_extract_rq3_field_evolution as r3
    return {"phase1": phase1_schema(), "phase2": phase2_schema(), "rq1": r1.schema(), "rq2": r2.schema(), "rq3": r3.schema()}


def test_schema_adaptation() -> None:
    for name, schema in _schemas().items():
        adapted, removed = csc.adapt_schema_for_anthropic(schema)
        text = json.dumps(adapted)
        for kw in csc.UNSUPPORTED_SCHEMA_KEYWORDS:
            assert f'"{kw}"' not in text, (name, kw)
        complexity = csc.schema_complexity(adapted)
        assert csc.structured_output_supported(complexity), (name, complexity)
        assert adapted != {} and isinstance(removed, list)
        # A/B run 09.11.2026: a type list combined with an enum is refused by the API -> anyOf form
        def typed_enums(node):
            if isinstance(node, dict):
                return (1 if isinstance(node.get("type"), list) and "enum" in node else 0) + sum(typed_enums(v) for v in node.values())
            return sum(typed_enums(v) for v in node) if isinstance(node, list) else 0
        assert typed_enums(adapted) == 0, name
        import jsonschema
        jsonschema.Draft202012Validator.check_schema(adapted)
        # the grammar bound: Phase 1/2 keep their enums in the grammar, the Phase-3 schemas (RQ1 was refused with
        # "The compiled grammar is too large") carry the allowed values in the descriptions
        params, audit = csc.build_anthropic_params({"schema": schema, "user": "u", "system": "s"}, model="claude-sonnet-5-5",
                                                   effort="medium", max_tokens=1000, structured="auto")
        if name in ("phase1", "phase2"):
            sent = params["output_config"]["format"]["schema"]
            assert audit["structured_output"] and not audit["prompt_json_fallback"], name
            assert audit["enums_moved_to_description"] == 0 and csc.enum_load(sent)["enum_nodes"] > 0, name
        else:
            # RQ1 was refused even with every enum in the descriptions: the Phase-3 schemas go into the prompt
            assert "format" not in params["output_config"] and audit["prompt_json_fallback"], name
            assert "[OUTPUT FORMAT]" in params["messages"][0]["content"] and '"enum"' in params["messages"][0]["content"], name
            relaxed, audit_r = csc.build_anthropic_params({"schema": schema, "user": "u", "system": "s"}, model="claude-sonnet-5-5",
                                                          effort="medium", max_tokens=1000, structured="relaxed")
            assert audit_r["enums_moved_to_description"] > 0 and "Allowed values: " in json.dumps(relaxed["output_config"]["format"]), name
    # the anyOf form keeps the meaning: null and a listed code pass, an unknown code does not
    import jsonschema
    p1 = csc.adapt_schema_for_anthropic(_schemas()["phase1"])[0]
    node = p1["properties"]["screening"]["properties"]["exclude_code"]
    jsonschema.validate(None, node)
    jsonschema.validate("EX1", node)
    try:
        jsonschema.validate("EX99", node)
        raise AssertionError("an unknown exclusion code must not validate")
    except jsonschema.ValidationError:
        pass


def test_export_and_convert_roundtrip(tmp: Path) -> None:
    schemas = _schemas()
    long_rid = "01784_cyber_threat_intelligence_for_security_decision_making_a_review_and_research_age"
    entries = [
        (long_rid, build_openai_responses_request("SYS-P1", "USER-P1 " + long_rid, "phase1", schemas["phase1"], "gpt-5.6-luna", max_output_tokens=3500)),
        ("r2", build_openai_responses_request("SYS-P1", "USER-P1 r2", "phase1", schemas["phase1"], "gpt-5.6-luna", max_output_tokens=3500)),
        ("r3", build_openai_responses_request("SYS-P1", "USER-P1 r3", "phase1", schemas["phase1"], "gpt-5.6-luna", max_output_tokens=3500)),
    ]
    src = tmp / "phase1_openai_batch.jsonl"
    build_batch_jsonl(entries, src)
    out = tmp / "claude_phase1"
    ns = type("A", (), dict(openai_batch_jsonl=str(src), stage="phase1", output_dir=str(out), ids_file=None, model=None,
                            effort="medium", max_tokens=None, min_max_tokens=16000, max_tokens_factor=3.0, structured="auto"))
    manifest = csc.cmd_export(ns)
    assert manifest["exported_requests"] == 3
    # tier-matched default: Phase 1 (gpt-5.6-luna) -> Haiku 5.5, Phase 2/3 (gpt-5.6-terra) -> Sonnet 5.5
    assert manifest["secondary_model"] == "claude-haiku-5-5" and manifest["secondary_model_is_stage_default"]
    assert {csc.default_model_for_stage(s) for s in ["phase2", "phase3_rq1", "phase3_rq2", "phase3_rq3"]} == {"claude-sonnet-5-5"}
    # Haiku long-prompt tier is applied per request (> 100k prompt tokens incl. cache)
    short = csc.request_batch_cost("claude-haiku-5-5", {"input_tokens": 100_000, "output_tokens": 1_000})
    long = csc.request_batch_cost("claude-haiku-5-5", {"input_tokens": 90_000, "cache_read_input_tokens": 20_000, "output_tokens": 1_000})
    assert abs(short - (0.1 * 0.05 + 0.001 * 0.25)) < 1e-9 and abs(long - (0.11 * 0.25 + 0.001 * 1.25)) < 1e-9
    reqs = csc.read_jsonl(out / "anthropic_batch_requests.jsonl")
    idmap = json.loads((out / "custom_id_map.json").read_text())
    for r in reqs:
        assert csc.CUSTOM_ID_RE.match(r["custom_id"])
        p = r["params"]
        assert p["system"] == "SYS-P1" and p["messages"][0]["content"].startswith("USER-P1")
        assert p["model"] == "claude-haiku-5-5"
        assert p["output_config"]["effort"] == "medium" and p["output_config"]["format"]["type"] == "json_schema"
        assert p["max_tokens"] == 16000
    assert set(idmap.values()) == {long_rid, "r2", "r3"}
    # independence / verbatim rule: user prompts are byte-identical to the primary requests
    src_users = {cid: body["input"][1]["content"][0]["text"] for cid, body in entries}
    for r in reqs:
        assert r["params"]["messages"][0]["content"] == src_users[idmap[r["custom_id"]]]

    # dry-run submit performs no network call
    csc.cmd_submit(type("S", (), dict(output_dir=str(out), dry_run=True, force=False)))

    # submit/status/download code paths against an in-memory fake client (no network)
    class _Obj:
        def __init__(self, **kw):
            self.__dict__.update(kw)
        def model_dump_json(self):
            return json.dumps(self.payload)
    class _Batches:
        def __init__(self):
            self.created = []
        def create(self, requests):
            self.created.append(requests)
            return _Obj(id=f"msgbatch_{len(self.created)}")
        def retrieve(self, batch_id):
            return _Obj(id=batch_id, processing_status="ended", request_counts={"succeeded": 3})
        def results(self, batch_id):
            for req in self.created[0]:
                yield _Obj(payload={"custom_id": req["custom_id"], "result": {"type": "errored", "error": {"type": "test"}}})
    fake = _Obj(messages=_Obj(batches=_Batches()))
    original_client = csc._client
    csc._client = lambda: fake
    try:
        csc.cmd_submit(type("S", (), dict(output_dir=str(out), dry_run=False, force=False)))
        assert (out / "anthropic_batch_ids.json").exists() and len(fake.messages.batches.created[0]) == 3
        csc.cmd_status(type("T", (), dict(output_dir=str(out))))
        assert csc.cmd_download(type("D", (), dict(output_dir=str(out), wait=False, poll_seconds=1))) == 3
        try:
            csc.cmd_submit(type("S", (), dict(output_dir=str(out), dry_run=False, force=False)))
        except SystemExit:
            pass
        else:
            raise AssertionError("resubmission without --force must be refused")
    finally:
        csc._client = original_client
    # every answer errored: the stage stays open (no converted file), the report and quarantine are written
    try:
        csc.cmd_convert(type("C", (), dict(output_dir=str(out), raw_results=None, model=None, price_in=None, price_out=None, fail_on_quarantine=False)))
    except SystemExit as exc:
        assert "No usable Claude answer" in str(exc), exc
    else:
        raise AssertionError("a stage without a single usable answer must stop")
    assert not (out / "secondary_responses_openai_compatible.jsonl").exists()
    assert json.loads((out / "secondary_conversion_report.json").read_text(encoding="utf-8"))["quarantine_reasons"] == {"result_errored": 3}
    # S500 18.11.2026: the stage's batch files move aside, so the next start submits the stage again
    aside = sorted(out.glob("_errored_*"))
    assert len(aside) == 1 and (aside[0] / "anthropic_batch_ids.json").exists() and (aside[0] / "anthropic_batch_results_raw.jsonl").exists()
    assert not (out / "anthropic_batch_ids.json").exists() and not (out / "anthropic_batch_results_raw.jsonl").exists()
    # a credit error in only some answers keeps the stage open as well (no stage counted with answers missing)
    credit_out = tmp / "credit_partial"
    credit_out.mkdir()
    for name in ("custom_id_map.json", "export_manifest.json"):
        (credit_out / name).write_bytes((out / name).read_bytes())
    cid = sorted(idmap)
    ok = {"type": "succeeded", "message": {"id": "m", "model": "claude-haiku-5-5", "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1},
                                           "content": [{"type": "text", "text": json.dumps({"record_id": idmap[cid[0]], "screening": {"decision": "maybe_fulltext", "exclude_code": None}})}]}}
    low = {"type": "errored", "error": {"type": "error", "error": {"type": "invalid_request_error",
                                                                   "message": "Your credit balance is too low to access the Anthropic API."}}}
    csc.write_jsonl(credit_out / "anthropic_batch_results_raw.jsonl", [{"custom_id": cid[0], "result": ok}] + [{"custom_id": c, "result": low} for c in cid[1:]])
    (credit_out / "anthropic_batch_ids.json").write_text("{}", encoding="utf-8")
    try:
        csc.cmd_convert(type("C", (), dict(output_dir=str(credit_out), raw_results=None, model=None, price_in=None, price_out=None, fail_on_quarantine=False)))
        raise AssertionError("a credit error must keep the stage open")
    except SystemExit as exc:
        assert "lack of credit" in str(exc) and "Plans & Billing" in str(exc), exc
    assert not (credit_out / "secondary_responses_openai_compatible.jsonl").exists() and not (credit_out / "anthropic_batch_ids.json").exists()

    inv = {v: k for k, v in idmap.items()}
    good = {"record_id": long_rid, "screening": {"decision": "maybe_fulltext", "exclude_code": None}}
    raw = [
        {"custom_id": inv[long_rid], "result": {"type": "succeeded", "message": {"id": "msg_1", "model": "claude-haiku-5-5", "stop_reason": "end_turn",
            "usage": {"input_tokens": 1000, "output_tokens": 500},
            "content": [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": json.dumps(good)}]}}},
        {"custom_id": inv["r2"], "result": {"type": "succeeded", "message": {"id": "msg_2", "model": "claude-haiku-5-5", "stop_reason": "max_tokens",
            "usage": {"input_tokens": 1000, "output_tokens": 16000}, "content": [{"type": "text", "text": "{\"record_id\": \"r2\", "}]}}},
    ]  # r3 missing on purpose
    converted, quarantine, report = csc.convert_results(raw, idmap, secondary_model="claude-haiku-5-5")
    assert len(converted) == 1 and converted[0]["custom_id"] == long_rid
    # prompt-JSON answers: a fenced block or a sentence around the object is accepted and counted
    assert csc._json_object_from_text('Here it is:\n```json\n{"a": 1}\n```') == ({"a": 1}, True)
    assert csc._json_object_from_text('{"a": 1}') == ({"a": 1}, False)
    assert csc._json_object_from_text('Result: {"a": {"b": 2}} done') == ({"a": {"b": 2}}, True)
    try:
        csc._json_object_from_text("no json here")
        raise AssertionError("text without an object must stay invalid_json")
    except json.JSONDecodeError:
        pass
    assert report["json_extracted_from_text"] == 0
    reasons = {q["reason"] for q in quarantine}
    assert reasons == {"stop_reason_max_tokens", "missing_result"}, reasons
    assert report["returned_model_differs_from_configured"] is False
    assert report["indicative_cost_usd_cache_priced_as_input"] == round(2000 / 1e6 * 0.05 + 16500 / 1e6 * 0.25, 2)

    # the converted line is importable by every phase parser of the existing pipeline
    from phase1_screen_tka_v5_8 import _parse_model_json_object
    from phase2_fulltext_gate_v2_budgeted import parse_model_json_object
    from phase3_rq_common import _parse_payload, _response_payloads
    assert _parse_model_json_object(converted[0])["screening"]["decision"] == "maybe_fulltext"
    p2 = {"custom_id": "phase2:" + long_rid, "response": converted[0]["response"]}
    assert parse_model_json_object(p2)["record_id"] == long_rid
    f = tmp / "conv.jsonl"
    csc.write_jsonl(f, converted)
    (cid, payload, _), = _response_payloads(f, None)
    assert cid == long_rid and _parse_payload(payload)["record_id"] == long_rid


def test_download_resends_expired(tmp: Path) -> None:
    """S500 13.11.2026 (OpenAI Phase-1 batches expired after 24 h): an expired or cancelled Message Batch request is
    sent again by download --wait; the latest result replaces it, the replaced row is kept apart, and an interrupted
    download resumes with the resend batch already recorded instead of sending again."""
    schemas = _schemas()
    entries = [(rid, build_openai_responses_request("SYS-P1", "USER-P1 " + rid, "phase1", schemas["phase1"], "gpt-5.6-luna", max_output_tokens=3500))
               for rid in ("x1", "x2", "x3")]
    src = tmp / "resend_phase1_openai_batch.jsonl"
    build_batch_jsonl(entries, src)
    ok_msg = {"id": "m", "model": "claude-haiku-5-5", "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1},
              "content": [{"type": "text", "text": "{}"}]}

    class _Obj:
        def __init__(self, **kw):
            self.__dict__.update(kw)

        def model_dump_json(self):
            return json.dumps(self.payload)

    class _Batches:
        def __init__(self, plan):
            self.created, self.plan = [], plan  # plan[i]: result type per request of batch i (default succeeded)

        def create(self, requests):
            self.created.append(requests)
            return _Obj(id=f"msgbatch_{len(self.created)}")

        def retrieve(self, batch_id):
            return _Obj(id=batch_id, processing_status="ended")

        def results(self, batch_id):
            i = int(batch_id.rsplit("_", 1)[1]) - 1
            types = self.plan[i] if i < len(self.plan) else []
            for k, req in enumerate(self.created[i]):
                rtype = types[k] if k < len(types) else "succeeded"
                res = {"type": rtype, "message": ok_msg} if rtype == "succeeded" else {"type": rtype}
                yield _Obj(payload={"custom_id": req["custom_id"], "result": res})

    original_client = csc._client
    try:
        for case, plan, rounds, expect_batches, expect_left in (
                ("resent", [["succeeded", "expired", "canceled"]], 2, 2, 0),
                ("expires_again", [["expired", "succeeded", "succeeded"], ["expired"], ["expired"]], 2, 3, 1),
                ("no_resend_rounds", [["succeeded", "expired", "succeeded"]], 0, 1, 1)):
            out = tmp / f"resend_{case}"
            csc.cmd_export(type("A", (), dict(openai_batch_jsonl=str(src), stage="phase1", output_dir=str(out), ids_file=None, model=None,
                                              effort="medium", max_tokens=None, min_max_tokens=16000, max_tokens_factor=3.0, structured="auto")))
            fake = _Obj(messages=_Obj(batches=_Batches(plan)))
            csc._client = lambda: fake
            csc.cmd_submit(type("S", (), dict(output_dir=str(out), dry_run=False, force=False)))
            n = csc.cmd_download(type("D", (), dict(output_dir=str(out), wait=True, poll_seconds=0, resend_rounds=rounds)))
            raw = csc.read_jsonl(out / "anthropic_batch_results_raw.jsonl")
            ids = json.loads((out / "anthropic_batch_ids.json").read_text(encoding="utf-8"))["batches"]
            first_unfinished = [r["custom_id"] for r, t in zip(fake.messages.batches.created[0], plan[0]) if t != "succeeded"]
            assert n == 3 and len(raw) == 3 and len(ids) == expect_batches, (case, n, len(raw), ids)
            assert sorted(r["custom_id"] for r in raw) == sorted(r["custom_id"] for r in fake.messages.batches.created[0]), case
            assert sum(1 for r in raw if r["result"]["type"] != "succeeded") == expect_left, (case, raw)
            if expect_batches > 1:
                assert [r["custom_id"] for r in fake.messages.batches.created[1]] == first_unfinished, case
                assert [b.get("resend_round") for b in ids[1:]] == list(range(1, expect_batches)), case
                assert (out / "anthropic_batch_results_superseded.jsonl").exists(), case
            else:
                assert not (out / "anthropic_batch_results_superseded.jsonl").exists(), case
            # rerun (interrupted after the resend was recorded): nothing is sent again, the same results come back
            before = len(fake.messages.batches.created)
            csc.cmd_download(type("D", (), dict(output_dir=str(out), wait=True, poll_seconds=0, resend_rounds=rounds)))
            assert len(fake.messages.batches.created) == before and csc.read_jsonl(out / "anthropic_batch_results_raw.jsonl") == raw, case
            conv = csc.cmd_convert(type("C", (), dict(output_dir=str(out), raw_results=None, model=None, price_in=None, price_out=None, fail_on_quarantine=False)))
            assert conv["converted"] == 3 - expect_left and conv["quarantined"] == expect_left, (case, conv)
    finally:
        csc._client = original_client


def test_metrics_reference() -> None:
    rng = random.Random(1)
    labs = ["A", "B", "C"]
    a = [rng.choice(labs) for _ in range(300)]
    b = [x if rng.random() < 0.7 else rng.choice(labs) for x in a]
    pairs = [(str(i), x, y) for i, (x, y) in enumerate(zip(a, b))]
    res = xm.agreement_with_ci(pairs, n_boot=200)
    from evaluate_validation_agreement import cohen_kappa, krippendorff_alpha_nominal
    pp = [(x, y) for _, x, y in pairs]
    assert abs(res["cohen_kappa"] - round(cohen_kappa(pp), 4)) < 1e-4
    assert abs(res["krippendorff_alpha_nominal"] - round(krippendorff_alpha_nominal(pp), 4)) < 1e-4
    lo, hi = res["cohen_kappa_ci95"]
    assert lo < res["cohen_kappa"] < hi
    # kappa paradox example: high agreement, extreme prevalence
    pairs2 = [(str(i), "T", "T") for i in range(90)] + [(f"x{i}", "T", "F") for i in range(6)] + [(f"y{i}", "F", "F") for i in range(4)]
    r2 = xm.agreement_with_ci(pairs2, categories=["F", "T"], n_boot=0, positive="T")
    assert r2["percent_agreement"] == 0.94 and r2["cohen_kappa"] < 0.6 < r2["gwet_ac1"]
    assert abs(r2["prevalence_index"] - 0.86) < 1e-9
    # McNemar exact reference: b=10, c=2 -> p = 0.0386
    assert abs(xm.mcnemar_exact(10, 2) - 0.03857) < 1e-4


def _phase1_row(rid: str, decision: str) -> dict:
    return {"record_id": rid, "title": f"T {rid}", "screening": {"decision": decision, "exclude_code": "EX1" if decision == "exclude" else None}}


def _phase2_row(rid: str, keep: bool, routes: list[str], code: str | None) -> dict:
    return {"record_id": rid, "title": f"T {rid}", "fulltext_gate": {"S0_pass": keep or code == "EX8", "exclude_code": code},
            "routing": {"disposition": "ANALYTIC_KEEP" if keep else ("BACKGROUND_KEEP" if code == "EX8" else "EXCLUDED"), "analytic_routes": routes if keep else []}}


def _gold_workbook(path: Path, p1: dict[str, str], p2: dict[str, tuple[str, str, str]]) -> None:
    wb = Workbook()
    ws = wb.active; ws.title = "Phase1_TKA"
    ws.append(["record_id", "reviewer_phase1_decision"])
    for rid, v in p1.items():
        ws.append([rid, v])
    ws2 = wb.create_sheet("Phase2_Fulltext")
    ws2.append(["record_id", "reviewer_phase2_disposition", "reviewer_routes", "reviewer_exclusion_code"])
    for rid, (disp, routes, code) in p2.items():
        ws2.append([rid, disp, routes, code])
    wb.save(path)


def test_phase1_phase2_three_way(tmp: Path) -> None:
    rng = random.Random(7)
    truth = {f"r{i:04d}": rng.random() < 0.7 for i in range(400)}
    def noisy(p_err: float, shared: set[str]) -> dict[str, bool]:
        return {k: (not v) if (k in shared or rng.random() < p_err) else v for k, v in truth.items()}
    shared = set(rng.sample(sorted(truth), 8))  # correlated errors
    gpt, cla = noisy(0.05, shared), noisy(0.07, shared)
    p_dir, s_dir = tmp / "p1_primary.jsonl", tmp / "p1_secondary.jsonl"
    csc.write_jsonl(p_dir, [_phase1_row(k, "maybe_fulltext" if v else "exclude") for k, v in gpt.items()])
    csc.write_jsonl(s_dir, [_phase1_row(k, "maybe_fulltext" if v else "exclude") for k, v in cla.items()])
    gold = tmp / "gold.xlsx"
    _gold_workbook(gold, {k: ("MAYBE_FULLTEXT" if v else "EXCLUDE") for k, v in list(truth.items())[:200]}, {})
    out = tmp / "xm_p1"
    args = xm.argparse.Namespace(stage="phase1", primary_jsonl=str(p_dir), secondary_jsonl=str(s_dir), output_dir=str(out), gold_xlsx=str(gold),
                                 manifest=None, population_strata_jsonl=None, formal_jsonl=None, phase1_jsonl=None, phase2_jsonl=None,
                                 human_workbooks=None, epsilon=0.2, alignment_threshold=0.3, min_support=5, bootstrap=200, seed=1)
    summary = xm.run(args)
    ag = summary["agreement"]["phase1_retain"]
    assert ag["n"] == 400 and 0.6 < ag["cohen_kappa"] < 1.0
    tw = summary["three_way_validity"]["phase1_retain"]
    assert tw["n"] == 200
    assert tw["correlated_errors"]["both_wrong"] >= 1
    # union rule (keep if either keeps) has recall >= each single model
    assert tw["rule_keep_if_either_keeps"]["recall"] >= max(tw["primary_vs_gold"]["recall"], tw["secondary_vs_gold"]["recall"]) - 1e-9
    assert (out / "cross_model_phase1_human_triage.xlsx").exists()

    # phase 2 labels and routes
    p2p = [_phase2_row("a", True, ["A1", "B"], None), _phase2_row("b", False, [], "EX2"), _phase2_row("c", False, [], "EX8")]
    p2s = [_phase2_row("a", True, ["A1"], None), _phase2_row("b", False, [], "EX2"), _phase2_row("c", True, ["B"], None)]
    pp, ss = tmp / "p2p.jsonl", tmp / "p2s.jsonl"
    csc.write_jsonl(pp, p2p); csc.write_jsonl(ss, p2s)
    args2 = xm.argparse.Namespace(**{**vars(args), "stage": "phase2", "primary_jsonl": str(pp), "secondary_jsonl": str(ss), "output_dir": str(tmp / "xm_p2"), "gold_xlsx": None})
    s2 = xm.run(args2)
    assert s2["agreement"]["phase2_routes"]["exact_set_agreement"] == round(1 / 3, 4)
    dis = csc.read_jsonl(tmp / "xm_p2" / "cross_model_phase2_disagreements.jsonl")
    assert {d["field"] for d in dis} == {"route_B", "phase2_analytic_keep", "phase2_exclude_code"}, {d["field"] for d in dis}
    assert {d["record_id"] for d in dis} == {"a", "c"}


def test_phase3_alignment(tmp: Path) -> None:
    def d(iid: str, atoms: list[str], expl: str, objs: list[str]) -> dict:
        return {"definition_instance_id": iid, "definition_text": f"CTI is {iid}", "evidence_atom_ids": atoms, "definition_explicitness": expl,
                "definition_provenance": "current_paper_statement", "A1_object": objs, "intelligence_meaning": {"locus": ["product"]}}
    prim = [{"record_id": "R1", "definition_instances": [d("R1:D001", ["A1", "A2"], "explicit", ["knowledge"]), d("R1:D002", ["A9"], "strong_implicit", ["data"])]},
            {"record_id": "R2", "definition_instances": []}]
    sec = [{"record_id": "R1", "definition_instances": [d("R1:D001", ["A2", "A1"], "strong_implicit", ["knowledge", "information"])]},
           {"record_id": "R2", "definition_instances": [d("R2:D001", ["A4"], "explicit", ["process"])]}]
    rows_p, rows_s = {r["record_id"]: r for r in prim}, {r["record_id"]: r for r in sec}
    res, dis = xm.phase3_compare(rows_p, rows_s, "rq1", threshold=0.3, n_boot=50, seed=1, min_support=1)
    assert res["instances_matched"] == 1 and res["instances_primary"] == 2 and res["instances_secondary"] == 2
    assert res["instance_match_f1"] == 0.5
    assert {x["field"] for x in dis} == {"definition_explicitness", "instance_count"}
    assert "A1_object" in res["record_level_aggregate_sensitivity"]


def test_difference_estimator_coverage() -> None:
    rng = np.random.default_rng(3)
    N_h = {"s1": 3000, "s2": 1500, "s3": 500}
    n_h = {"s1": 60, "s2": 60, "s3": 60}
    cover, errs = 0, []
    reps = 300
    for rep in range(reps):
        pop_y, pop_f, strata = {}, {}, {}
        for h, Nh in N_h.items():
            base = {"s1": 0.8, "s2": 0.4, "s3": 0.1}[h]
            for i in range(Nh):
                rid = f"{h}_{i}"
                y = rng.random() < base
                f = y if rng.random() < 0.85 else (rng.random() < 0.9)  # biased model (over-predicts positives)
                pop_y[rid], pop_f[rid], strata[rid] = float(y), float(f), h
        sample = {}
        for h, nh in n_h.items():
            ids = [r for r in strata if strata[r] == h]
            for rid in rng.choice(ids, nh, replace=False):
                sample[rid] = pop_y[rid]
        est = xm.difference_estimator(pop_f, strata, sample)
        truth = sum(pop_y.values()) / len(pop_y)
        lo, hi = est["difference_ci95"]
        cover += lo <= truth <= hi
        errs.append(est["difference_estimate"] - truth)
    assert abs(float(np.mean(errs))) < 0.01, np.mean(errs)
    assert 0.90 <= cover / reps <= 0.99, cover / reps


def test_alt_test() -> None:
    rng = random.Random(5)
    items = [f"i{k}" for k in range(120)]
    truth = {i: rng.choice(["INCLUDE", "EXCLUDE"]) for i in items}
    def noisy(p: float) -> dict[str, str]:
        return {i: (("EXCLUDE" if v == "INCLUDE" else "INCLUDE") if rng.random() < p else v) for i, v in truth.items()}
    humans3 = {"H1": noisy(0.15), "H2": noisy(0.15), "H3": noisy(0.15)}
    good_llm = noisy(0.03)
    res = xm.alternative_annotator_test(good_llm, humans3, epsilon=0.15)
    assert res["passes_alt_test"] is True, res
    bad_llm = noisy(0.45)
    assert xm.alternative_annotator_test(bad_llm, humans3, epsilon=0.15)["passes_alt_test"] is False
    two = xm.alternative_annotator_test(good_llm, {"H1": humans3["H1"], "H2": humans3["H2"]}, epsilon=0.15)
    assert two["passes_alt_test"] is False and two["note"]


def test_empty_import_review_bundle(tmp: Path) -> None:
    # A/B run 09.11.2026: a second-coder stage without answers crashed the RQ1 import in the review writer
    # (reviewer_action not among the headers of an empty sheet); an empty stage must still write its bundle
    import slr_review
    for step in ("phase3_rq1_extraction", "phase3_rq2_extraction", "phase3_rq3_extraction"):
        slr_review.write_review_artifacts([], tmp / "empty_review" / step, step_id=step, next_step="phase3_merged_master")


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        test_empty_import_review_bundle(tmp)
        test_schema_adaptation()
        test_export_and_convert_roundtrip(tmp)
        test_download_resends_expired(tmp)
        test_metrics_reference()
        test_phase1_phase2_three_way(tmp)
        test_phase3_alignment(tmp)
        test_difference_estimator_coverage()
        test_alt_test()
    print({"status": "PASS", "scope": "cross-model second coder + agreement evaluation", "api_calls": 0})


if __name__ == "__main__":
    main()
