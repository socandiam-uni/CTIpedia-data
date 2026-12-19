#!/usr/bin/env python3
from __future__ import annotations

import argparse
import copy
import hashlib
import re
from collections import Counter
from pathlib import Path
from typing import Any

from slr_core import PHASE3_ENUMS, build_batch_jsonl, canonicalize_a6_process_links, doi_norm, ensure_dir, expand_ligatures, load_jsonl, save_jsonl, sentence_boundaries, term_list, write_xlsx
from slr_models import Phase3RQ1Response
from slr_review import write_review_artifacts
from phase3_rq_common import (
    api_mode_common, cti_abbreviations_used, expand_cti_abbreviations, export_requests_common, filter_phase2_records,
    import_responses_common, load_atoms_jsonl, phase3_system_prompt, record_cti_abbreviations,
)

# prompt2: shared opening (RQ1, input), rules once in the system prompt, user message =
# record + atoms only; definition_explicitness and title_extracted are no longer model output.
# prompt3 (Codebook v4.0-rc3, L7 pilot): level typologies, unit definitions, the paper's own
# abbreviation, cell evidence for the single values A10/A11.
# prompt4 (Codebook v4.0-rc4, pilot-24 review): a definition sentence that cites another work
# is not current_paper_statement (00445); "evidence-based" in a definition is one coding
# (00359, 00027 and 00964 coded it three ways).
PROMPT_VERSION = "phase3_rq1_definitions_v4_rc4_prompt4"
# v4.1 D45: deterministic definition rules (M3) extended; the prompt is unchanged
M3_RULES_VERSION = "m3_v4_1_attribution_apposition_known_as"

# v4.0-rc2 (M2 adjudication): every controlled RQ1 axis except the closed scales
# A10/A11 carries the escape value "other" so that the J7 Other-rate audit can
# observe vocabulary gaps instead of being forced to 0 by the strict schema.
OTHER_VALUE = "other"
MEANING_ENUMS: dict[str, list[str]] = {
    "epistemic_status": ["raw_data","information","contextualized_information","knowledge","assessed_intelligence","representation","unclear",OTHER_VALUE],
    "agency": ["human_analytic_judgment","automated_inference","human_ai_hybrid","organizational_capability","unspecified",OTHER_VALUE],
    "locus": ["product","process","organization","capability_service","system_platform","representation","collection","analysis","consumer_context_relation","unspecified",OTHER_VALUE],
    "orientation": ["detection","action","decision","anticipation","learning","situational_awareness","unspecified",OTHER_VALUE],
    "necessary_conditions": ["context","validation","relevance","timeliness","consumer_fit","actionability","provenance","human_judgment","transformation_analysis","integration","none_stated",OTHER_VALUE],
    "boundary_claim": ["data_is_intelligence","information_becomes_intelligence_through_context","analysis_or_judgment_required","use_or_decision_relevance_required","consumer_context_relation_required","actionability_required","quality_conditions_required","human_judgment_required","automation_can_produce_intelligence","unclear",OTHER_VALUE],
}
MULTI_AXES = ["A1_object","A2_form","A3_subject","A4_purpose","A5_consumer","A6_process_link","A7_scope","A8_sources","A9_quality","A13_boundary"]
OTHER_AXES = MULTI_AXES + [f"intelligence_meaning.{dim}" for dim in MEANING_ENUMS]
SYSTEM_PROMPT = phase3_system_prompt("rq1", """
Extract three kinds of instances:
- definition_instances: statements that define or delimit CTI itself. A definition of a threat actor, incident response, IDS, tool, algorithm, inclusion criterion, study scope, contribution, result or of intelligence in general is not a CTI definition unless the passage explicitly defines or delimits CTI. Give every candidate a candidate_statement_type; method, tool or platform, study-scope, contribution or result and adjacent-concept statements get those types, never cti_definition. A definition of a single unit of CTI ("a piece of CTI is ...") is a candidate.
- A typology of CTI levels or types (strategic, operational, tactical, technical) is not itself a definition of CTI: record its levels in source_reported_levels of the definition it accompanies. A paper that offers only such a typology has no definition instance for it.
- intelligence_lineage_instances: claims that explicitly link CTI to another intelligence tradition or to the data-information-knowledge hierarchy.
- boundary_concept_instances: concepts that the text explicitly relates to or delimits from CTI.

Definition instances
- definition_text: the definition, copied exactly from one of the cited atoms, with the paper's own abbreviation (e.g. TI) as written.
- definition_provenance: current_paper_statement; cited_source (fill cited_source and, where stated, origin_author_year, origin_doi, origin_bib_key); composite_synthesis when the paper explicitly combines or extends a cited definition rather than repeating it; unresolved. A definition sentence that carries a citation of another work ("[2]", "(Gartner, 2013)", a footnote to a source) is cited_source or composite_synthesis, never current_paper_statement.
- is_primary: the paper's main definition.
- Code Object, Form, Purpose, Context and the meaning of intelligence. In intelligence_meaning distinguish human judgment from automated inference, decision from detection, product from process, organization or capability, and contextualized knowledge from raw data or information. A consumer-context relation is a locus only when the passage states it, never from actionability language alone.
- cell_evidence: one entry for every coded value, with dimension (the field name, e.g. A1_object, or intelligence_meaning.<dimension>), value, support_status and atom IDs; this includes the single values of A10_actionability and A11_temporality. definition_stated: the value occurs in the definition itself; context_stated: explicit supporting context elsewhere; analytically_derived: a transparent projection; absent: coded absence such as none, none_stated or unspecified, without atom IDs. A coded value without its entry invalidates the definition instance.
- source_reported_levels: CTI levels exactly as the source reports them, including technical; the adjective "technical" is a level only when the text presents it as a level, type or category.
- The value lists are closed except for the escape value other. Use other only when the passage states a characteristic on that axis that no listed value represents without distortion, never for uncertainty or absence (then use unclear, unspecified or none_stated, or leave the axis empty). Every other needs an other_notes entry (axis, a short description in the source's terms, atom IDs) besides its cell_evidence.
- A9 confidence_uncertainty is stated certainty or uncertainty of the intelligence itself; trust in a source is trusted, traceability of origin is provenance, verification status is validated_verifiable.
- "Evidence-based" (knowledge, information) in the definition itself is A9 validated_verifiable and intelligence_meaning.necessary_conditions validation, both definition_stated.
- A shared model of adversary behavior is A2 ttp, or structured_object when it is a formal machine-readable model. Published vendor or APT threat reports and security blogs are A8 osint; subscription vendor intelligence is vendor_feeds; reports on the organization's own incidents are incident_reports.
""")


def arr(vals: list[str]) -> dict[str, Any]: return {"type":"array","items":{"type":"string","enum":vals}}
def sarr() -> dict[str, Any]: return {"type":"array","items":{"type":"string"}}
def nstr() -> dict[str, Any]: return {"type":["string","null"]}


def schema() -> dict[str, Any]:
    meaning={
        "type":"object","additionalProperties":False,
        "properties":{dim:{"type":"array","items":{"type":"string","enum":vals}} for dim, vals in MEANING_ENUMS.items()},
        "required":list(MEANING_ENUMS)}
    other_note={
        "type":"object","additionalProperties":False,
        "properties":{
            "axis":{"type":"string","enum":OTHER_AXES},
            "note":{"type":"string"},
            "evidence_atom_ids":sarr(),
        },
        "required":["axis","note","evidence_atom_ids"],
    }
    cell_evidence={
        "type":"object","additionalProperties":False,
        "properties":{
            "dimension":{"type":"string"},
            "value":{"type":"string"},
            "support_status":{"type":"string","enum":["definition_stated","context_stated","analytically_derived","absent"]},
            "evidence_atom_ids":sarr(),
        },
        "required":["dimension","value","support_status","evidence_atom_ids"],
    }
    source_level={
        "type":"object","additionalProperties":False,
        "properties":{
            "level":{"type":"string","enum":PHASE3_ENUMS["source_reported_level"]},
            "attribution":{"type":"string","enum":["current_paper","cited_source"]},
            "source":nstr(),
            "evidence_atom_ids":sarr(),
        },
        "required":["level","attribution","source","evidence_atom_ids"],
    }
    definition={
        "type":"object","additionalProperties":False,
        "properties":{
            "id":{"type":"integer"},"is_primary":{"type":"boolean"},"definition_text":nstr(),
            "candidate_statement_type":{"type":"string","enum":["cti_definition","cti_boundary_definition","intelligence_definition_applied_to_cti","method_description","tool_platform_description","study_scope_or_inclusion_criteria","contribution_or_result_claim","adjacent_concept_definition","other_non_definition"]},
            "definition_provenance":{"type":"string","enum":PHASE3_ENUMS["definition_provenance"]},
            "cited_source":nstr(),"origin_bib_key":nstr(),"origin_doi":nstr(),"origin_author_year":nstr(),
            "evidence_atom_ids":sarr(),
            "A1_object":arr(PHASE3_ENUMS["A1_object"]),"A2_form":arr(PHASE3_ENUMS["A2_form"]),
            "A3_subject":arr(PHASE3_ENUMS["A3_subject"]),"A4_purpose":arr(PHASE3_ENUMS["A4_purpose"]),
            "A5_consumer":arr(PHASE3_ENUMS["A5_consumer"]),"A6_process_link":arr(PHASE3_ENUMS["A6_process_link"]),
            "A7_scope":arr(PHASE3_ENUMS["A7_scope"]),"A8_sources":arr(PHASE3_ENUMS["A8_sources"]),
            "A9_quality":arr(PHASE3_ENUMS["A9_quality"]),"A10_actionability":{"type":"string","enum":PHASE3_ENUMS["A10_actionability"]},
            "A11_temporality":{"type":"string","enum":PHASE3_ENUMS["A11_temporality"]},
            "A13_boundary":arr(PHASE3_ENUMS["A13_boundary"]),"intelligence_meaning":meaning,
            "source_reported_levels":{"type":"array","items":source_level},
            "cell_evidence":{"type":"array","items":cell_evidence},
            "other_notes":{"type":"array","items":other_note},
            "confidence":{"type":"string","enum":PHASE3_ENUMS["confidence"]},"notes":nstr(),
        },
        "required":["id","is_primary","definition_text","candidate_statement_type","definition_provenance","cited_source","origin_bib_key","origin_doi","origin_author_year","evidence_atom_ids","A1_object","A2_form","A3_subject","A4_purpose","A5_consumer","A6_process_link","A7_scope","A8_sources","A9_quality","A10_actionability","A11_temporality","A13_boundary","intelligence_meaning","source_reported_levels","cell_evidence","other_notes","confidence","notes"]}
    lineage={"type":"object","additionalProperties":False,"properties":{
        "id":{"type":"integer"},"lineage_type":{"type":"string","enum":["military_intelligence","business_intelligence","law_enforcement_intelligence","general_intelligence_cycle","data_information_knowledge_lineage","other"]},
        "term":nstr(),"claim":nstr(),"relation_to_cti":{"type":"string","enum":["origin","adaptation","contrast","extension","operationalization","unclear"]},
        "evidence_atom_ids":sarr(),"confidence":{"type":"string","enum":PHASE3_ENUMS["confidence"]},"notes":nstr()},
        "required":["id","lineage_type","term","claim","relation_to_cti","evidence_atom_ids","confidence","notes"]}
    boundary={"type":"object","additionalProperties":False,"properties":{
        "id":{"type":"integer"},"concept":{"type":"string","enum":["threat_data","threat_information","threat_knowledge","osint","security_analytics","indicators_iocs","threat_intelligence_platform","intelligence_product","other"]},
        "boundary_relation":{"type":"string","enum":["is_not_cti","subset_of_cti","input_to_cti","output_of_cti","enables_cti","overlaps_cti","contrasted_with_cti","unclear"]},
        "claim":nstr(),"evidence_atom_ids":sarr(),"confidence":{"type":"string","enum":PHASE3_ENUMS["confidence"]},"notes":nstr()},
        "required":["id","concept","boundary_relation","claim","evidence_atom_ids","confidence","notes"]}
    return {"type":"object","additionalProperties":False,"properties":{
        "record_id":{"type":"string"},
        "paper_meta":{"type":"object","additionalProperties":False,"properties":{"paper_type":{"type":"string","enum":PHASE3_ENUMS["paper_type"]},"cti_centrality":{"type":"string","enum":PHASE3_ENUMS["cti_centrality"]}},"required":["paper_type","cti_centrality"]},
        "definition_instances":{"type":"array","items":definition},
        "intelligence_lineage_instances":{"type":"array","items":lineage},
        "boundary_concept_instances":{"type":"array","items":boundary},
        "rq1_notes":nstr(),
    },"required":["record_id","paper_meta","definition_instances","intelligence_lineage_instances","boundary_concept_instances","rq1_notes"]}


def build_user_prompt(record: dict[str, Any], packet: str) -> str:
    """The user message is the packet itself: record_id, title and the RQ1 atoms."""
    del record
    return packet


# Names that count as naming CTI explicitly (term_lists.json: cti_definition_subject).
# The definition grammar below stays here; only the CTI names are shared.
_CTI_TERM = "(?:" + "|".join(re.escape(t) for t in sorted(term_list("cti_definition_subject"), key=len, reverse=True)) + ")"
_CTI_RE = re.compile(rf"(?<![a-z0-9]){_CTI_TERM}(?![a-z0-9])", re.I)
# Optional abbreviation/expansion in parentheses after the term, e.g. "Cyber threat
# intelligence (CTI) is ...". Without it the most common definition form was missed.
_ABBR = r"(?:\s*\([^)]{1,60}\))?,?"
_DEF_ADVERB = r"(?:(?:often|commonly|generally|usually|typically|frequently|broadly|best|simply|also|sometimes|instead)\s+)?"
_DEF_VERB = (
    rf"(?:(?:is|are|can\s+be|may\s+be)\s+{_DEF_ADVERB}(?:defined|understood|described|characteri[sz]ed|conceptuali[sz]ed|seen|viewed|regarded|considered|referred\s+to)\s+as"
    r"|refers\s+to|means|denotes)"
)
# A CTI name followed by one of these nouns is a modifier: the statement is about the
# platform, the sharing, the team ... and not about CTI itself (rc3, L7 pilot 00382:
# "We define threat intelligence sharing platforms as ..." was taken for a CTI definition).
_CTI_MODIFIER_HEAD = (
    r"(?:sharing|exchanges?|analysis|analyses|management|platforms?|feeds?|tools?|systems?|frameworks?|services?|"
    r"datasets?|reports?|sources?|providers?|vendors?|programs?|programmes?|teams?|analysts?|communit(?:y|ies)|"
    r"lifecycles?|life[- ]cycles?|standards?|formats?|ontolog(?:y|ies)|models?|products?|data|capabilit(?:y|ies))"
)
_DEF_GENUS = (
    r"(?:knowledge|information|data|intelligence|insights?|evidence|products?|process(?:es)?|practices?|discipline|provision|"
    r"capabilit(?:y|ies)|services?|functions?|activit(?:y|ies)|analysis|assessments?|collections?|sets?|body|forms?|"
    r"types?|kinds?|subsets?|understanding|awareness|outputs?|outcomes?|results?|terms?|concepts?|notions?|means)"
)
_DEF_PREMODIFIER = r"(?!(?:of|for|to|in|on|with|by|from|that|which|and|or|as|not|used|being)\b)[A-Za-z][\w'-]*,?\s+"
# v4.1 D45 (S500: "Gartner defined threat intelligence as ...", 00654; "Seker characterizes threat intelligence as
# ...", 00654; "Gartner considers CTI as ...", 01044): the past tense and attribution verbs followed by "as".
_ATTRIBUTION_VERB = (
    r"(?:(?:has|have|had)\s+)?(?:defined|characteri[sz]ed|described|conceptuali[sz]ed|regarded|considered|viewed|framed)"
    r"|defines?|characteri[sz]es?|describes?|conceptuali[sz]es?|regards?|considers?|views?|sees|frames?"
)
# "We define CTI as ...", "Smith et al. define CTI ...": CTI is the object of the authors' definition.
_AUTHOR_DEFINES_CTI_RE = re.compile(
    rf"(?:\bwith\s+the\s+term\s+{_CTI_TERM}\b{_ABBR}\s+we\s+{_DEF_ADVERB}refer\s+to\b|"
    rf"\bwe\s+(?:define|conceptuali[sz]e)\s+{_CTI_TERM}\b|"
    rf"\b(?:[A-Z][A-Za-z'-]+(?:\s+et\s+al\.)?|the\s+authors?)\s+(?:define|defines|defined|(?:has|have|had)\s+defined|conceptuali[sz]e|conceptuali[sz]es)\s+{_CTI_TERM}\b|"
    # an attribution verb counts only with a nominal genus after "as", as for the copula ("... considers CTI as
    # evidence-based knowledge", not "... considers CTI as important")
    rf"\b(?:[A-Z][A-Za-z'-]+(?:\s+et\s+al\.)?|the\s+authors?|they|we)\s+(?:{_ATTRIBUTION_VERB})\s+{_CTI_TERM}\b{_ABBR}\s+as\s+"
    rf"(?:(?:a|an|the|any)\s+)?(?:{_DEF_PREMODIFIER}){{0,4}}{_DEF_GENUS}\b)"
    rf"(?!{_ABBR}\s+{_CTI_MODIFIER_HEAD}\b)",
    re.I,
)
# CTI as grammatical subject of a definitional verb ("CTI is defined as", "refers to", "means").
_CTI_DEFINITIONAL_VERB_RE = re.compile(
    rf"\b{_CTI_TERM}\b{_ABBR}\s+{_DEF_ADVERB}{_DEF_VERB}"
    # v4.1 D45: an apposition between the CTI name and the definitional verb (07147)
    rf"|\b{_CTI_TERM}\b{_ABBR}\s*,\s+[^,;.]{{3,150}}?(?:\([^)]{{1,60}}\))?,?\s+{_DEF_ADVERB}{_DEF_VERB}",
    re.I,
)
# v4.0-rc2 / review finding N8: a copula that assigns CTI to a nominal genus is an
# explicit definition ("CTI is evidence-based knowledge ...", Gartner; "CTI is the
# process of ..."). Explicitness describes the form of the statement, not its
# richness; a thin explicit definition stays explicit and shows its thinness in the
# axis coverage. Compositional verbs (comprises, consists of, includes, involves,
# encompasses) and evaluative, functional or negated predicates ("is important",
# "is used to", "is not merely ...") are not explicit and can only pass through
# the strong-implicit path.
_COPULA_DEFINITION_RE = re.compile(
    rf"\b{_CTI_TERM}\b"
    rf"(?!\s+(?:(?:sharing|analysis)\s+)?(?:tool|platform|system|framework|service|dataset|feed|report|source|research|study|paper|article|literature|application|software|algorithm|classifier|model|method|approach|function|product)s?\b)"
    rf"{_ABBR}\s+(?:is|are)\s+{_DEF_ADVERB}"
    rf"(?:(?:a|an|the|any)\s+)?(?:{_DEF_PREMODIFIER}){{0,4}}{_DEF_GENUS}\b",
    re.I,
)
# Strong-implicit path (M3): CTI as subject of a compositional, evaluative or characterizing
# predicate. rc3 adds predicates that say what CTI is about ("focuses on", "deals with",
# "describes" ...; L7 pilot 01791: "Cyber-threat intelligence (CTI) focuses on the
# capabilities, motivations and goals of an adversary ..."). Such statements are never
# explicit; they pass only with Object plus a substantive characteristic.
_SUBJECT_PREDICATE = (
    r"(?:is|are|consists?\s+of|comprises?|represents?|constitutes?|encompasses?|involves?|includes?|"
    r"focus(?:es|ed)?\s+on|deals?\s+with|concerns|covers?|describes?|captures?|"
    # v4.1 D45 (S500 05292 "Threat intelligence entails gathering ...", 03037 "... which centers on ...")
    r"entails?|cent(?:er|re)s?\s+on)"
)
_CTI_SUBJECT_RE = re.compile(
    rf"\b{_CTI_TERM}\b"
    rf"(?!\s+(?:(?:sharing|analysis)\s+)?(?:tool|platform|system|framework|service|dataset|feed|report|source|research|study|paper|article|literature|application|software|algorithm|classifier|model|method|approach|function|product))"
    rf"{_ABBR}\s+{_DEF_ADVERB}{_SUBJECT_PREDICATE}\b",
    re.I,
)
# A non-restrictive relative clause on a CTI name counts as CTI being the subject (rc3,
# L7 pilot 00445 "Cyber Threat Intelligence (CTI), which involves ..." and 02887 "... referred
# to as TI, which can be defined as ..."): with a definitional verb or copula + genus it is
# explicit, with any other predicate it can only pass the strong-implicit path.
_RELATIVE = rf"\b{_CTI_TERM}\b(?:\s*\([^)]{{1,60}}\))?[\"'’”]?\s*[,–—]\s*which\s+"
_CTI_RELATIVE_DEFINITION_RE = re.compile(
    rf"{_RELATIVE}(?:{_DEF_VERB}|(?:is|are)\s+{_DEF_ADVERB}(?:(?:a|an|the|any)\s+)?(?:{_DEF_PREMODIFIER}){{0,4}}{_DEF_GENUS}\b)",
    re.I,
)
_CTI_RELATIVE_SUBJECT_RE = re.compile(rf"{_RELATIVE}{_SUBJECT_PREDICATE}\b", re.I)
# A definition of one unit of CTI ("A piece of CTI generally refers to cyber-attack-related
# evidence ...", L7 pilot 00964) is a strong-implicit candidate and never explicit, because
# CTI is not the grammatical subject (rc3).
_CTI_UNIT_SUBJECT_RE = re.compile(
    rf"\b(?:a|an|each|every|one|single)\s+(?:piece|item|unit|element|instance|record|entry|bit|fragment)s?\s+of\s+{_CTI_TERM}\b{_ABBR}\s+{_DEF_ADVERB}"
    r"(?:is|are|refers?\s+to|means|denotes|consists?\s+of|comprises?|contains?|includes?|involves?|represents?|constitutes?|describes?)\b",
    re.I,
)
_CTI_APPOSITIVE_RE = re.compile(
    rf"\b(?:threat|cyber[- ]threat)\s+(?:data|information|knowledge)\b[^.;;]{{0,120}}\b(?:referred\s+to|known)\s+as\s+{_CTI_TERM}\b"
    # v4.1 D45 (S500 01044 "threat-related information better known as CTI", 04598 "situational awareness, known as
    # CTI - knowledge about cyber attacks ..."): a genus word before "known as", or the content right after it
    rf"|\b(?:{_DEF_GENUS}|awareness)\b[^.;;]{{0,60}}?\b(?:(?:better|also|commonly|often|generally)\s+)?(?:referred\s+to|known)\s+as\s+{_CTI_TERM}\b"
    rf"|\b(?:referred\s+to|known)\s+as\s+{_CTI_TERM}\b{_ABBR}\s*[–—:-]\s*(?:(?:a|an|the)\s+)?(?:{_DEF_PREMODIFIER}){{0,3}}{_DEF_GENUS}\b",
    re.I,
)
# v4.1 D45: an apposition that names the genus right after the CTI name ("CTI, the collection and analysis of
# information ..., aims to ...", 00670; "Cyber Threat Intelligence (CTI), the practice of collecting ...", 00749) and
# the participle "referring to" (05551). Both are strong-implicit candidates: CTI is not linked by a copula.
_CTI_GENUS_APPOSITION_RE = re.compile(
    rf"\b{_CTI_TERM}\b{_ABBR}\s*,\s+(?:the|a|an)\s+(?:{_DEF_PREMODIFIER}){{0,3}}"
    rf"(?:{_DEF_GENUS}|practices?|collection|acquisition|discipline|art|science|field)(?:\s+(?:and|or)\s+[A-Za-z-]+)?\s+of\b"
    rf"|\b{_CTI_TERM}\b{_ABBR}[^.;]{{0,120}}?,\s+referring\s+to\b",
    re.I,
)
# A CTI name is the grammatical subject only where it is not the object of a preposition
# ("examples of CTI include ..." was read as "CTI include", L7 pilot 01791), not the head of
# a level subtype ("Strategic threat intelligence means ...": level information, see the
# level typology rule) and not the inner part of a longer CTI name.
_NON_SUBJECT_PREFIX_RE = re.compile(
    r"(?:\b(?:of|in|into|to|for|on|upon|by|with|without|about|from|within|through|via|across|between|among|"
    r"regarding|towards?|against|over|under)\s+(?:(?:the|a|an|this|that|these|those|such|its|their|our|any|all)\s+)?"
    r"|\b(?:strategic|tactical|operational|technical)\s+(?:level\s+)?|\bcyber[\s-])$",
    re.I,
)
# Level typologies (rc3, L7 pilot 00030, 02878; Phase-2 correction of 00820): a statement
# that divides CTI into levels or types is level information for source_reported_levels of
# the paper's definition, not a definition of CTI itself.
_LEVEL_WORD = r"(?:strategic|tactical|operational|technical)"
_LEVEL_SUBTYPE_RE = re.compile(rf"\b({_LEVEL_WORD})\s+(?:level\s+)?{_CTI_TERM}\b", re.I)
_TYPOLOGY_RE = re.compile(
    rf"\b(?:types?|levels?|categor(?:y|ies)|classes|kinds?|subtypes?|sub-types?|forms?|tiers?)\s+of\s+{_CTI_TERM}\b|"
    rf"\b{_CTI_TERM}\b{_ABBR}\s+(?:(?:is|are|can\s+be|may\s+be|has\s+been|have\s+been)\s+)?{_DEF_ADVERB}(?:further\s+)?"
    r"(?:divided|classified|categori[sz]ed|grouped|split|broken\s+down|subdivided|distinguished)\s+into\b|"
    r"\b(?:two|three|four|five|several|different|various)\s+(?:types?|levels?|categor(?:y|ies)|classes|kinds?|subtypes?|tiers?)\b",
    re.I,
)
_AUTHOR_RE = re.compile(r"\b(we define|we conceptuali[sz]e|in this (?:paper|study),? we define|our definition)\b", re.I)
_INCLUSION_SCOPE_RE = re.compile(
    r"\b(?:inclusion|exclusion|eligibility|selection|screening)\s+criteria\b|"
    r"\b(?:papers?|studies|records|articles)\s+(?:were|are)\s+(?:included|excluded|selected|screened)\b|"
    r"\b(?:search\s+(?:term|string|strategy)|review\s+protocol|study\s+selection)\b",
    re.I,
)
# rc3: plural heads ("Threat intelligence sharing platforms are ...") and an author definition
# of a CTI tool ("We define threat intelligence sharing platforms as ...", L7 pilot 00382).
_TOOL_HEAD = r"(?:tool|platform|system|framework|service|dataset|feed|report|source|application|software|algorithm|classifier|model|method|approach|function)s?"
_TOOL_SUBJECT_RE = re.compile(
    rf"\b{_CTI_TERM}\b\s+(?:(?:sharing|exchange|analysis|management)\s+)?{_TOOL_HEAD}\b{_ABBR}\s+"
    r"(?:is|are|uses?|provides?|supports?|enables?|includes?|contains?|facilitates?|implements?|refers?\s+to|means)\b"
    rf"|\b(?:we|the\s+authors?|[A-Z][A-Za-z'-]+(?:\s+et\s+al\.)?)\s+(?:define|defines)\s+{_CTI_TERM}\s+(?:(?:sharing|exchange|analysis|management)\s+)?{_TOOL_HEAD}\b",
    re.I,
)
_METHOD_RESULT_RE = re.compile(
    r"\b(?:this|our|the)\s+(?:paper|study|article|work|research|review|survey|method|approach|system|tool|platform|framework|model|algorithm|classifier|experiment|results?|findings?|contributions?)\s+"
    r"(?:uses?|used|examines?|examined|investigates?|investigated|analy[sz]es?|analy[sz]ed|evaluates?|evaluated|proposes?|proposed|presents?|presented|develops?|developed|implements?|implemented|focuses?|focused|includes?|included|shows?|showed|demonstrates?|demonstrated|requires?|required)\b",
    re.I,
)
_ADJACENT_TARGET_RE = re.compile(
    r"\b(?:threat\s+actor|incident\s+response|intrusion\s+detection|classifier|algorithm|platform|tool|system|framework|dataset|feed|report|indicator(?:s)?\s+of\s+compromise|ioc(?:s)?)\s+"
    r"(?:is|are|refers?\s+to|means?|can\s+be\s+defined\s+as)\b",
    re.I,
)
_NON_DEFINITION_MODEL_TYPES = {
    "method_description", "tool_platform_description", "study_scope_or_inclusion_criteria",
    "contribution_or_result_claim", "adjacent_concept_definition", "other_non_definition",
    "intelligence_definition_applied_to_cti",
}


_BROKEN_ABBR_RE = re.compile(rf"(\b{_CTI_TERM}\b)\s*[-–—]\s*([A-Z]{{2,6}})\)")


def _norm(text: Any) -> str:
    # rc4 (00359): typographic ligatures ("de\ufb01ned") hid definitional verbs from the rules
    return re.sub(r"\s+", " ", expand_ligatures(str(text or ""))).strip()


def _subject_match(regex: re.Pattern[str], text: str) -> bool:
    """A match of ``regex`` whose CTI name is a grammatical subject (see _NON_SUBJECT_PREFIX_RE)."""
    return any(not _NON_SUBJECT_PREFIX_RE.search(text[:m.start()]) for m in regex.finditer(text))


def _is_explicit_definition(text: str) -> bool:
    """v4 M3 operationalization: definitional verb or copula + nominal genus with CTI as the
    grammatical subject, also through a non-restrictive relative clause (rc3)."""
    return bool(
        _AUTHOR_DEFINES_CTI_RE.search(text)
        or _subject_match(_CTI_DEFINITIONAL_VERB_RE, text)
        or _subject_match(_COPULA_DEFINITION_RE, text)
        or _subject_match(_CTI_RELATIVE_DEFINITION_RE, text)
    )


def _cti_predication(text: str) -> bool:
    """CTI is the subject of a predicate (strong-implicit path), defined as a unit, or named by an appositive."""
    return bool(
        _subject_match(_CTI_SUBJECT_RE, text)
        or _subject_match(_CTI_RELATIVE_SUBJECT_RE, text)
        or _CTI_UNIT_SUBJECT_RE.search(text)
        or _CTI_APPOSITIVE_RE.search(text)
        or _subject_match(_CTI_GENUS_APPOSITION_RE, text)
    )


def _is_level_typology(text: str) -> bool:
    """Two level subtypes as subjects ("strategic CTI ..., tactical CTI ..."), or two level
    words together with a division of CTI into levels or types."""
    subtypes = {m.group(1).lower() for m in _LEVEL_SUBTYPE_RE.finditer(text)}
    if len(subtypes) >= 2:
        return True
    levels = {w.lower() for w in re.findall(rf"\b{_LEVEL_WORD}\b", text, re.I)}
    return len(levels) >= 2 and bool(_TYPOLOGY_RE.search(text))


def _candidate_class(text: str, model_type: str | None = None) -> tuple[str, str | None]:
    """Return deterministic candidate class and an exclusion reason when non-definitional.

    The model-provided class is advisory only and is not used here: deterministic text
    rules are authoritative. A model class that disagrees with an accepted candidate is
    kept as model_class_conflict and decided in the review (rc3; in rc2 the model class
    rejected candidates before the text rules, L7 pilot 01786).
    """
    del model_type
    # v4.1 D45 (05023): "Cyber threat intelligence - CTI) is ..." is the extraction's form of "... (CTI) is ...";
    # only the classification reads it that way, the stored text stays as quoted
    text = _BROKEN_ABBR_RE.sub(r"\1 (\2)", text)
    if _INCLUSION_SCOPE_RE.search(text):
        return "study_scope_or_inclusion_criteria", "study_scope_or_inclusion_criteria"
    if _TOOL_SUBJECT_RE.search(text):
        return "tool_platform_description", "tool_or_platform_is_definition_target"
    explicit = _is_explicit_definition(text)
    predication = _cti_predication(text)
    if _ADJACENT_TARGET_RE.search(text) and not (explicit or predication):
        return "adjacent_concept_definition", "adjacent_concept_is_definition_target"
    if _METHOD_RESULT_RE.search(text) and not explicit:
        return "contribution_or_result_claim", "method_contribution_or_result_statement"
    if _is_level_typology(text) and not explicit:
        return "level_typology", "level_typology_not_cti_definition"
    if (_AUTHOR_DEFINES_CTI_RE.search(text) or _subject_match(_CTI_DEFINITIONAL_VERB_RE, text)
            or _subject_match(_CTI_RELATIVE_DEFINITION_RE, text)):
        return "cti_definition", None
    if explicit or predication:
        boundary = bool(re.search(r"\b(?:not\s+(?:merely|just|only)|rather\s+than|beyond|differs?\s+from|instead\s+of)\b", text, re.I))
        return ("cti_boundary_definition" if boundary else "cti_definition"), None
    return "other_non_definition", "no_cti_definition_predication"


def _gate_values(item: dict[str, Any], axis: str) -> list[str]:
    """Values that may supply gate substance: an un-noted ``other`` never does (rc2)."""
    if axis.startswith("intelligence_meaning."):
        values = [str(v) for v in ((item.get("intelligence_meaning") or {}).get(axis.split(".", 1)[1]) or [])]
    else:
        values = [str(v) for v in item.get(axis) or []]
    noted = {str(n.get("axis")) for n in item.get("other_notes") or [] if isinstance(n, dict) and _norm(n.get("note"))}
    if axis not in noted:
        values = [v for v in values if v != OTHER_VALUE]
    return values


def _substantive_implicit_reason(item: dict[str, Any], candidate_type: str) -> str | None:
    """Return the v4 implicit gate reason. Generic A7 scope never supplies substance."""
    if not _gate_values(item, "A1_object"):
        return None
    if candidate_type == "cti_boundary_definition" and _gate_values(item, "A13_boundary"):
        return "implicit_boundary_definition"
    if _gate_values(item, "A4_purpose"):
        return "implicit_object_purpose"
    if _gate_values(item, "A2_form"):
        return "implicit_object_form"
    if _gate_values(item, "A6_process_link"):
        return "implicit_object_process"
    conditions = set(_gate_values(item, "intelligence_meaning.necessary_conditions"))
    if conditions - {"none_stated"}:
        return "implicit_object_condition"
    return None


# Definition families (Codebook v4 M5 genealogy): a family key must name the source,
# not repeat a raw string. A bare reference number ("[12]", "[3, 5]", "Ref. [4]") only
# identifies a source inside its own paper, so it is keyed with the record_id; across
# papers it is meaningless (every paper has a "[1]").
_REF_PREFIX_RE = re.compile(r"^\W*(?:refs?|references?)\b\.?\s*", re.I)
_PAGE_SUFFIX_RE = re.compile(r",?\s*pp?\.\s*\d+(?:\s*[\u2013\u2014-]\s*\d+)?(?=\W*$)", re.I)
_BARE_NUMBERS_RE = re.compile(r"^\s*(\d{1,3}(?:\s*[,;\u2013\u2014-]\s*\d{1,3})*)\s*$")


def _bare_reference_marker(cited: Any) -> str | None:
    """"[12]", "[3, 5]", "(7)", "Ref. [4]", "[2, p. 5]" -> "12", "3,5", "7", "4", "2".

    None when the text names more than reference numbers (an author, a title, a year).
    """
    text = _PAGE_SUFFIX_RE.sub("", _REF_PREFIX_RE.sub("", _norm(cited)))
    text = re.sub(r"[\[\]()]", " ", text).strip(" .,;:")
    m = _BARE_NUMBERS_RE.match(text)
    if not m:
        return None
    marker = re.sub(r"\s+", "", m.group(1)).replace(";", ",")
    return re.sub(r"[\u2013\u2014]", "-", marker)


def _family_doi(value: Any) -> str:
    """One key per DOI, also when it is written as URL, with "doi:" or with a trailing period."""
    return (doi_norm(re.sub(r"^\s*doi:\s*", "", _norm(value), flags=re.I)) or "").rstrip(" .;,")


# ---------------------------------------------------------------------------
# Origin of cited definitions (GROBID citation layer, M5 definition genealogy)
# ---------------------------------------------------------------------------
# Evidence atoms carry the citation callouts that the GROBID citation layer placed on
# their classic chunk text, resolved to the paper's parsed reference list
# (atom.citations). The origin of a cited definition is taken deterministically from
# these callouts; the prompt and the model output stay unchanged, and the model's
# provenance judgment is never overwritten (conflicts are flagged for review). Without
# citations in the evidence atoms the model's origin fields stay exactly as before.
_ORIGIN_MODEL_FIELDS = ("cited_source", "origin_bib_key", "origin_doi", "origin_author_year")
_CITATION_SUMMARY_FIELDS = ("ref_id", "marker", "reference_number", "author_year", "title", "doi", "corpus_record_id")
# Set by a reviewer in the RQ1 review (MODIFY via reviewer_corrected_codes): the origin fields are taken
# as entered and never re-resolved from the citations when postprocess runs again after the review.
REVIEWER_SET_ORIGIN = "reviewer_set"


def _ascii_words(value: Any) -> list[str]:
    import unicodedata  # noqa: PLC0415

    folded = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii").lower()
    return re.findall(r"[a-z0-9]+", folded)


def _sentence_span(text: str, start: int, end: int) -> tuple[int, int]:
    """Start and end of the sentence(s) of ``text`` that contain [start, end) (shared rule: slr_core.sentence_boundaries)."""
    a, b = 0, len(text)
    for m in sentence_boundaries(text):
        if m.end() <= start:
            a = m.end()
        elif m.start() >= end:
            b = m.start()
            break
    return a, b


def _citation_summary(cite: dict[str, Any]) -> dict[str, Any]:
    return {k: cite.get(k) for k in _CITATION_SUMMARY_FIELDS}


def _definition_citations(item: dict[str, Any], amap: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(references cited in the definition's own sentence, references cited anywhere in its evidence atoms)."""
    text = _norm(item.get("definition_text"))
    sentence: dict[str, dict[str, Any]] = {}
    in_atoms: dict[str, dict[str, Any]] = {}
    for aid in item.get("evidence_atom_ids") or []:
        atom = amap.get(str(aid)) or {}
        cites = [c for c in atom.get("citations") or [] if isinstance(c, dict) and c.get("ref_id")]
        if not cites:
            continue
        for cite in cites:
            in_atoms.setdefault(str(cite["ref_id"]), cite)
        match = re.search(re.escape(text), _norm(atom.get("text")), re.I) if text else None
        if not match:
            continue
        a, b = _sentence_span(_norm(atom.get("text")), match.start(), match.end())
        for cite in cites:
            start, end = cite.get("start"), cite.get("end")
            if isinstance(start, int) and isinstance(end, int) and a <= start and end <= b:
                sentence.setdefault(str(cite["ref_id"]), cite)
    return list(sentence.values()), list(in_atoms.values())


def _match_model_citation(model: dict[str, Any], cites: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one reference that the model's cited_source/origin fields name (surname + year, or the marker number)."""
    text = " ".join(str(model.get(k) or "") for k in _ORIGIN_MODEL_FIELDS)
    words = set(_ascii_words(text))
    years = set(re.findall(r"(?:19|20)\d{2}", text))
    numbers = {w for w in words if w.isdigit() and len(w) <= 4 and w not in years}
    hits = []
    for cite in cites:
        surname = _ascii_words(cite.get("first_author_surname"))
        year = str(cite.get("year") or "")
        by_author = bool(surname) and all(w in words for w in surname) and (not years or not year or year in years)
        by_marker = bool(numbers) and bool(set(re.findall(r"\d{1,4}", str(cite.get("marker") or ""))) & numbers)
        # numeric citation style: "[12]" also names reference 12 when it is printed inside "[10-14]"
        by_number = bool(numbers) and cite.get("reference_number") is not None and str(cite.get("reference_number")) in numbers
        if by_author or by_marker or by_number:
            hits.append(cite)
    return hits[0] if len({str(h.get("ref_id")) for h in hits}) == 1 else None


def _resolve_origin(item: dict[str, Any], amap: dict[str, dict[str, Any]]) -> None:
    if str(item.get("origin_resolution_status") or "") == REVIEWER_SET_ORIGIN:
        return
    sentence_refs, atom_refs = _definition_citations(item, amap)
    provenance = str(item.get("definition_provenance") or "unresolved")
    model = {k: item.get(k) for k in _ORIGIN_MODEL_FIELDS}
    flags: list[str] = []
    result: dict[str, Any] = {
        "origin_resolution_status": "no_citation_data", "origin_resolution_method": None, "origin_ref_id": None,
        "origin_title": None, "origin_record_id": None,
        "definition_sentence_citations": [_citation_summary(c) for c in sentence_refs], "origin_candidates": [],
    }
    if sentence_refs or atom_refs:
        if provenance == "current_paper_statement":
            result["origin_resolution_status"] = "not_applicable_current_paper"
            if sentence_refs:
                flags.append("provenance_review:current_paper_statement_with_citation_in_definition_sentence")
                result["origin_candidates"] = [_citation_summary(c) for c in sentence_refs]
        else:
            chosen, method = None, None
            if len(sentence_refs) == 1:
                chosen, method = sentence_refs[0], "single_citation_in_definition_sentence"
                named = _match_model_citation(model, atom_refs)
                if named and str(named.get("ref_id")) != str(chosen.get("ref_id")):
                    flags.append("origin_review:model_names_another_reference")
            elif sentence_refs:
                chosen = _match_model_citation(model, sentence_refs)
                method = "definition_sentence_citation_named_by_model" if chosen else None
            else:
                chosen = _match_model_citation(model, atom_refs)
                method = "evidence_citation_named_by_model" if chosen else None
            if chosen:
                result.update(origin_resolution_status="resolved", origin_resolution_method=method,
                              origin_ref_id=chosen.get("ref_id"), origin_title=chosen.get("title"),
                              origin_record_id=chosen.get("corpus_record_id"))
                if chosen.get("author_year"):
                    item["origin_author_year"] = chosen["author_year"]
                if chosen.get("doi"):
                    if item.get("origin_doi") and _family_doi(item.get("origin_doi")) != _family_doi(chosen["doi"]):
                        flags.append("origin_doi_differs_from_reference_list")
                    else:
                        item["origin_doi"] = chosen["doi"]
                if provenance == "unresolved":
                    flags.append("provenance_review:unresolved_with_resolved_citation")
            else:
                candidates = sentence_refs or atom_refs
                result.update(origin_resolution_status="ambiguous" if len(candidates) > 1 else "unresolved",
                              origin_candidates=[_citation_summary(c) for c in candidates])
    if any(model[k] != item.get(k) for k in _ORIGIN_MODEL_FIELDS):
        item["origin_model_values"] = model
    item.update(result)
    if flags:
        item["origin_review_flags"] = flags


_EVIDENCE_BASED_RE = re.compile(r"\bevidence[- ]based\b", re.I)


def _coding_consistency_flags(item: dict[str, Any]) -> list[str]:
    """Shown in the RQ1 review (rc4, F22); never changes a code (positive values are not derived, D7)."""
    flags: list[str] = []
    if _EVIDENCE_BASED_RE.search(_norm(item.get("definition_text"))):
        stated = {(str(c.get("dimension")), str(c.get("value"))) for c in item.get("cell_evidence") or []
                  if isinstance(c, dict) and c.get("support_status") == "definition_stated"}
        if ("A9_quality", "validated_verifiable") not in stated:
            flags.append("evidence_based_without_A9_validated_verifiable_definition_stated")
        if ("intelligence_meaning.necessary_conditions", "validation") not in stated:
            flags.append("evidence_based_without_condition_validation_definition_stated")
    return flags


def _definition_family(item: dict[str, Any], base: dict[str, Any]) -> tuple[str | None, str]:
    provenance = str(item.get("definition_provenance") or "unresolved")
    origin_doi = _family_doi(item.get("origin_doi"))
    origin_record = _norm(item.get("origin_record_id"))
    origin_bib = _norm(item.get("origin_bib_key")).lower()
    origin_ay = _norm(item.get("origin_author_year")).lower()
    cited = _norm(item.get("cited_source")).lower()
    if provenance in {"current_paper_statement", "composite_synthesis"}:
        key = _norm(base.get("doi")).lower() or str(base.get("record_id") or "")
        method = "current_paper_doi_or_record_id"
    elif origin_doi:
        key, method = origin_doi, "origin_doi"
    elif origin_record:
        key, method = "corpus:" + origin_record, "origin_corpus_record"
    elif item.get("origin_resolution_status") in {"resolved", REVIEWER_SET_ORIGIN} and item.get("origin_title"):
        surname = "".join(_ascii_words(re.split(r"\s+(?:et al\.|and)\s+|\s*\(", str(item.get("origin_author_year") or ""))[0]))
        year = (re.findall(r"(?:19|20)\d{2}", str(item.get("origin_author_year") or "")) or [""])[0]
        key, method = f"{surname}|{year}|{''.join(_ascii_words(item.get('origin_title')))[:80]}", "origin_reference_list_entry"
    elif origin_bib:
        key, method = origin_bib, "origin_bib_key"
    elif origin_ay:
        key, method = re.sub(r"\W+", "", origin_ay), "normalized_origin_author_year"
    elif cited and _bare_reference_marker(cited):
        key, method = f"{base.get('record_id') or ''}#{_bare_reference_marker(cited)}", "record_local_citation_marker"
    elif cited:
        # Candidate only: variants must still be adjudicated before unique-family analysis.
        key, method = re.sub(r"\W+", "", cited), "normalized_cited_source_candidate"
    else:
        return None, "unresolved"
    return "DF_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16], method


def _derive_level_projection(item: dict[str, Any]) -> str:
    labels = {str(x.get("level")) for x in item.get("source_reported_levels") or [] if isinstance(x, dict)}
    tos = labels & {"tactical", "operational", "strategic"}
    if len(tos) == 1:
        return next(iter(tos))
    if len(tos) > 1:
        return "mixed"
    return "not_projected"


def _coded_cells(item: dict[str, Any]) -> list[tuple[str, str]]:
    cells: list[tuple[str, str]] = []
    for field in ["A1_object","A2_form","A3_subject","A4_purpose","A5_consumer","A6_process_link","A7_scope","A8_sources","A9_quality","A13_boundary"]:
        for value in item.get(field) or []:
            cells.append((field, str(value)))
    for field in ["A10_actionability","A11_temporality"]:
        if item.get(field) not in {None, ""}:
            cells.append((field, str(item.get(field))))
    for dim, values in (item.get("intelligence_meaning") or {}).items():
        for value in values or []:
            cells.append((f"intelligence_meaning.{dim}", str(value)))
    return cells


def _other_axes(item: dict[str, Any]) -> list[str]:
    """Axes on which the escape value ``other`` was coded (J7 audit, rc2)."""
    axes = [axis for axis in MULTI_AXES if OTHER_VALUE in [str(v) for v in item.get(axis) or []]]
    for dim, values in (item.get("intelligence_meaning") or {}).items():
        if OTHER_VALUE in [str(v) for v in values or []]:
            axes.append(f"intelligence_meaning.{dim}")
    return axes


def _other_audit_flags(item: dict[str, Any]) -> list[str]:
    """Every ``other`` needs a note with evidence; flags are kept for review, not dropped."""
    present = set(_other_axes(item))
    notes = [n for n in item.get("other_notes") or [] if isinstance(n, dict)]
    noted = {str(n.get("axis")) for n in notes if _norm(n.get("note"))}
    flags = [f"other_without_note:{axis}" for axis in sorted(present - noted)]
    flags += [f"other_note_without_other_value:{axis}" for axis in sorted(noted - present)]
    flags += [f"other_note_without_atoms:{n.get('axis')}" for n in notes if not n.get("evidence_atom_ids")]
    return flags


# M4: a coded absence makes no positive source claim. When the model codes one of these
# values but leaves out its cell_evidence entry, the entry is derived as support_status
# "absent" (deterministic repair of a derived field, rc3). Positive values are never
# derived: without their own evidence the candidate stays rejected.
_CODED_ABSENCE: dict[str, set[str]] = {
    "A10_actionability": {"none"},
    "A11_temporality": {"unspecified"},
    "intelligence_meaning.agency": {"unspecified"},
    "intelligence_meaning.locus": {"unspecified"},
    "intelligence_meaning.orientation": {"unspecified"},
    "intelligence_meaning.necessary_conditions": {"none_stated"},
}


def _derive_coded_absence(item: dict[str, Any]) -> list[str]:
    evidence = [x for x in item.get("cell_evidence") or [] if isinstance(x, dict)]
    present = {(str(x.get("dimension")), str(x.get("value"))) for x in evidence}
    derived: list[str] = []
    for dim, value in _coded_cells(item):
        if value in _CODED_ABSENCE.get(dim, set()) and (dim, value) not in present:
            evidence.append({"dimension": dim, "value": value, "support_status": "absent", "evidence_atom_ids": [], "derived": "coded_absence"})
            present.add((dim, value))
            derived.append(f"{dim}={value}")
    if derived:
        item["cell_evidence"] = evidence
    return derived


def _validate_cell_provenance(item: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    evidence = item.get("cell_evidence") or []
    index = {(str(x.get("dimension")), str(x.get("value"))): x for x in evidence if isinstance(x, dict)}
    for dim, value in _coded_cells(item):
        entry = index.get((dim, value))
        if not entry:
            errors.append(f"missing_cell_evidence:{dim}={value}")
            continue
        status = str(entry.get("support_status") or "")
        if status != "absent" and not entry.get("evidence_atom_ids"):
            errors.append(f"cell_evidence_without_atoms:{dim}={value}:{status}")
    return errors


def _definition_candidates(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Model candidates plus the rejected candidates of an earlier run of this function.

    After a review, postprocess runs again on the reviewed record: rejected candidates are
    evaluated again from their stored payload, so a reviewer can complete one in the
    Rejected_Definitions sheet (MODIFY with cell_evidence_add) and it then passes the same
    deterministic gate as any candidate (rc3). Unchanged candidates get the same result.
    """
    out = [x for x in result.get("definition_instances") or [] if isinstance(x, dict)]
    for entry in result.get("rejected_definition_candidates") or []:
        if isinstance(entry, dict) and isinstance(entry.get("candidate"), dict):
            out.append(entry["candidate"])
    return out


def postprocess(result: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    base = base or {}
    amap = (base.get("packet_meta") or {}).get("evidence_atoms_by_id") or {}
    abbreviations = record_cti_abbreviations(base, result)
    valid: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    seen: set[str] = set()
    preferred_keys: set[str] = set()
    for item in _definition_candidates(result):
        original = copy.deepcopy(item)
        text = _norm(item.get("definition_text"))
        quote = _norm(item.get("evidence_quote"))
        # The model's own statement type; after a first run it is kept separately because
        # candidate_statement_type then holds the deterministic class.
        model_type = str(item.get("model_candidate_statement_type") or item.get("candidate_statement_type") or "")
        audit = {
            "definition_text": text or None,
            "evidence_atom_ids": list(item.get("evidence_atom_ids") or []),
            "model_candidate_statement_type": model_type or None,
        }
        # Every check is run and every failed check is recorded; rejection_reason keeps the
        # first one (rc2 order), rejection_reasons all of them (rc3).
        reasons: list[str] = []
        details: dict[str, Any] = {}
        key = re.sub(r"\W+", " ", text.casefold()).strip()
        candidate_type, gate_reason, derived = "other_non_definition", None, []
        core = 0
        if not text or not quote:
            reasons.append("missing_definition_text_or_materialized_quote")
        else:
            if text.casefold() not in quote.casefold():
                reasons.append("definition_text_not_exact_substring_of_evidence")
            # The paper's own abbreviation ("TI") is read as its CTI name for matching only.
            match_text = expand_cti_abbreviations(text, abbreviations)
            match_quote = expand_cti_abbreviations(quote, abbreviations)
            if not _CTI_RE.search(match_text + " " + match_quote):
                reasons.append("no_explicit_cti_link")
            candidate_type, class_reason = _candidate_class(match_text)
            details["candidate_statement_type_deterministic"] = candidate_type
            if class_reason:
                reasons.append(class_reason)
            if key in seen:
                reasons.append("duplicate_definition_candidate")
            item["A6_process_link"] = canonicalize_a6_process_links(item.get("A6_process_link") or [])
            core = sum(bool(item.get(k)) for k in ["A1_object", "A2_form", "A4_purpose", "A7_scope"])
            if _is_explicit_definition(match_text):
                gate_reason = "explicit_definition"
            elif _cti_predication(match_text):
                gate_reason = _substantive_implicit_reason(item, candidate_type)
            if not class_reason and not gate_reason:
                reasons.append("failed_no_substantive_characterization")
                details["legacy_core_elements_present_count"] = core
            derived = _derive_coded_absence(item)
            cell_errors = _validate_cell_provenance(item)
            if cell_errors:
                reasons.append("cell_provenance_invalid")
                details["cell_provenance_errors"] = cell_errors
        if reasons:
            rejected.append({
                **audit, **details, "rejection_reason": reasons[0], "rejection_reasons": reasons,
                "evidence_quote": quote or None, "candidate": original,
            })
            continue

        item["definition_explicitness"] = "explicit" if gate_reason == "explicit_definition" else "strong_implicit"
        provenance = str(item.get("definition_provenance") or "unresolved")
        if provenance not in PHASE3_ENUMS["definition_provenance"]:
            provenance = "unresolved"
        if provenance == "cited_source" and not item.get("cited_source"):
            provenance = "unresolved"
        item["definition_provenance"] = provenance

        item["other_notes"] = [n for n in item.get("other_notes") or [] if isinstance(n, dict)]
        other_flags = _other_audit_flags(item)
        if other_flags:
            item["other_audit_flags"] = other_flags

        seen.add(key)
        if bool(item.get("is_primary")):
            preferred_keys.add(key)
        # A model class that calls an accepted statement a non-definition is not a veto
        # (rc3): the instance is kept and the disagreement is decided in the review.
        if model_type in _NON_DEFINITION_MODEL_TYPES:
            item["model_class_conflict"] = model_type
        else:
            item.pop("model_class_conflict", None)
        used = cti_abbreviations_used(text + " " + quote, abbreviations)
        if used:
            item["cti_abbreviation_resolution"] = used
        if derived:
            item["cell_evidence_derived"] = sorted(set(list(item.get("cell_evidence_derived") or []) + derived))
        _resolve_origin(item, amap)
        consistency = _coding_consistency_flags(item)
        if consistency:
            item["coding_consistency_flags"] = consistency
        family_id, family_method = _definition_family(item, base)
        item.update({
            "model_candidate_statement_type": model_type or None,
            "candidate_statement_type": candidate_type,
            "definition_gate_pass": True,
            "definition_gate_reason": gate_reason,
            "core_elements_present_count": core,
            "passes_2of4_audit": bool(core >= 2),
            "definition_family_id": family_id,
            "family_match_method": family_method,
            "family_match_confidence": "HIGH" if family_method in {"origin_doi","origin_corpus_record","origin_bib_key","current_paper_doi_or_record_id"} else "MEDIUM" if family_method in {"origin_reference_list_entry","normalized_origin_author_year"} else "LOW",
            "derived_level_projection": _derive_level_projection(item),
        })
        valid.append(item)

    for i, item in enumerate(valid, 1):
        item["id"] = i
        item["definition_instance_id"] = f"{result.get('record_id')}:D{i:03d}"
        item["is_primary"] = False
    if valid:
        preferred = next(
            (i for i, x in enumerate(valid) if re.sub(r"\W+", " ", _norm(x.get("definition_text")).casefold()).strip() in preferred_keys),
            next((i for i, x in enumerate(valid) if x.get("definition_gate_reason") == "explicit_definition"), 0),
        )
        valid[preferred]["is_primary"] = True
    for i, entry in enumerate(rejected, 1):
        entry["rejected_candidate_id"] = f"{result.get('record_id')}:R{i:03d}"
    result["definition_instances"] = valid
    result["rejected_definition_candidates"] = rejected
    result["rq1_v4_audit"] = {
        "accepted_definitions": len(valid),
        "rejected_candidates": len(rejected),
        "explicit_definitions": sum(x.get("definition_explicitness") == "explicit" for x in valid),
        "strong_implicit_definitions": sum(x.get("definition_explicitness") == "strong_implicit" for x in valid),
        "unique_definition_family_ids": len({x.get("definition_family_id") for x in valid if x.get("definition_family_id")}),
        "origins_resolved_from_citations": sum(x.get("origin_resolution_status") == "resolved" for x in valid),
        "origins_ambiguous_or_unresolved": sum(x.get("origin_resolution_status") in {"ambiguous", "unresolved"} for x in valid),
        "origin_review_flags": sum(len(x.get("origin_review_flags") or []) for x in valid),
        "model_class_conflicts": sum(bool(x.get("model_class_conflict")) for x in valid),
        "cti_abbreviations_resolved": sum(bool(x.get("cti_abbreviation_resolution")) for x in valid),
        "rejection_reasons": dict(sorted(Counter(r for x in rejected for r in x.get("rejection_reasons") or []).items())),
        "other_coded_axes": sum(len(_other_axes(x)) for x in valid),
        "other_audit_flags": sum(len(x.get("other_audit_flags") or []) for x in valid),
    }
    for key, prefix in [("intelligence_lineage_instances", "L"), ("boundary_concept_instances", "B")]:
        clean = []
        for item in result.get(key) or []:
            if not item.get("evidence_atom_ids") or not _CTI_RE.search(expand_cti_abbreviations(_norm(item.get("evidence_quote")), abbreviations)):
                continue
            clean.append(item)
        for i, item in enumerate(clean, 1):
            item["id"] = i
            item["instance_id"] = f"{result.get('record_id')}:{prefix}{i:03d}"
        result[key] = clean
    return result


def flat_rows(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows=[]
    for r in results:
        for d in r.get("definition_instances") or []:
            rows.append({"record_id":r.get("record_id"),"title":r.get("title"),"year":r.get("year"),"doi":r.get("doi"),**d})
    return rows


def rejected_rows(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every rejected definition candidate with all its rejection reasons (report; the
    review workbook shows the same rows in Rejected_Definitions)."""
    return [
        {"record_id": r.get("record_id"), "title": r.get("title"), **{k: v for k, v in x.items() if k != "candidate"}}
        for r in results for x in r.get("rejected_definition_candidates") or []
    ]


def main() -> None:
    ap=argparse.ArgumentParser(description="Phase 3 RQ1: atom-bound definition and intelligence-meaning extraction")
    ap.add_argument("--phase2-master",required=True); ap.add_argument("--evidence-atoms-jsonl",required=True)
    ap.add_argument("-o","--output-dir",default="phase3_rq1_out")
    ap.add_argument("--mode",choices=["export","api","import-responses"],default="export")
    ap.add_argument("--responses-dir"); ap.add_argument("--responses-jsonl")
    ap.add_argument("--model",default="gpt-5.6-terra"); ap.add_argument("--service-tier",choices=["auto","flex"],default="auto")
    ap.add_argument("--sleep",type=float,default=0.0); ap.add_argument("--write-batch-jsonl",action="store_true")
    ap.add_argument("--max-atoms",type=int,default=100); ap.add_argument("--max-atom-chars",type=int,default=1000)
    ap.add_argument("--max-output-tokens",type=int,default=9000)
    args=ap.parse_args(); out=ensure_dir(args.output_dir)
    records=filter_phase2_records(load_jsonl(args.phase2_master),"rq1")
    atoms=load_atoms_jsonl(args.evidence_atoms_jsonl)
    entries=export_requests_common(records=records,output_dir=out,atoms_by_record=atoms,track="rq1",system_prompt=SYSTEM_PROMPT,user_builder=build_user_prompt,schema_name="phase3_rq1_response",schema=schema(),model=args.model,service_tier=args.service_tier,prompt_version=PROMPT_VERSION,max_output_tokens=args.max_output_tokens,max_atoms=args.max_atoms,max_atom_chars=args.max_atom_chars)
    if args.write_batch_jsonl: build_batch_jsonl(entries,out/"phase3_rq1_openai_batch.jsonl")
    if args.mode=="export": return
    prepared=load_jsonl(out/"phase3_rq1_prepared_records.jsonl")
    if args.mode=="api":
        results=api_mode_common(records=prepared,output_dir=out,entries=entries,track="rq1",sleep_s=args.sleep,schema=schema(),postprocessor=postprocess,pydantic_model=Phase3RQ1Response)
    else:
        results=import_responses_common(records=prepared,output_dir=out,track="rq1",responses_jsonl=args.responses_jsonl,responses_dir=args.responses_dir or out/"raw_api_responses",schema=schema(),postprocessor=postprocess,pydantic_model=Phase3RQ1Response)
    save_jsonl(out/"phase3_rq1_definitions_master.jsonl",results)
    write_xlsx(flat_rows(results),out/"phase3_rq1_definitions.xlsx",[(k,k) for k in ["record_id","title","year","doi","definition_instance_id","is_primary","definition_text","definition_explicitness","definition_provenance","cited_source","origin_bib_key","origin_doi","origin_author_year","origin_resolution_status","origin_resolution_method","origin_title","origin_record_id","origin_review_flags","coding_consistency_flags","definition_sentence_citations","definition_family_id","family_match_method","family_match_confidence","definition_gate_reason","model_candidate_statement_type","model_class_conflict","cti_abbreviation_resolution","core_elements_present_count","passes_2of4_audit","evidence_atom_ids","evidence_quote","A1_object","A2_form","A3_subject","A4_purpose","A5_consumer","A6_process_link","A7_scope","A8_sources","A9_quality","A10_actionability","A11_temporality","A13_boundary","source_reported_levels","derived_level_projection","cell_evidence","cell_evidence_derived","intelligence_meaning","other_notes","other_audit_flags","confidence","notes"]],sheet_name="rq1_definitions")
    write_xlsx(rejected_rows(results),out/"phase3_rq1_rejected_candidates.xlsx",[(k,k) for k in ["record_id","title","rejected_candidate_id","definition_text","model_candidate_statement_type","candidate_statement_type_deterministic","rejection_reason","rejection_reasons","cell_provenance_errors","evidence_atom_ids","evidence_quote"]],sheet_name="rq1_rejected_candidates")
    write_review_artifacts(results,out,step_id="phase3_rq1_extraction",next_step="phase3_merged_master")
if __name__=="__main__": main()
