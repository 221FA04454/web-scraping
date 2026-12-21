"""Deterministic, evidence-backed rule-based SAP content analyzer and topic classifier.

Confidence thresholds (documented for Sprint 3):
- HIGH_CONFIDENCE_THRESHOLD = 0.75: Strong independent textual + heading evidence.
- MIN_CANDIDATE_THRESHOLD = 0.25: Minimum score required to propose a candidate topic.
- AMBIGUITY_MARGIN = 0.10: If two distinct primary modules score within 0.10 of each other,
  manual review is flagged.
Note: This service uses deterministic rule-based matching (`rule_based_v1`), NOT an external AI model.
"""

from collections import Counter
from dataclasses import dataclass, field
import re
from typing import Any

HIGH_CONFIDENCE_THRESHOLD = 0.75
MIN_CANDIDATE_THRESHOLD = 0.25
AMBIGUITY_MARGIN = 0.10
CLASSIFICATION_METHOD = "rule_based_v1"

# Each subtopic rule requires independent textual evidence.
SUBTOPIC_RULES: dict[str, dict[str, Any]] = {
    # Finance (FI)
    "FI_GL": {
        "parent": "FI",
        "name": "General Ledger",
        "terms": [
            "general ledger",
            "g/l",
            "gl account",
            "chart of accounts",
            "journal entry",
            "acdoca",
            "bkpf",
            "bseg",
            "fb50",
            "f-02",
            "trial balance",
            "posting key",
            "ledger group",
        ],
    },
    "FI_AP": {
        "parent": "FI",
        "name": "Accounts Payable",
        "terms": [
            "accounts payable",
            "vendor invoice",
            "supplier invoice",
            "fb60",
            "f110",
            "automatic payment program",
            "vendor master",
            "xk01",
            "fbl1n",
        ],
    },
    "FI_AR": {
        "parent": "FI",
        "name": "Accounts Receivable",
        "terms": [
            "accounts receivable",
            "customer invoice",
            "dunning",
            "fb70",
            "f-28",
            "fbl5n",
            "credit management",
            "incoming payment",
        ],
    },
    "FI_AA": {
        "parent": "FI",
        "name": "Asset Accounting",
        "terms": [
            "asset accounting",
            "fixed asset",
            "depreciation",
            "as01",
            "aw01n",
            "afab",
            "asset class",
            "asset under construction",
        ],
    },
    "FI_BL": {
        "parent": "FI",
        "name": "Bank Accounting",
        "terms": [
            "bank accounting",
            "house bank",
            "bank statement",
            "electronic bank statement",
            "ff_5",
            "fi12",
            "check management",
            "cash journal",
        ],
    },
    "FI_FC": {
        "parent": "FI",
        "name": "Financial Closing",
        "terms": [
            "financial closing",
            "month-end closing",
            "year-end closing",
            "foreign currency valuation",
            "fagl_fc_val",
            "gr/ir clearing",
            "accrual engine",
            "closing cockpit",
        ],
    },
    # Materials Management (MM)
    "MM_PUR": {
        "parent": "MM",
        "name": "Purchasing",
        "terms": [
            "purchasing",
            "purchase requisition",
            "me51n",
            "source list",
            "purchasing info record",
            "me11",
            "outline agreement",
            "request for quotation",
        ],
    },
    "MM_PO": {
        "parent": "MM",
        "name": "Purchase Orders",
        "terms": [
            "purchase order",
            "me21n",
            "me22n",
            "me23n",
            "release strategy",
            "ekko",
            "ekpo",
            "po history",
        ],
    },
    "MM_GR": {
        "parent": "MM",
        "name": "Goods Receipt",
        "terms": [
            "goods receipt",
            "migo",
            "movement type 101",
            "material document",
            "gr processing",
            "inbound delivery",
        ],
    },
    "MM_IM": {
        "parent": "MM",
        "name": "Inventory Management",
        "terms": [
            "inventory management",
            "stock transfer",
            "physical inventory",
            "mmbe",
            "mb51",
            "mard",
            "goods issue",
            "reservation",
        ],
    },
    "MM_IV": {
        "parent": "MM",
        "name": "Invoice Verification",
        "terms": [
            "invoice verification",
            "logistics invoice verification",
            "miro",
            "mir7",
            "three-way match",
            "rbkp",
            "blocked invoice",
        ],
    },
    "MM_MV": {
        "parent": "MM",
        "name": "Material Valuation",
        "terms": [
            "material valuation",
            "valuation class",
            "moving average price",
            "standard price",
            "obyc",
            "account determination",
            "mbew",
            "material ledger",
        ],
    },
    # Production Planning (PP)
    "PP_DM": {
        "parent": "PP",
        "name": "Demand Management",
        "terms": [
            "demand management",
            "planned independent requirements",
            "md61",
            "planning strategy",
            "sales and operations planning",
        ],
    },
    "PP_MRP": {
        "parent": "PP",
        "name": "Material Requirements Planning",
        "terms": [
            "material requirements planning",
            "mrp run",
            "mrp live",
            "md01n",
            "md04",
            "stock/requirements list",
            "planned order",
            "mrp controller",
        ],
    },
    "PP_PO": {
        "parent": "PP",
        "name": "Production Orders",
        "terms": [
            "production order",
            "co01",
            "co02",
            "co15",
            "bill of material",
            "routing",
            "afko",
            "order confirmation",
        ],
    },
    "PP_CP": {
        "parent": "PP",
        "name": "Capacity Planning",
        "terms": [
            "capacity planning",
            "capacity leveling",
            "work center",
            "cr01",
            "cm25",
            "available capacity",
        ],
    },
    "PP_PE": {
        "parent": "PP",
        "name": "Production Execution",
        "terms": [
            "production execution",
            "shop floor control",
            "goods issue for order",
            "backflushing",
            "co11n",
            "order settlement",
        ],
    },
    "PP_PS": {
        "parent": "PP",
        "name": "Production Scheduling",
        "terms": [
            "production scheduling",
            "pp/ds",
            "detailed scheduling",
            "scheduling board",
            "lead time scheduling",
        ],
    },
    # SAP BRIM — FI-CA
    "BRIM_FICA_CA": {
        "parent": "BRIM_FICA",
        "name": "Contract Account & Business Partner",
        "terms": ["contract account", "caa1", "caa2", "caa3", "fkkvk", "fkkvkp", "business partner"],
    },
    "BRIM_FICA_POST": {
        "parent": "BRIM_FICA",
        "name": "Contract Accounting Document Posting",
        "terms": ["fpe1", "fpl9", "dfkkko", "dfkkop", "contract accounting", "fi-ca document"],
    },
    "BRIM_FICA_PAY": {
        "parent": "BRIM_FICA",
        "name": "Payment Run & Incoming Payments",
        "terms": ["fpy1", "fp05", "payment lot", "payment run", "incoming payment"],
    },
    "BRIM_FICA_DUN": {
        "parent": "BRIM_FICA",
        "name": "Dunning & Collections",
        "terms": ["fpva", "fpvb", "dunning run", "dunning notice", "collection strategy"],
    },
    "BRIM_FICA_GL": {
        "parent": "BRIM_FICA",
        "name": "General Ledger Transfer (FPG1)",
        "terms": ["fpg1", "reconciliation key", "fpg4", "g/l transfer", "fi-ca to fi-gl"],
    },
    # SAP BRIM — SOM
    "BRIM_SOM_SO": {
        "parent": "BRIM_SOM",
        "name": "Subscription Orders & Contracts",
        "terms": ["subscription order", "subscription contract", "som", "provider contract"],
    },
    "BRIM_SOM_PC": {
        "parent": "BRIM_SOM",
        "name": "Subscription Product & Rate Plan",
        "terms": ["rate plan", "subscription product", "cross-catalog mapping", "pricing tree"],
    },
    "BRIM_SOM_CHG": {
        "parent": "BRIM_SOM",
        "name": "Contract Change Processes",
        "terms": ["change process", "contract renewal", "cancellation", "upgrade process"],
    },
    "BRIM_SOM_OD": {
        "parent": "BRIM_SOM",
        "name": "Order Distribution Infrastructure (ODI)",
        "terms": ["order distribution infrastructure", "odi", "fkk_ord_mon", "distribution step"],
    },
    # SAP BRIM — Convergent Charging
    "BRIM_CC_CP": {
        "parent": "BRIM_CC",
        "name": "Charge Plans & Logic",
        "terms": ["charge plan", "convergent charging", "price plan", "charging logic", "allowance"],
    },
    "BRIM_CC_RT": {
        "parent": "BRIM_CC",
        "name": "Rating & Charging Execution",
        "terms": ["rating", "charging execution", "rerating", "priced transaction"],
    },
    "BRIM_CC_BIT": {
        "parent": "BRIM_CC",
        "name": "Billable Items (BIT) Generation",
        "terms": ["billable item", "bit generation", "bit class", "dfkkbixbit"],
    },
    "BRIM_CC_CIT": {
        "parent": "BRIM_CC",
        "name": "Consumption Items (CIT)",
        "terms": ["consumption item", "cit", "usage event", "dfkkbixcit"],
    },
    # SAP BRIM — Convergent Invoicing
    "BRIM_CI_BIT": {
        "parent": "BRIM_CI",
        "name": "Billable Item Management",
        "terms": ["fkkbixbit_mon", "billable item management", "bit status", "convergent invoicing"],
    },
    "BRIM_CI_BILL": {
        "parent": "BRIM_CI",
        "name": "Billing Processes",
        "terms": ["billing document", "fkkinv_m", "billing plan", "aggregation rule"],
    },
    "BRIM_CI_INV": {
        "parent": "BRIM_CI",
        "name": "Invoicing & Invoice Printing",
        "terms": ["fkkinvbill_disp", "invoicing document", "invoice printing", "convergent invoicing"],
    },
    "BRIM_CI_REV": {
        "parent": "BRIM_CI",
        "name": "Revenue Recognition & Rerating",
        "terms": ["revenue recognition", "rar", "rerating", "deferred revenue"],
    },
    # SAP BRIM — T-Code Reference
    "BRIM_TCODE_FICA": {
        "parent": "BRIM_TCODE",
        "name": "FI-CA T-Codes",
        "terms": ["fpe1", "fpl9", "fpy1", "fpva", "fpg1", "transaction code", "t-code"],
    },
    "BRIM_TCODE_CI": {
        "parent": "BRIM_TCODE",
        "name": "Convergent Invoicing T-Codes",
        "terms": ["fkkbixbit_mon", "fkkinv_m", "fkkinvbill_disp", "transaction code", "t-code"],
    },
    "BRIM_TCODE_SOM": {
        "parent": "BRIM_TCODE",
        "name": "SOM & ODI T-Codes",
        "terms": ["crmd_order", "fkk_ord_mon", "transaction code", "t-code"],
    },
}

MODULE_TERMS: dict[str, list[str]] = {
    "FI": ["financial accounting", "sap fi", "finance", "company code", "fiscal year"],
    "MM": ["materials management", "sap mm", "procurement", "material master"],
    "PP": ["production planning", "sap pp", "manufacturing", "shop floor"],
    "BRIM_FICA": ["fi-ca", "fica", "contract accounts receivable and payable", "contract accounting"],
    "BRIM_SOM": ["subscription order management", "sap som", "order distribution infrastructure"],
    "BRIM_CC": ["convergent charging", "sap cc", "charge plan"],
    "BRIM_CI": ["convergent invoicing", "sap ci", "billable item"],
    "BRIM_TCODE": ["t-code", "tcode", "transaction code"],
}

DOC_CATEGORY_TERMS: dict[str, list[str]] = {
    "configuration": ["spro", "img", "customizing", "configuration", "define ", "maintain "],
    "technical": ["architecture", "bapi", "idoc", "rfc", "table ", "acdoca", "technical"],
    "developer": ["abap", "rap", "cds view", "class ", "method ", "odata", "api"],
    "administration": ["basis", "transport", "stms", "authorization", "pfcg", "administration"],
    "functional": ["business process", "end user", "functional", "workflow", "overview"],
}


@dataclass(frozen=True, slots=True)
class TopicCandidate:
    """Proposed SAP topic or subtopic with confidence and supporting evidence."""

    topic_code: str
    parent_code: str | None
    topic_name: str
    confidence_score: float
    matched_terms: list[str]
    matching_headings: list[str]
    excerpts: list[str]
    explanation: str


@dataclass(slots=True)
class DocumentAnalysisResult:
    """Structured analysis & rule-based classification output."""

    title: str
    headings: list[str]
    keywords: list[str]
    detected_product: str
    detected_release: str
    detected_module: str
    document_category: str
    language: str
    detected_revision: str
    classification_method: str = CLASSIFICATION_METHOD
    candidates: list[TopicCandidate] = field(default_factory=list)
    overall_confidence: float = 0.0
    needs_manual_review: bool = True
    review_reason: str = ""


class SapContentAnalyzer:
    """Deterministic rule-based SAP document analyzer and topic classifier."""

    def _extract_excerpt(self, text: str, term: str, window: int = 90) -> str:
        idx = text.lower().find(term.lower())
        if idx < 0:
            return ""
        start = max(0, idx - window // 2)
        end = min(len(text), idx + len(term) + window // 2)
        snippet = re.sub(r"\s+", " ", text[start:end]).strip()
        return f"...{snippet}..." if start > 0 or end < len(text) else snippet

    def _detect_product(self, text_lower: str) -> str:
        if any(k in text_lower for k in ("sap brim", "billing and revenue innovation", "convergent invoicing", "convergent charging", "fi-ca")):
            return "brim"
        if "s/4hana" in text_lower or "s4hana" in text_lower:
            return "s4hana"
        if "sap ecc" in text_lower or "erp central component" in text_lower:
            return "ecc"
        if "sap btp" in text_lower or "business technology platform" in text_lower:
            return "btp"
        if "sap hana" in text_lower:
            return "hana"
        return "unknown"

    def _detect_release(self, text: str) -> str:
        # Match explicit release strings in content only (never infer from filename/upload date)
        match = re.search(
            r"(?:S/4HANA|Release|Version)\s*(?:FPS\d+\s*)?\b(2023|2022|2021|2020|1909)\b",
            text,
            re.IGNORECASE,
        )
        if match:
            return match.group(1)
        return "unknown"

    def _detect_revision(self, text: str) -> str:
        match = re.search(
            r"(?:Document\s+Version|Revision|Rev\.?)\s*[:#]?\s*([A-Za-z0-9._-]{1,24})",
            text,
            re.IGNORECASE,
        )
        if match:
            return match.group(1)
        return "unknown"

    def _detect_category(self, text_lower: str) -> str:
        best_cat = "reference"
        best_hits = 0
        for cat, terms in DOC_CATEGORY_TERMS.items():
            hits = sum(1 for t in terms if t in text_lower)
            if hits > best_hits:
                best_hits = hits
                best_cat = cat
        return best_cat if best_hits > 0 else "unknown"

    def _extract_keywords(self, text: str, limit: int = 12) -> list[str]:
        tokens = re.findall(r"\b[A-Za-z][A-Za-z0-9_/-]{3,24}\b", text.lower())
        stop = {
            "this", "that", "with", "from", "have", "will", "your", "into", "when", "where",
            "which", "their", "about", "there", "these", "those", "also", "used", "using",
        }
        counts = Counter(t for t in tokens if t not in stop)
        return [word for word, _ in counts.most_common(limit)]

    def analyze(
        self,
        *,
        title: str,
        full_text: str,
        headings: list[str],
        language: str | None = None,
    ) -> DocumentAnalysisResult:
        """Analyze extracted document text and propose evidence-backed SAP topics."""
        combined = f"{title}\n" + "\n".join(headings) + f"\n{full_text}"
        combined_lower = combined.lower()
        headings_lower = [h.lower() for h in headings]

        detected_product = self._detect_product(combined_lower)
        detected_release = self._detect_release(combined)
        detected_revision = self._detect_revision(combined)
        doc_category = self._detect_category(combined_lower)
        keywords = self._extract_keywords(combined)
        resolved_lang = language.strip().lower() if language and language.strip() else "unknown"

        candidates: list[TopicCandidate] = []
        parent_scores: dict[str, float] = {}
        parent_terms: dict[str, list[str]] = {}
        parent_headings: dict[str, list[str]] = {}
        parent_excerpts: dict[str, list[str]] = {}

        # 1. Score each subtopic independently
        for sub_code, rule in SUBTOPIC_RULES.items():
            matched_terms: list[str] = []
            total_occurrences = 0
            for term in rule["terms"]:
                pattern = re.compile(r"\b" + re.escape(term.lower()) + r"\b")
                hits = len(pattern.findall(combined_lower))
                if hits > 0:
                    matched_terms.append(term)
                    total_occurrences += hits

            if not matched_terms:
                continue

            matching_headings = [
                h for h, h_low in zip(headings, headings_lower)
                if any(t in h_low for t in matched_terms)
            ]
            # Deterministic confidence formula: distinct terms + occurrence depth + heading boost
            distinct_score = min(len(matched_terms) * 0.22, 0.66)
            density_score = min(total_occurrences * 0.05, 0.20)
            heading_boost = 0.14 if matching_headings else 0.0
            score = round(min(distinct_score + density_score + heading_boost, 0.98), 3)

            if score < MIN_CANDIDATE_THRESHOLD:
                continue

            excerpts = [
                ex for ex in (self._extract_excerpt(combined, t) for t in matched_terms[:3]) if ex
            ]
            parent_code = str(rule["parent"])
            explanation = (
                f"Rule-based match on {len(matched_terms)} distinct term(s) "
                f"({', '.join(matched_terms[:4])}) with {total_occurrences} total occurrence(s)"
                + (f" and matching heading(s): {', '.join(matching_headings[:2])}." if matching_headings else ".")
            )
            candidates.append(
                TopicCandidate(
                    topic_code=sub_code,
                    parent_code=parent_code,
                    topic_name=str(rule["name"]),
                    confidence_score=score,
                    matched_terms=matched_terms,
                    matching_headings=matching_headings,
                    excerpts=excerpts,
                    explanation=explanation,
                )
            )
            parent_scores[parent_code] = max(parent_scores.get(parent_code, 0.0), score)
            parent_terms.setdefault(parent_code, []).extend(matched_terms)
            parent_headings.setdefault(parent_code, []).extend(matching_headings)
            parent_excerpts.setdefault(parent_code, []).extend(excerpts)

        # 2. Score parent modules (FI, MM, PP) from direct module terms or supported subtopics
        for mod_code, terms in MODULE_TERMS.items():
            direct_terms = [t for t in terms if t in combined_lower]
            sub_score = parent_scores.get(mod_code, 0.0)
            direct_score = min(len(direct_terms) * 0.25, 0.75)
            mod_score = round(max(sub_score, direct_score), 3)
            if mod_score >= MIN_CANDIDATE_THRESHOLD:
                all_terms = list(dict.fromkeys(direct_terms + parent_terms.get(mod_code, [])))
                all_headings = list(dict.fromkeys(parent_headings.get(mod_code, [])))
                all_excerpts = list(dict.fromkeys(parent_excerpts.get(mod_code, [])))[:3]
                candidates.append(
                    TopicCandidate(
                        topic_code=mod_code,
                        parent_code=None,
                        topic_name=mod_code,
                        confidence_score=mod_score,
                        matched_terms=all_terms,
                        matching_headings=all_headings,
                        excerpts=all_excerpts,
                        explanation=f"Module {mod_code} supported by terms: {', '.join(all_terms[:5])}.",
                    )
                )

        candidates.sort(key=lambda c: c.confidence_score, reverse=True)
        module_candidates = [c for c in candidates if c.parent_code is None]
        detected_module = module_candidates[0].topic_code if module_candidates else "unknown"
        overall_confidence = candidates[0].confidence_score if candidates else 0.0

        # Determine manual review requirement
        reasons: list[str] = []
        if not candidates:
            reasons.append("No SAP topic terms met the minimum candidate threshold (0.25).")
        elif overall_confidence < HIGH_CONFIDENCE_THRESHOLD:
            reasons.append(
                f"Top confidence ({overall_confidence:.2f}) is below high-confidence threshold ({HIGH_CONFIDENCE_THRESHOLD:.2f})."
            )
        if len(module_candidates) >= 2:
            diff = module_candidates[0].confidence_score - module_candidates[1].confidence_score
            if diff <= AMBIGUITY_MARGIN:
                reasons.append(
                    f"Ambiguous module scores: {module_candidates[0].topic_code} "
                    f"({module_candidates[0].confidence_score:.2f}) vs "
                    f"{module_candidates[1].topic_code} ({module_candidates[1].confidence_score:.2f})."
                )
        if not reasons:
            reasons.append("High-confidence rule-based match awaiting human verification.")

        return DocumentAnalysisResult(
            title=title,
            headings=headings,
            keywords=keywords,
            detected_product=detected_product,
            detected_release=detected_release,
            detected_module=detected_module,
            document_category=doc_category,
            language=resolved_lang,
            detected_revision=detected_revision,
            classification_method=CLASSIFICATION_METHOD,
            candidates=candidates,
            overall_confidence=overall_confidence,
            needs_manual_review=True,  # Unreviewed classifications always require human sign-off
            review_reason=" ".join(reasons),
        )

