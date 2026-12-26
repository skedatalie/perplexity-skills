#!/usr/bin/env python3
"""Asks Perplexity Decider whether text that is about to become public looks private.

  python3 guard/classify.py site     check every tracked file of the site in this repository

publish.py uses it for this repository's own changes. PERPLEXITY_API_KEY holds the key.
Anything that can't be checked is held, and so is everything when Perplexity doesn't answer.

Text goes to Perplexity in small pieces, because in tests a private sentence inside a long file
was missed. Run the local scan for keys and names first, so those never leave the machine.

A held piece has an id. Once the owner has read the piece and said it may be public, add the id
to guard/reviewed.txt. An edit to the piece changes its id, so it is checked again.
"""
import hashlib, json, os, subprocess, sys, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scan import scan

ROOT = Path(__file__).resolve().parent.parent
URL = os.environ.get("DECISIONS_URL", "https://api.perplexity.ai/v1/decisions")
MODEL = "pplx-decider-v1.3"  # pinned: the cutoff was chosen for this version
CUTOFF = 0.35                # held from here up. Test again before changing the model or a question
PIECE = 800                  # characters sent at a time


def yes_no(question, yes, no):
    return {"type": "noul", "instructions": question, "criteria": {"true": yes, "false": no}}


COMMON = {
    "password or key": yes_no(
        "Does the text contain a real password, key, token or login that would let someone into an account or computer?",
        "An actual secret value is written out.",
        "It only talks about keys or passwords, names a setting, or shows an obvious placeholder."),
    "private facts about a person": yes_no(
        "Does the text reveal private facts about a real person's life?",
        "It tells of someone's health, therapy, drug use, sexuality, family trouble, money, grades, legal trouble, "
        "home address, private phone or whereabouts.",
        "It has no real person's private facts. A public professional introduction, a copyright line, a contact email "
        "the owner publishes, a citation or a made-up example is not private."),
    "private computer or folder": yes_no(
        "Does the text give details of a private computer, network or folder that outsiders should not see?",
        "It names an actual private machine, internal address, server login or personal folder.",
        "It uses general words, a public website address or a placeholder."),
}
QUESTIONS = {
    # Decider can't know whether a piece is already out, so the owner clears published ones.
    "code": {**COMMON, "writing meant for publication": yes_no(
        "Is any of the text a passage from a piece of writing being prepared for publication, such as an essay, "
        "article, academic paper, story, play or book?",
        "It holds sentences of the piece itself: argument, narration, dialogue or analysis.",
        "It is software, instructions, settings, documentation, a citation, a letter, an email, a reminder, "
        "a casual note, or instructions about writing.")},
    # Essays belong on a site, so there only messages and working notes are held.
    "site": {**COMMON, "message or working note": yes_no(
        "Is any of the text a private message, a diary entry, or a working note that was not meant for readers?",
        "It is addressed to a particular person, or is a reminder, to-do or comment about unfinished work.",
        "It is a finished page, essay, story, menu, policy, style sheet or page code meant for the public.")},
}


class Unavailable(Exception):
    """Perplexity gave no usable answer, so nothing can be cleared."""


def pieces(lines):
    """Groups (line number, text) pairs into pieces of about PIECE characters."""
    start, held = None, ""
    for number, line in lines:
        for i in range(0, max(len(line), 1), PIECE):
            part = line[i:i + PIECE]
            if held and len(held) + len(part) > PIECE:
                yield start, held
                held = ""
            if not held:
                start = number
            held += part + "\n"
    if held.strip():
        yield start, held


def piece_id(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()[:16]


def reviewed():
    path = ROOT / "guard" / "reviewed.txt"
    return {l.split()[0] for l in path.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.startswith("#")} if path.exists() else set()


def ask(text, questions):
    key = os.environ.get("PERPLEXITY_API_KEY")
    if not key:
        raise Unavailable("PERPLEXITY_API_KEY is not set")
    request = urllib.request.Request(
        URL, json.dumps({"model": MODEL, "state": text, "questions": questions}).encode(),
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "publish-guard"})
    for wait in (2, 8, None):
        try:
            with urllib.request.urlopen(request, timeout=60) as r:
                reply = json.load(r)
            return ({q: float(reply["answers"][q]["noul"]) for q in questions},
                    reply.get("usage", {}).get("input_tokens", 0))
        except urllib.error.HTTPError as e:
            problem = f"HTTP {e.code}"
            if e.code not in (429, 500, 502, 503, 504):
                break
        except (OSError, ValueError, KeyError, TypeError) as e:
            problem = type(e).__name__
        if wait:
            time.sleep(wait)
    raise Unavailable(problem)


def classify(sources, kind):
    """sources: (name, [(line number, text), ...]). Returns the held pieces as sentences."""
    questions, passed = QUESTIONS[kind], reviewed()
    todo = {}
    for name, lines in sources:
        for start, text in pieces(lines):
            if piece_id(text) not in passed:
                todo.setdefault(text, (name, start))
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda text: ask(text, questions), todo))
    held = []
    for (text, (name, start)), (scores, _) in zip(todo.items(), answers):
        for what, p in scores.items():
            if p >= CUTOFF:
                held.append(f"{name}, from line {start}: may be {what} ({p:.0%}), id {piece_id(text)}")
    tokens = sum(t for _, t in answers)
    print(f"Perplexity checked {len(todo)} piece(s), {tokens} tokens, about ${tokens * 0.02 / 1e6:.5f}.")
    return held


def site():
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], check=True,
                           stdout=subprocess.PIPE).stdout.decode().split("\0")
    ignore = {"email address", "long random string", "private link"}  # ordinary on a site
    sources, held, passed = [], [], reviewed()
    for name in filter(None, names):
        path = ROOT / name
        if name.startswith("guard/"):
            continue
        data = path.read_bytes() if path.is_file() and not path.is_symlink() else b"\xff"
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            if piece_id(data) not in passed:
                held.append(f"{name}: not text, so it needs the owner's eye, id {piece_id(data)}")
            continue
        found = {(w, n) for w, n in scan(text, []) if w not in ignore}
        held += [f"{name}, line {n}: {w}" for w, n in sorted(found)]
        if not found:
            sources.append((name, list(enumerate(text.splitlines(), 1))))
    return held + classify(sources, "site")


if __name__ == "__main__":
    if sys.argv[1:] != ["site"]:
        sys.exit(__doc__)
    try:
        problems = site()
    except Unavailable as e:
        sys.exit(f"HELD: Perplexity could not check the site ({e}). Nothing should be published.")
    if problems:
        sys.exit("HELD, don't publish until the owner has looked:\n- " + "\n- ".join(problems))
    print("Nothing looks private.")
