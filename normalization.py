"""
normalization.py — Single source of truth for product name normalization.

This module has NO streamlit / DB dependency so it can be imported by both the
Streamlit app (utils.py) and the CLI database initializer (init_db.py).
Keeping one canonical normalizer guarantees that the keys written at seed time
and the keys looked up at runtime are produced by the exact same rules.

All domain-specific regex rules are loaded from config_rules.json at module
import time. If the file is missing, a clear error is raised at startup rather
than silently producing incorrect normalization.
"""

import json
import logging
import os
import re
from difflib import SequenceMatcher as _SM

import pandas as pd

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# DYNAMIC RULE ENGINE — load compiled regex from config_rules.json
# ---------------------------------------------------------------------------
_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_rules.json")

_FLAG_MAP = {
    "IGNORECASE": re.IGNORECASE,
    "DOTALL": re.DOTALL,
    "MULTILINE": re.MULTILINE,
}


def _resolve_flags(flag_str: str | None) -> int:
    """Convert a flag name string (e.g. 'IGNORECASE') to an re flag int."""
    if not flag_str:
        return 0
    return _FLAG_MAP.get(flag_str.upper(), 0)


def _compile_rule(rule: dict) -> tuple:
    """Compile a single {pattern, replacement, flags?} dict into (compiled_re, replacement)."""
    flags = _resolve_flags(rule.get("flags"))
    return re.compile(rule["pattern"], flags), rule.get("replacement", "")


def _compile_rule_list(rules: list[dict]) -> list[tuple]:
    """Compile a list of rule dicts."""
    return [_compile_rule(r) for r in rules]


def _load_config() -> dict:
    """Load and return the raw JSON config. Raises FileNotFoundError with a
    clear message if the config file is missing."""
    if not os.path.exists(_CONFIG_PATH):
        raise FileNotFoundError(
            f"Critical dependency missing: {_CONFIG_PATH}\n"
            "The normalization engine requires config_rules.json to operate.\n"
            "Ensure the file exists in the project root and is tracked in version control."
        )
    with open(_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


# --- Module-level compiled rules (loaded once at import) ---
try:
    _CFG = _load_config()
except FileNotFoundError:
    logger.critical("config_rules.json not found — normalization will fail", exc_info=True)
    raise

# Grammage normalization
_RE_GRAM_NORM = re.compile(_CFG["grammage_normalization"]["pattern"], re.IGNORECASE)
_GRAM_NORM_REPL = _CFG["grammage_normalization"]["replacement"]

# SAP code extraction
_RE_SAP_CODE = re.compile(_CFG["sap_code_extraction"]["pattern"])

# Strip rules (leading codes, DS, HCO)
_STRIP_RULES = _compile_rule_list(_CFG["strip_rules"])

# Pack removal
_PACK_REMOVAL_RULES = _compile_rule_list(_CFG["pack_removal_rules"])

# Kg normalization
_RE_KG_NORM = re.compile(
    _CFG["kg_normalization"]["pattern"],
    _resolve_flags(_CFG["kg_normalization"].get("flags")),
)
_KG_NORM_REPL = _CFG["kg_normalization"]["replacement"]

# Trailing removal
_TRAILING_RULES = _compile_rule_list(_CFG["trailing_removal"])

# Brand expansions
_BRAND_RULES = _compile_rule_list(_CFG["brand_expansions"])

# Abbreviation expansions
_ABBREV_RULES = _compile_rule_list(_CFG["abbreviation_expansions"])

# Piece removal
_RE_PIECE_REMOVAL = re.compile(_CFG["piece_removal"]["pattern"])
_PIECE_REMOVAL_REPL = _CFG["piece_removal"]["replacement"]

# Grammage extraction
_gram_cfg = _CFG["grammage_extraction"]
_RE_GRAM_PACK = re.compile(_gram_cfg["pack_pattern"], re.IGNORECASE)
_RE_GRAM_SIMPLE = re.compile(_gram_cfg["simple_pattern"], re.IGNORECASE)
_KG_UNITS = set(_gram_cfg["kg_units"])

# Pieces extraction
_RE_PIECES = re.compile(_CFG["pieces_extraction"]["pattern"], re.IGNORECASE)

# Fuzzy key noise tokens
_NOISE_TOKENS = _CFG["fuzzy_key_noise_tokens"]
_RE_NOISE_TOKENS = re.compile(r'\b(' + '|'.join(re.escape(t) for t in _NOISE_TOKENS) + r')\b')

# Account fuzzy key
_acct_cfg = _CFG["account_fuzzy_key"]
_RE_ACCT_STRIP_ADDR = re.compile(_acct_cfg["strip_address"])
_RE_ACCT_STRIP_LEGAL = re.compile(_acct_cfg["strip_legal"])

logger.debug("config_rules.json loaded and compiled (%d total rule sets)", len(_CFG))


# ---------------------------------------------------------------------------
# PUBLIC API
# ---------------------------------------------------------------------------

def standardize_grammage(text: str) -> str:
    """Normalize weight expressions to a compact form, e.g. '500g'."""
    return _RE_GRAM_NORM.sub(lambda m: m.group(1) + 'g', text)


def extract_sap_code(raw):
    """Extract an 8-digit SAP code from the raw product string, if present.
    Returns (code_or_None, cleaned_string)."""
    if pd.isna(raw):
        return None, ""
    raw = str(raw)
    match = _RE_SAP_CODE.search(raw)
    if match:
        code = int(match.group(1))
        cleaned = raw[:match.start()] + raw[match.end():]
        return code, cleaned.strip()
    return None, raw


def clean_product_name(raw):
    """
    Light product pre-processing pipeline.
    Returns (extracted_sap_code_or_None, cleaned_lowercase_string).
    """
    sap_code, remaining = extract_sap_code(raw)
    remaining = standardize_grammage(remaining)
    remaining = remaining.strip().lower()
    remaining = re.sub(r'\s+', ' ', remaining)
    return sap_code, remaining


def normalize_product_name(text: str) -> str:
    """
    Canonical product-name normalizer for matching.

    Consumes rules dynamically from config_rules.json. All regex patterns are
    pre-compiled at module load time for zero per-call compilation overhead.
    """
    if pd.isna(text):
        return ""
    text = str(text).strip()

    # Strip leading numeric codes
    for compiled_re, repl in _STRIP_RULES:
        text = compiled_re.sub(repl, text)

    # Remove pack/carton info
    for compiled_re, repl in _PACK_REMOVAL_RULES:
        text = compiled_re.sub(repl, text)

    # Standardize grammage
    text = standardize_grammage(text)

    # Standardize kg
    text = _RE_KG_NORM.sub(lambda m: m.group(1) + 'kg', text)

    # Lowercase and collapse spaces
    text = text.lower().strip()
    text = re.sub(r'\s+', ' ', text)

    # Remove trailing noise
    for compiled_re, repl in _TRAILING_RULES:
        text = compiled_re.sub(repl, text)

    # Expand brand abbreviations (order matters — config list is ordered)
    for compiled_re, repl in _BRAND_RULES:
        text = compiled_re.sub(repl, text)

    # Expand product name abbreviations
    for compiled_re, repl in _ABBREV_RULES:
        text = compiled_re.sub(repl, text)

    # Remove piece counts
    text = _RE_PIECE_REMOVAL.sub(_PIECE_REMOVAL_REPL, text)

    # Collapse spaces
    text = re.sub(r'\s+', ' ', text).strip()
    return text


# ---------------------------------------------------------------------------
# FUZZY MATCHING HELPERS (dependency-free; shared by utils.py)
# ---------------------------------------------------------------------------

def extract_grammage(text):
    """Extract the UNIT grammage in grams from a product string.

    Handles pack notation ('12 x 400 gr' -> 400, '72 x 55 GR' -> 55) and the
    simple form ('400 g' / '400gr' / '1kg'). kg is converted to grams.
    Returns an int (grams) or None when no weight is present.
    """
    if pd.isna(text):
        return None
    t = str(text).lower()
    m = _RE_GRAM_PACK.search(t)
    if not m:
        m = _RE_GRAM_SIMPLE.search(t)
    if not m:
        return None
    try:
        val = float(m.group(1).replace(',', '.'))
    except (ValueError, TypeError):
        return None
    unit = m.group(2).lower()
    grams = val * 1000 if unit in _KG_UNITS else val
    return int(round(grams))


def extract_pieces(text):
    """Extract piece/pack counts from a product string.
    Returns an int (count) or None if no piece count is found."""
    if pd.isna(text):
        return None
    m = _RE_PIECES.search(str(text).lower())
    if m:
        return int(m.group(1))
    return None


def fuzzy_key(text):
    """Descriptive-only key for PRODUCT fuzzy comparison.

    Starts from the canonical normalized name, then removes grammage, lone
    numbers, channel/pack noise tokens, and punctuation so only the
    flavour/variant words remain (grammage is compared separately).
    """
    if pd.isna(text):
        return ""
    n = normalize_product_name(text)
    n = re.sub(r'\b\d+(?:[.,]\d+)?\s*(kg|k|gram|gr|g)\b', ' ', n)
    n = re.sub(r'\(\s*\d+\s*\)', ' ', n)
    n = re.sub(r'\b\d{2,5}\b', ' ', n)
    n = _RE_NOISE_TOKENS.sub(' ', n)
    n = re.sub(r'[^a-z0-9& ]', ' ', n)
    n = re.sub(r'\s+', ' ', n).strip()
    return n


def account_fuzzy_key(text):
    """Key for ACCOUNT / distributor fuzzy comparison."""
    if pd.isna(text):
        return ""
    t = str(text).strip().lower()

    # Strip street names and branch markers
    t = _RE_ACCT_STRIP_ADDR.sub('', t)

    # Strip common company legal entities
    t = _RE_ACCT_STRIP_LEGAL.sub('', t)

    t = re.sub(r'^\d+\s+', '', t)
    t = re.sub(r'[^a-z0-9 ]', ' ', t)
    t = re.sub(r'\s+', ' ', t).strip()
    return t


def token_sort_ratio(a, b):
    """Order-insensitive string similarity in [0,1] using stdlib difflib.

    Tokens are sorted before comparison so word-order differences (e.g.
    'rice bites cheesy italian' vs 'cheesy italian rice bites') score 1.0.
    """
    if not a or not b:
        return 0.0
    ta = " ".join(sorted(str(a).split()))
    tb = " ".join(sorted(str(b).split()))
    if not ta or not tb:
        return 0.0
    return _SM(None, ta, tb).ratio()
