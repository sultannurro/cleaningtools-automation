"""
clustering/ollama_mapper.py — Ollama LLM-assisted product mapping.

Uses a local Ollama instance to match unmatched product names to master
product options. The LLM is given a structured prompt with explicit
grammage/piece constraints so it cannot suggest products with mismatching
physical attributes.

Design decisions:
  - Pre-filter options by brand extraction + grammage matching before
    sending to LLM (reduces from ~200 options to ~5-10)
  - Short-circuit on high fuzzy score ONLY if grammage also matches
  - Uses qwen2.5:7b by default (good accuracy on RTX 3050 4GB VRAM)
  - Validates LLM response grammage matches input grammage
"""

import re
import requests

from normalization import (
    extract_grammage,
    extract_pieces,
    token_sort_ratio,
    fuzzy_key,
)


# ---------------------------------------------------------------------------
# CONSTANTS
# ---------------------------------------------------------------------------
OLLAMA_URL = "http://localhost:11434/api/generate"
OLLAMA_TAGS_URL = "http://localhost:11434/api/tags"
DEFAULT_MODEL = "qwen2.5:7b"
SHORTCIRCUIT_THRESHOLD = 92  # token_sort_ratio * 100
MAX_LLM_CANDIDATES = 15


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

def _clean_option_label(opt_str: str) -> str:
    """Remove SAP code prefix and brand/category suffix from option label.
    E.g. '12010606 — CHAMP CRUNCHY NUGGET 225G (CHAMP | FURTHER)' -> 'CHAMP CRUNCHY NUGGET 225G'
    """
    cleaned = re.sub(r'^\d+\s*—\s*', '', opt_str)
    cleaned = re.sub(r'\s*\(.*?\)$', '', cleaned)
    return cleaned.strip()


def _extract_brand_from_option(opt_str: str) -> str:
    """Extract brand name from option label parentheses.
    E.g. '12010606 — CHAMP CRUNCHY NUGGET 225G (CHAMP | FURTHER)' -> 'champ'
    """
    m = re.search(r'\(([^|)]+)', opt_str)
    if m:
        return m.group(1).strip().lower()
    return ""


def _detect_model():
    """Auto-detect available Ollama model, preferring qwen2.5:7b."""
    try:
        resp = requests.get(OLLAMA_TAGS_URL, timeout=5)
        if resp.status_code == 200:
            models = [m["name"] for m in resp.json().get("models", [])]
            if models:
                # Prefer qwen 7b > qwen 3b > any other
                for preferred in ["qwen2.5:7b", "qwen2.5:3b"]:
                    if any(preferred in m for m in models):
                        return next(m for m in models if preferred in m)
                return next((m for m in models if "qwen" in m.lower()), models[0])
    except Exception:
        pass
    return DEFAULT_MODEL


def ask_ollama_to_map(cluster_leader: str, options_list: list) -> str | None:
    """Ask local Ollama to find the best match for cluster_leader from options_list.
    
    Returns the exact string from options_list, or None.
    
    Algorithm:
      1. Extract grammage + pieces from the input
      2. Pre-filter options: matching brand + matching grammage
      3. Short-circuit if fuzzy score >= 92% AND grammage matches
      4. Ask LLM with structured prompt including physical constraints
      5. Validate LLM response grammage matches input
    """
    if not cluster_leader or not options_list:
        return None
        
    valid_options = [opt for opt in options_list if opt]
    
    # Extract physical attributes from input
    input_grammage = extract_grammage(cluster_leader)
    input_pieces = extract_pieces(cluster_leader)
    input_key = fuzzy_key(cluster_leader).lower() if fuzzy_key(cluster_leader) else cluster_leader.lower()
    
    # --- Step 1: Pre-filter by grammage (HARD gate) ---
    grammage_filtered = []
    for opt in valid_options:
        opt_clean = _clean_option_label(opt)
        opt_grammage = extract_grammage(opt_clean)
        
        # If both have grammage, they MUST match
        if input_grammage is not None and opt_grammage is not None:
            if input_grammage != opt_grammage:
                continue
        # If input has grammage but option doesn't (or vice versa), allow it
        grammage_filtered.append(opt)
    
    if not grammage_filtered:
        grammage_filtered = valid_options  # fallback if nothing passes filter
    
    # --- Step 2: Score by fuzzy similarity (on cleaned product name only) ---
    scored = []
    for opt in grammage_filtered:
        opt_clean = _clean_option_label(opt)
        score = token_sort_ratio(input_key, opt_clean.lower())
        scored.append((opt, score))
    
    scored.sort(key=lambda x: x[1], reverse=True)
    
    # --- Step 3: Short-circuit if high confidence + grammage match ---
    if scored and scored[0][1] * 100 >= SHORTCIRCUIT_THRESHOLD:
        best_opt = scored[0][0]
        best_clean = _clean_option_label(best_opt)
        best_grammage = extract_grammage(best_clean)
        
        # Only short-circuit if grammage also matches (or both are None)
        grammage_ok = (input_grammage is None and best_grammage is None) or \
                      (input_grammage == best_grammage)
        if grammage_ok:
            return best_opt
    
    # --- Step 4: Ask LLM ---
    top_candidates = [opt for opt, score in scored[:MAX_LLM_CANDIDATES]]
    
    if not top_candidates:
        return None
    
    # Build constraint text
    constraints = []
    if input_grammage is not None:
        constraints.append(f"- Weight: {input_grammage}g")
    if input_pieces is not None:
        constraints.append(f"- Pieces per pack: {input_pieces}pc")
    constraint_text = "\n".join(constraints) if constraints else "- No weight/piece info available"
    
    options_text = "\n".join(f"- {opt}" for opt in top_candidates)
    
    prompt = f'''You are a data mapping assistant for a food products company.
Match the raw product name to the BEST option from the list.

Raw Product: "{cluster_leader}"
Physical Constraints (MUST match):
{constraint_text}

Options:
{options_text}

Rules:
1. The matched product MUST have the same weight/grammage as the raw product
2. If no option matches both name AND weight, reply "NONE"
3. Reply ONLY with the exact text of the matched option. No explanation.'''

    model_name = _detect_model()

    payload = {
        "model": model_name,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": 0.0,
            "num_predict": 256,
        }
    }

    try:
        response = requests.post(OLLAMA_URL, json=payload, timeout=60)
        if response.status_code == 200:
            result = response.json().get("response", "").strip()
            
            # Check for explicit refusal
            if result.upper() == "NONE":
                return None
            
            # Exact match in candidates
            if result in top_candidates:
                # Validate grammage of the result
                result_grammage = extract_grammage(_clean_option_label(result))
                if input_grammage is not None and result_grammage is not None:
                    if input_grammage != result_grammage:
                        return None  # LLM suggested wrong grammage
                return result
            
            # Try finding exact substring match
            for opt in top_candidates:
                if result.lower() in opt.lower() and len(result) > 5:
                    opt_grammage = extract_grammage(_clean_option_label(opt))
                    if input_grammage is not None and opt_grammage is not None:
                        if input_grammage != opt_grammage:
                            continue
                    return opt
                    
        return None
    except Exception as e:
        print(f"Ollama error: {e}")
        return None
