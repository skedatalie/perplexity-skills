"""Finds keys, addresses, private links and listed phrases in text. Runs on this machine only."""
import re

SAFE_EMAIL = re.compile(r"(?i)(noreply@anthropic\.com|noreply@github\.com|[^@\s]+@users\.noreply\.github\.com)")
PATTERNS = {
    "email address": r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
    "home folder or mounted path": r"(?i)(?:/(?:home|users)/|[a-z]:\\users\\|/mnt/)\w",
    "private link": r"(?i)(?:claude\.ai/\w|(?:docs|drive)\.google\.com/|chatgpt\.com/\w|[\w-]+\.ts\.net)",
    "local network address": r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))(?:\.\d{1,3}){2,3}\b",
    "phone number": r"(?<!\d)(?:\+\d[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY",
    "key or token": r"\b(?:sk|pk|rk|pplx|hf|ghp|gho|ghs|ghu|github_pat|glpat|xox[a-z]|ops|r8|nvapi)[-_][\w-]{16,}|\bAKIA[A-Z0-9]{16}|\bAIza[\w-]{30,}|\beyJ[\w-]{10,}\.[\w-]{10,}",
    "password or key set in the text": r"(?i)(?:api[_-]?key|secret|token|password|passwd)[\"']?\s*[:=]\s*[\"']?(?=[\w/+-]*\d)[\w/+-]{12,}",
    "long random string": r"(?<![\w/+-])(?<!\nREVISION = \")(?:(?=[\w/+-]*[a-z])(?=[\w/+-]*[A-Z])(?=[\w/+-]*\d)[\w/+-]{32,}|[0-9a-f]{32,})(?![\w/+-])",
}


def scan(text, terms):
    """Yields (what, line number). The match itself is not printed, so logs stay clean."""
    for name, pattern in PATTERNS.items():
        for m in re.finditer(pattern, text):
            if name == "email address" and SAFE_EMAIL.fullmatch(m.group()):
                continue
            yield name, text.count("\n", 0, m.start()) + 1
    for n, term in enumerate(terms, 1):
        # Spaces match any run of whitespace, so a phrase broken over two lines is still found.
        for m in re.finditer(r"\s+".join(map(re.escape, term.split())), text, re.I):
            yield f"private phrase (entry {n} of the terms file)", text.count("\n", 0, m.start()) + 1


def words(text):
    return re.findall(r"\w+", text.lower().replace("’", "'"))


def copied(text, pieces, run=8):
    """Names the pre-published pieces that share a run of words with the text."""
    have = words(text)
    here = {tuple(have[i:i + run]) for i in range(len(have) - run + 1)}
    for name, piece in pieces.items():
        there = words(piece)
        if any(tuple(there[i:i + run]) in here for i in range(len(there) - run + 1)):
            yield name
