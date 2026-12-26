#!/usr/bin/env python3
"""The only way to push to this public repository.

  python3 guard/publish.py --terms FILE                  scan the new commits and show them
  python3 guard/publish.py --terms FILE --publish SHA    scan again, then push that commit to main

FILE lists names and phrases that must never appear here, one per line. It is private: keep it
outside this repository. Every new commit is scanned in full, not only the last one, because
the history is public too. A file that is not public yet must be named with --new-file PATH.

The scan finds listed phrases and things with a recognizable shape: keys, email addresses,
phone numbers, home folders, private links. Next, still on this machine, the added text is compared
with the pre-published pieces, and PII-Tracer looks for personal details (pii.py). Only when all of
that finds nothing does Perplexity Decider read the added text (classify.py). Each can miss things.
Read the whole diff before you publish.

A pre-published piece is professional writing its owner has decided to try to publish. Keep a .txt or
.md copy of each in a folder called pre-published, next to FILE. Other writing is not held.
"""
import argparse, os, re, subprocess, sys
from pathlib import Path

from classify import Unavailable, classify, piece_id, unread
from pii import Missing, personal_details
from scan import SAFE_EMAIL, copied, scan

ROOT = Path(__file__).resolve().parent.parent
REPO = "skedatalie/perplexity-skills"
MAX_BYTES = 100_000
HOOK = """#!/bin/sh
# Written by guard/publish.py: refuses any push that did not come through it.
while read -r _ sha _ _; do
  [ "$sha" = "$GUARD_SHA" ] || { echo "Refused: push with guard/publish.py (see README)." >&2; exit 1; }
done
"""


def git(*args, raw=False, **kw):
    out = subprocess.run(["git", "-C", str(ROOT), *args], check=True, stdout=subprocess.PIPE, **kw).stdout
    return out if raw else out.decode("utf-8", "replace").strip()


def stop(message):
    sys.exit("STOPPED, nothing was pushed: " + message)


def tree(commit):
    for entry in git("ls-tree", "-rz", commit).split("\0"):
        if entry:
            meta, path = entry.split("\t", 1)
            mode, _, blob = meta.split()
            yield path, mode, blob


def problems_in(commits, public, terms, allowed_new):
    seen = set()
    for c in commits:
        short = c[:7]
        for who in git("show", "-s", "--format=%ae%n%ce", c).split("\n"):
            if not SAFE_EMAIL.fullmatch(who):
                yield f"{short}: the author or committer email is a real address. Use a noreply one"
        for what, line in scan(git("show", "-s", "--format=%an%n%cn%n%B", c), terms):
            yield f"{short}: {what} in the names or commit message, line {line}"
        for path, mode, blob in tree(c):
            if path not in public and path not in allowed_new:
                yield f"{short}: {path} is not public yet. If it should be, pass --new-file {path}"
            for what, _ in scan(path, terms):
                yield f"{short}: {what} in the file name {path}"
            if (path, blob) in seen:
                continue
            seen.add((path, blob))
            if mode not in ("100644", "100755"):
                yield f"{short}: {path} is a link or submodule, not a plain file"
                continue
            data = git("cat-file", "blob", blob, raw=True)
            if len(data) > MAX_BYTES:
                yield f"{short}: {path} is larger than {MAX_BYTES} bytes"
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                yield f"{short}: {path} is not plain text, so it can't be scanned"
                continue
            for what, line in scan(text, terms):
                yield f"{short}: {what} in {path}, line {line}"


def added(commits):
    """Each commit's message and the lines it adds, with their line numbers."""
    for c in commits:
        yield f"{c[:7]}: commit message", list(enumerate(git("show", "-s", "--format=%B", c).splitlines(), 1))
        name, number, lines = None, 0, []
        for line in git("show", "--format=", "-U0", "--no-color", "--no-ext-diff", "--no-renames", c).split("\n"):
            if line.startswith("diff --git "):
                if lines:
                    yield name, lines
                name, number, lines = f"{c[:7]}: {line.split(' b/', 1)[-1]}", 0, []
            elif line.startswith("@@"):
                number = int(re.search(r"\+(\d+)", line).group(1))
            elif line.startswith("+") and number:
                lines.append((number, line[1:]))
                number += 1
        if lines:
            yield name, lines


def lock_state():
    try:
        out = subprocess.run(["gh", "api", f"repos/{REPO}/rulesets", "--jq",
                              '[.[] | select(.target == "branch" and .enforcement == "active")] | length'],
                             capture_output=True, text=True, timeout=30)
        if out.returncode == 0:
            return "on" if int(out.stdout) else "OFF"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return "unknown (gh could not read it)"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--terms", type=Path, required=True)
    parser.add_argument("--new-file", action="append", default=[], metavar="PATH")
    parser.add_argument("--publish", metavar="SHA")
    args = parser.parse_args()

    if not args.terms.is_file():
        stop(f"there is no terms file at {args.terms}")
    if ROOT in args.terms.resolve().parents:
        stop("the terms file is inside this repository. Move it out")
    terms = [t.strip() for t in args.terms.read_text(encoding="utf-8").splitlines()
             if t.strip() and not t.startswith("#")]
    if not terms:
        stop("the terms file is empty")
    if git("status", "--porcelain"):
        stop("there are uncommitted changes. Commit them or remove them first")

    hook = ROOT / git("rev-parse", "--git-path", "hooks/pre-push")
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(HOOK)
    hook.chmod(0o755)

    git("fetch", "--quiet", "origin", "+refs/heads/main:refs/remotes/origin/main")
    head = git("rev-parse", "HEAD")
    commits = git("rev-list", "--reverse", "origin/main..HEAD").split()
    if not commits:
        stop("there are no new commits")
    if git("rev-list", "HEAD..origin/main"):
        stop("main has commits that this copy lacks. Bring them in first")
    public = {path for path, _, _ in tree("origin/main")}
    found = list(problems_in(commits, public, terms, set(args.new_file)))
    if found:
        stop("\n- " + "\n- ".join(found))
    folder = args.terms.resolve().parent / "pre-published"
    drafts = {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*")) if p.suffix in (".txt", ".md")}
    print(f"{len(drafts)} pre-published piece(s) on the list.")
    sources = list(added(commits))
    for name, lines in sources:
        for piece in copied("\n".join(text for _, text in lines), drafts):
            found.append(f"{name}: has words from the pre-published piece {piece}")
    if found:
        stop("\n- " + "\n- ".join(found))
    todo = unread(sources)
    ask_owner = ("ask the owner about each of these. If the owner says it may be public, add its id to "
                 "guard/reviewed.txt:\n- ")
    try:
        held = [f"{todo[text][0]}, from line {todo[text][1]}: may have {', '.join(kinds)}, id {piece_id(text)}"
                for text, kinds in personal_details(todo)]
    except Missing as e:
        stop(f"PII-Tracer can't run here ({e}). Install torch and transformers, see README.md")
    if held:
        stop(ask_owner + "\n- ".join(held))
    try:
        held = classify(todo, "code")
    except Unavailable as e:
        stop(f"Perplexity could not check the text ({e})")
    if held:
        stop(ask_owner + "\n- ".join(held))

    if not args.publish:
        print(git("log", "-p", "--reverse", "--no-color", "--format=commit %H%nAuthor: %an <%ae>%n%n%B", "origin/main..HEAD"))
        print(f"\nThe checks found nothing in {len(commits)} new commit(s). They can miss "
              f"private prose, so read everything above.\nIf all of it may be public: --publish {head}\nLock on GitHub: {lock_state()}")
        return
    if args.publish != head:
        stop(f"the commit you approved is not the current one, {head}. Read the new diff first")
    push = subprocess.run(["git", "-C", str(ROOT), "push", "origin", f"{head}:refs/heads/main"],
                          env={**os.environ, "GUARD_SHA": head})
    if push.returncode:
        stop("GitHub or git refused the push. If the lock is on, its owner has to turn it off first")
    print(f"Published {head}. Lock on GitHub: {lock_state()}. It should be on between releases.")


if __name__ == "__main__":
    main()
