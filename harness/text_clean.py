from __future__ import annotations

import json
import math
import re


def replace_lone_surrogates(text: str) -> str:
    """*text* with each half of a surrogate pair as U+FFFD. UTF-8 cannot hold a
    half, so one in the history fails each later request of the session."""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def replace_lone_surrogates_in_json(value):
    """The same for each text inside a parsed JSON value."""
    text = json.dumps(value, ensure_ascii=False)
    clean = replace_lone_surrogates(text)
    return value if clean is text else json.loads(clean)


def without_non_finite(value):
    """A parsed JSON *value* without each field and item that is NaN or infinite."""
    def bad(item) -> bool:
        return isinstance(item, float) and not math.isfinite(item)

    if isinstance(value, dict):
        return {key: without_non_finite(item) for key, item in value.items() if not bad(item)}
    if isinstance(value, list):
        return [without_non_finite(item) for item in value if not bad(item)]
    return value


def finite_json(text: str) -> str:
    """JSON *text* with null for NaN and Infinity: Python writes them, and JSON.parse refuses them."""
    if "NaN" not in text and "Infinity" not in text:
        return text
    # A string matches first, so the same word inside it stays.
    return re.sub(r'("(?:[^"\\]|\\.)*")|-?Infinity|NaN', lambda m: m.group(1) or "null", text)


COMMON_PROSE_WORDS = {
    "the", "be", "to", "of", "and", "a", "in", "that", "have", "i", "it", "for", "not", "on", "with",
    "he", "as", "you", "do", "at", "this", "but", "his", "by", "from", "they", "we", "say", "her",
    "she", "or", "an", "will", "my", "one", "all", "would", "there", "their", "what", "so", "up",
    "out", "if", "about", "who", "get", "which", "go", "me", "is", "was", "are", "were", "been",
    "has", "had", "does", "did", "can", "could", "should", "your", "our"
}

def has_common_prose_word(line: str) -> bool:
    # A prose word is a whole token: a path part such as "go" in src/go/f.py is not.
    for token in line.lower().split():
        if token.strip(".,;:!?()[]{}\"'`*_~\u201c\u201d\u2018\u2019") in COMMON_PROSE_WORDS:
            return True
    return False

def is_raw_output_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    # If the line is too long, it's probably not a raw file listing / short output
    if len(line) > 80:
        return False
    # A line of ls -l, such as drwxrwxr-x or lrwxr-xr-x@. Its name can be any word.
    if re.match(r"[-dlbcps][-rwxsStT]{9}[@+.]?(?:\s|$)", s):
        return True
    # If it is a markdown header, ignore
    if s.startswith("#"):
        return False
    # A list item is an answer: "- red", "2. blue"
    if re.match(r"(?:[-*+]|\d+[.)])\s", s):
        return False
    # If it contains common prose words, it is likely prose
    if has_common_prose_word(line):
        return False
    # Otherwise, check if it contains path-like or file-like tokens
    tokens = s.split()
    if len(tokens) >= 1:
        is_file_tokens = True
        for token in tokens:
            # allow word characters, dots, slashes, dashes, underscores, colons, asterisks
            if not re.match(r'^[a-zA-Z0-9_\-\.\/:*]+$', token):
                is_file_tokens = False
                break
        if is_file_tokens and len(tokens) <= 5:
            return True
    return False

def is_pollution_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    if s.startswith("USER: (") or "completed with exit code" in s:
        return True
    # driver/debug log lines leaking into prose (stub-oracle, [INFO] Driver intent: ..., etc.)
    if re.match(r"^\[(INFO|DEBUG|WARN|WARNING|ERROR)\]", s):
        return True
    if re.match(r"^\s*Traceback\s*\(most\s+recent\s+call\s+last\):", s):
        return True
    if s.startswith("File \"") and ", line " in s:
        return True
    if re.match(r"^[A-Za-z0-9_]+Error:", s):
        return True
    if "During handling of the above exception" in s or "The above exception was the direct cause" in s:
        return True
    return False

def is_working_ellipsis_fallback(text: str) -> bool:
    """Spoken-prose empty fallback. Fold chrome must never adopt this string."""
    return bool(re.match(r"^Working\.\.\.?$", (text or "").strip(), re.I))


def get_first_sentence(text: str) -> str:
    for line in text.splitlines():
        if is_pollution_line(line):
            continue
        s = line.strip()
        if s:
            # Find sentence boundaries: '.', '?', '!' followed by space or end of line
            match = re.split(r'(?<=[.!?])\s+', s)
            if match and match[0]:
                return match[0]
            return s
    # Empty after pollution strip — never invent "Working...". That string
    # poisoned live fold chrome when empty crumbs hit the transcript.
    return ""

def clean_say(text: str) -> str:
    if not text:
        return ""
    
    lines = text.splitlines()
    cleaned_lines = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped_line = line.strip()
        
        # 1. Remove tool-echo patterns + driver/debug log lines ([INFO] Driver intent:, etc.)
        if (stripped_line.startswith("USER: (") or "completed with exit code" in stripped_line
                or re.match(r"^\[(INFO|DEBUG|WARN|WARNING|ERROR)\]", stripped_line)):
            i += 1
            while i < len(lines) and lines[i].strip() == "":
                i += 1
            continue
            
        # 2. Remove chained exception headers
        if "During handling of the above exception" in line or "The above exception was the direct cause" in line:
            i += 1
            while i < len(lines) and lines[i].strip() == "":
                i += 1
            continue
            
        # 3. Remove Python traceback blocks
        if re.match(r"^\s*Traceback\s*\(most\s+recent\s+call\s+last\):", line):
            i += 1
            while i < len(lines):
                curr_line = lines[i]
                if curr_line.strip() == "":
                    i += 1
                    continue
                if curr_line.startswith(" ") or curr_line.startswith("\t"):
                    i += 1
                    continue
                if "During handling of the above exception" in curr_line or "The above exception was the direct cause" in curr_line:
                    i += 1
                    continue
                # This should be the exception line (e.g. ValueError: ...)
                i += 1
                break
            
            # Now skip any subsequent blank lines to avoid leaving orphan empty lines
            while i < len(lines) and lines[i].strip() == "":
                i += 1
            continue
            
        cleaned_lines.append(line)
        i += 1
        
    # 4. Collapse runs of many (e.g. 6+) consecutive short lines that look like raw output
    final_lines = []
    run = []
    in_code_block = False
    
    for line in cleaned_lines:
        is_code_boundary = line.strip().startswith("```")
        if is_code_boundary:
            in_code_block = not in_code_block
            
        is_raw = False
        if not in_code_block and not is_code_boundary:
            is_raw = is_raw_output_line(line)
            
        if is_raw:
            run.append(line)
        else:
            if len(run) >= 6:
                final_lines.append("(output collapsed)")
            else:
                final_lines.extend(run)
            run = []
            final_lines.append(line)
            
    if len(run) >= 6:
        final_lines.append("(output collapsed)")
    else:
        final_lines.extend(run)
        
    # Reconstruct text
    result = "\n".join(final_lines).strip()
    
    # 5. Trim leading/trailing whitespace and collapse 3+ blank lines to 1
    # Note: 3+ blank lines means 4+ consecutive newlines, we collapse to 2 newlines (1 blank line)
    result = re.sub(r'\n{3,}', '\n\n', result)

    # 6. Deduplicate exact consecutive paragraphs from completions / snapshot replays
    paragraphs = result.split("\n\n")
    if len(paragraphs) > 1:
        deduped = []
        for p in paragraphs:
            p_str = p.strip()
            if deduped and p_str and p_str == deduped[-1].strip():
                continue
            deduped.append(p)
        result = "\n\n".join(deduped)
    
    # 7. Fallback if empty or near-empty — prefer a real first sentence, else
    # leave empty. Never substitute "Working..." (fold chrome must stay
    # Investigating… / Thinking… / Ran, not the spoken-prose placeholder).
    if is_working_ellipsis_fallback(result):
        return ""
    if len(result.strip()) < 5:
        kept = {line.strip() for line in result.splitlines()} | {""}
        if result.strip() and all(line.strip() in kept for line in text.splitlines()):
            # No text was removed: a short real reply ("Yes.", "42") stays.
            return result
        fallback = get_first_sentence(text)
        if is_working_ellipsis_fallback(fallback):
            return ""
        return fallback if len(fallback.strip()) >= 5 else ""
        
    return result
