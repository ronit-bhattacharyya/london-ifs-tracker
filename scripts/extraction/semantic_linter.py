from __future__ import annotations

import re
from typing import Any

_DASH_RE, _FY = re.compile(r"[\u2010-\u2015\u2212]"), r"20\d{2}[/-\u2010-\u2015\u2212](?:20)?\d{2}"
_TFL = r"(?:tfl|transport\s+for\s+london)"
_MCIL_RE = re.compile(
    rf"(?<!non-)(?<!non\s)\b(?:mayoral\s+(?:cil|community\s+infrastructure\s+levy)|"
    rf"mayor['’]s\s+(?:cil|community\s+infrastructure\s+levy)|mcil\s*\d?|"
    rf"crossrail\s+(?:cil|levy|supplement|receipts?|contributions?|funds?|funding|payments?(?:\s+to\s+{_TFL})?|remittances?|remitted(?:\s+to\s+{_TFL})?|monies|pass\s*-?\s*through)|"
    rf"elizabeth\s+line\s+(?:cil|levy|supplement|receipts?|contributions?|funds?|funding|payments?(?:\s+to\s+{_TFL})?|remittances?|remitted(?:\s+to\s+{_TFL})?|monies|pass\s*-?\s*through)|"
    rf"{_TFL}(?:\s+(?:cil|levy))?\s+pass\s*-?\s*through|"
    rf"pass\s*-?\s*through(?:\s+(?:payment|remittance|transfer|receipts?|funds?|monies|amounts?))?\s+(?:to|for|from)\s+{_TFL}|"
    rf"cil\s+(?:remitted|remittance|paid|payments?|passed)\s+to\s+{_TFL})\b",
    re.IGNORECASE,
)
_EXCL_BEFORE_RE = re.compile(
    r"(?:^|[\s.;:,()])(?:does\s+not\s+(?:currently\s+)?include|not\s+including|without(?:\s+any)?|"
    r"exclud(?:e|es|ing)(?:\s+(?:all|any|the))?|exclusive\s+of(?:\s+(?:all|any|the))?|excl\.?(?:\s+(?:all|any|the))?)\s*(?:and\s*)?$",
    re.IGNORECASE,
)
_EXCL_AFTER_RE = re.compile(r"^\s*(?:is\s+)?(?:excluded|excl\.?|not\s+(?:included|part\s+of))\b", re.IGNORECASE)
_QUAL_EXCL_RE = re.compile(
    r"\b(?:partially|partly|not(?:\s+fully)?)\s+(?:exclud\w*|exclusive\s+of)\b|\bdoes\s+not\s+exclude\b|\bnot\s+only\b|"
    r"\b(?:but\s+(?:is\s+)?included|included\s+in\s+this)\b",
    re.IGNORECASE,
)
_ADMIN_RE = re.compile(r"\b(?:reg(?:ulation)?\s*61|admin(?:istrative|istration)?\s+(?:expenses?|costs?|fee))\b", re.IGNORECASE)
_RETAINED_RE = re.compile(r"\b(?:retained|unspent|not\s+spent|closing\s+balance|carried\s+forward|remaining\s+balance)\b", re.IGNORECASE)
_FLOW_WORDS = r"(?:receipts?|received|collected|income|spent|expenditure|applied|disbursed)"
_IN_YEAR_HDR_RE = re.compile(
    rf"\b(?:in[- ]year|{_FY}\s+{_FLOW_WORDS}|{_FLOW_WORDS}\s+(?:in\s+|for\s+|during\s+)?{_FY}|"
    rf"during\s+(?:the\s+)?(?:reported|reporting)\s+year|retained\s+from\s+(?:the\s+)?(?:reported|reporting)\s+year|"
    rf"year\s+end(?:ed|ing))\b",
    re.IGNORECASE,
)
_CUMULATIVE_HDR_RE = re.compile(
    r"\b(?:cumulative|any\s+year|all\s+years|prior\s+years?|whenever\s+collected|brought\s+forward|closing\s+balance|retained\s+at\s+end|total\s+(?:receipts|expenditure|spend)\s+to\s+date|receipts\s+since\s+(?:inception|(?:19|20)\d{2})|receipts\s+from\s+.{1,80}\bto\s+.{1,40}(?:19|20)\d{2})\b",
    re.IGNORECASE,
)
_RECEIPTS_RE = re.compile(r"\b(?:receipts?|received|collected|income)\b", re.IGNORECASE)
_CLAUSE_RE, _SPEND_RE = re.compile(r";|\n|(?<!\bexcl)\.(?!\d)", re.I), re.compile(r"\b(?:(?<!not\s)spent|spend|expenditure|applied|disbursed)\b", re.I)
_ALLOCATED_GROSS_RE = re.compile(r"\b(?:allocated\s+to\s+date|gross\s+allocations?|allocations?)\b", re.IGNORECASE)
_ALLOCATED_GROSS_ROW_RE = re.compile(r"\b(?:allocated\s+to\s+date|gross\s+allocations?)\b", re.IGNORECASE)
_MONTHS = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_YEAR_CONTEXT_RE = re.compile(
    rf"(?:(?:deadline|expir\w*|clawback|year(?:\s+ending|\s+ended)?|date|until|before|by|end\s+of|completed?|due)\s*[:\-]?\s*(?:\d{{1,2}}[/-]\d{{1,2}}[/-])?(?<!\d)(\d{{4}})(?!\d)"
    rf"|(?<!\d)(\d{{4}})-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?!\d)"
    rf"|(?<!\d)(?:0[1-9]|[12]\d|3[01])[/-](?:0[1-9]|1[0-2])[/-](\d{{4}})(?!\d)"
    rf"|(?<!\d)(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?\s+{_MONTHS},?\s+(\d{{4}})(?!\d))",
    re.IGNORECASE,
)
def _has_unexcluded_mcil(text: str) -> bool:
    norm = _DASH_RE.sub("-", text)
    for match in _MCIL_RE.finditer(norm):
        prefix = _CLAUSE_RE.split(norm[max(0, match.start() - 45) : match.start()])[-1]
        tail = _CLAUSE_RE.split(norm[match.end() :], maxsplit=1)[0]
        if _QUAL_EXCL_RE.search(prefix + " " + tail[:60]) or re.search(r"\bexcept(?:\s+for)?\s+(?:£\s*)?\d", prefix + " " + tail[:60]) or re.match(r"^\s*(?:only\s+)?(?:in\s+part|partially|partly)\b", tail, re.IGNORECASE):
            return True
        if re.search(r"^\s*(?:is\s+)?(?:not\s+excluded|(?:excluded|excl\.?|not\s+included)\s+(?:in\s+part|partially|partly|(?:from|in)\s+(?!(?:this\s+(?:pot|total|amount|figure)|(?:borough\s+)?(?:cil\s+)?totals?)\b)))\b", tail, re.IGNORECASE):
            return True
        list_end = re.search(r"(?:\s+and|,)\s*$", prefix, re.IGNORECASE)
        prior = _MCIL_RE.search(prefix[:list_end.start()]) if list_end else None
        exception_end = re.search(r"\bexcept(?:\s+for)?\s*$", prefix, re.IGNORECASE)
        exception_prior = _MCIL_RE.search(prefix[:exception_end.start()]) if exception_end else None
        if _EXCL_BEFORE_RE.search(prefix) or (prior and _EXCL_BEFORE_RE.search(prefix[:prior.start()])) or (exception_end and not exception_prior and not re.search(r"\b(?:exclud\w*|without|not\s+including)\b", prefix[:exception_end.start()], re.IGNORECASE)) or _EXCL_AFTER_RE.search(tail):
            continue
        return True
    return False

def _detect_basis(text: str) -> str | None:
    text = _DASH_RE.sub("-", text)
    return "cumulative" if _CUMULATIVE_HDR_RE.search(text) else ("in_year" if _IN_YEAR_HDR_RE.search(text) else None)
def _detect_src_type(text: str, basis: str, *, is_row: bool = False) -> str | None:
    if _RETAINED_RE.search(text):
        return "remaining_balance"
    if _SPEND_RE.search(text) and _RECEIPTS_RE.search(text):
        return None
    if basis in ("in_year", "cumulative") and _SPEND_RE.search(text):
        return "in_year_spend" if basis == "in_year" else "cumulative_spend"
    if basis == "in_year" and _RECEIPTS_RE.search(text):
        return "in_year_receipts"
    if basis == "cumulative" and _RECEIPTS_RE.search(text):
        return "cumulative_receipts"
    if not is_row and re.search(
        r"\btable\s*3\b.*\bcil\s+allocation\s*(?:&|and)\s*spend\b.*\b1\s*\(\s*f\s*\)",
        text,
        re.IGNORECASE,
    ):
        return None
    if (_ALLOCATED_GROSS_ROW_RE if is_row else _ALLOCATED_GROSS_RE).search(text):
        return "gross_allocation"
    return None

def classify_row_semantics(row_label: str, col_header: str = "", table_ref: str = "") -> dict[str, Any]:
    is_borough_col = bool(re.search(r"\bborough\s+cil\b", f"{col_header} {row_label}", re.IGNORECASE))
    is_mcil = _has_unexcluded_mcil(col_header) or _has_unexcluded_mcil(row_label) or (_has_unexcluded_mcil(table_ref) and (not is_borough_col or bool(re.search(r"\b(?:includes?|including|inclusive\s+of|plus)\b", table_ref, re.IGNORECASE))))
    is_admin = bool(_ADMIN_RE.search(f"{col_header} {table_ref} {row_label}"))
    # Column and row evidence is more specific than a table title.
    basis = _detect_basis(row_label) or _detect_basis(col_header) or _detect_basis(table_ref) or "unknown"
    balance_column = bool(re.fullmatch(r"\s*balance\s*", col_header, re.IGNORECASE))
    src_type = (
        "remaining_balance"
        if balance_column
        else _detect_src_type(col_header, basis)
        or _detect_src_type(row_label, basis, is_row=True)
        or _detect_src_type(table_ref, basis)
    )
    return {"source_table_type": src_type, "reporting_basis": basis, "is_mcil_or_tfl_passthrough": is_mcil, "is_reg61_admin": is_admin}

def detect_malformed_years(text: str, *, min_year: int = 1990, max_year: int = 2100) -> list[int]:
    bad: list[int] = []
    for match in _YEAR_CONTEXT_RE.finditer(str(text or "")):
        raw_year = next((g for g in match.groups() if g), None)
        if raw_year and ((yr := int(raw_year)) < min_year or yr > max_year) and yr not in bad:
            bad.append(yr)
    return bad

def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}

def lint_record_anomalies(data: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    pots = data.get("transport_and_active_travel_pots") or []
    if not isinstance(pots, list):
        pots = []
    for idx, pot in enumerate(pots):
        if not isinstance(pot, dict):
            continue
        cit, deadline = _as_dict(pot.get("citation")), str(pot.get("clawback_deadline") or "")
        issues.extend(f"pot[{idx}]: malformed clawback_deadline year {yr}" for yr in detect_malformed_years(f"deadline {deadline}" if deadline else ""))
        row_label, desc = str(cit.get("verbatim_row_label") or ""), str(pot.get("description") or "")
        col_hdr, table_ref = str(cit.get("col_header") or ""), str(cit.get("table_ref") or "")
        issues.extend(f"pot[{idx}]: malformed year {yr} in pot text/citation" for yr in detect_malformed_years(f"{desc} {row_label} {col_hdr} {table_ref}"))
        sem = classify_row_semantics(row_label, col_hdr, table_ref)
        if sem["is_mcil_or_tfl_passthrough"] or any(_has_unexcluded_mcil(str(pot.get(k) or "")) for k in ("description", "funding_stream", "category", "site_address")):
            issues.append(f"pot[{idx}]: header/row classifies as MCIL/TfL pass-through")
        if sem["is_reg61_admin"] or any(_ADMIN_RE.search(str(pot.get(k) or "")) for k in ("description", "funding_stream", "category", "site_address")):
            issues.append(f"pot[{idx}]: header/row classifies as Reg 61 admin cost")
        inf_src, inf_basis, p_status, p_src = sem["source_table_type"], sem["reporting_basis"], pot.get("status"), pot.get("source_table_type")
        if not inf_src and re.fullmatch(r"(?:receipts?|received|expenditure|spend|spent)", row_label.strip(), re.IGNORECASE):
            inf_src = _detect_src_type(row_label, "in_year", is_row=True)
        if (inf_src and ((p_src and p_src != inf_src) or (p_status in ("unallocated", "allocated_unspent") and inf_src in ("in_year_spend", "cumulative_spend", "in_year_receipts", "cumulative_receipts", "gross_allocation")) or (p_status == "spent_in_year" and inf_src in ("remaining_balance", "in_year_receipts", "gross_allocation")))) or (p_status == "spent_in_year" and inf_basis == "cumulative"):
            issues.append(f"pot[{idx}]: status='{p_status}'/source_table_type='{p_src}' contradicts inferred '{inf_src or inf_basis}'")
    for sec_name, sec in (("cil", data.get("cil_schedule_2_para_1")), ("s106", data.get("s106_schedule_2_para_3"))):
        if not isinstance(sec, dict):
            continue
        for key, obj in sec.items():
            if not isinstance(obj, dict) or "amount_gbp" not in obj:
                continue
            cit = _as_dict(obj.get("citation"))
            col_hdr, table_ref = str(cit.get("col_header") or ""), str(cit.get("table_ref") or "")
            row_label = str(cit.get("verbatim_row_label") or "")
            issues.extend(f"{sec_name}.{key}: malformed year {yr} in citation" for yr in detect_malformed_years(f"{row_label} {col_hdr} {table_ref}"))
            sem = classify_row_semantics(row_label, col_hdr, table_ref)
            expected_flow = "receipts" if key in ("para_1b_receipts_in_year", "para_3b_received_in_year") else "spend" if key in ("para_1e_expenditure_in_year", "para_3f_spent_in_year") else None
            periods = re.findall(_FY, _DASH_RE.sub("-", " ".join(text for text in (col_hdr, row_label) if re.search(_FY, text)) or table_ref))
            report_period = re.search(_FY, str(data.get("reporting_year") or ""))
            if expected_flow and obj.get("amount_gbp") is not None and periods and report_period and any(f"{period[:4]}/{period[-2:]}" != f"{report_period.group()[:4]}/{report_period.group()[-2:]}" for period in periods):
                issues.append(f"{sec_name}.{key}: citation periods {periods} differ from reporting_year '{data['reporting_year']}'")
            flow_src = _detect_src_type(col_hdr, sem["reporting_basis"]) or _detect_src_type(table_ref, sem["reporting_basis"]) or _detect_src_type(row_label, sem["reporting_basis"], is_row=True) or (_detect_src_type(row_label, "in_year", is_row=True) if re.fullmatch(r"(?:receipts?|received|expenditure|spend|spent)", row_label.strip(), re.IGNORECASE) else None)
            if expected_flow and obj.get("amount_gbp") is not None and flow_src in ("in_year_receipts", "in_year_spend", "cumulative_receipts", "cumulative_spend", "remaining_balance", "gross_allocation") and flow_src != f"in_year_{expected_flow}":
                issues.append(f"{sec_name}.{key}: field expects {expected_flow} but citation infers '{flow_src}'")
            if obj.get("amount_gbp") is not None and (sem["is_mcil_or_tfl_passthrough"] or (sec_name == "cil" and obj.get("excludes_mayoral_cil") is False)):
                if not (sec_name == "cil" and key == "para_1a_demand_notices_issued" and obj.get("excludes_mayoral_cil") is False):
                    issues.append(f"{sec_name}.{key}: header/row classifies as MCIL/TfL pass-through")
            declared, inferred = obj.get("reporting_basis"), sem["reporting_basis"]
            if expected_flow and obj.get("amount_gbp") is not None and (inferred == "cumulative" and declared != "in_year" or declared == "cumulative" and inferred == "unknown"):
                issues.append(f"{sec_name}.{key}: in-year field cites cumulative figures")
            if obj.get("amount_gbp") is not None and declared in ("in_year", "cumulative") and inferred in ("in_year", "cumulative") and declared != inferred:
                issues.append(f"{sec_name}.{key}: reporting_basis='{declared}' contradicts header/table ('{col_hdr or table_ref or cit.get('verbatim_row_label')}') -> '{inferred}'")
    return issues
