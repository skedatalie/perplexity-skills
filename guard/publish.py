#!/usr/bin/env python3
"""The only way to push to this public repository.

  python3 guard/publish.py --terms FILE                  scan the new commits and show them
  python3 guard/publish.py --terms FILE --publish SHA    scan again, then push that commit to main

FILE lists names and phrases that must never appear here, one per line. It is private: keep it
outside this repository. Every new commit is scanned in full, not only the last one, because
the history is public too. A file that is not public yet must be named with --new-file PATH.

The scan finds listed phrases and things with a recognizable shape: keys, email addresses,
phone numbers, home folders, private links. It can't tell that ordinary prose is private.
Read the whole diff before you publish.
"""
import argparse, os, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "skedatalie/perplexity-skills"
MAX_BYTES = 100_000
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
    "long random string": r"(?<![\w/+-])(?:(?=[\w/+-]*[a-z])(?=[\w/+-]*[A-Z])(?=[\w/+-]*\d)[\w/+-]{32,}|[0-9a-f]{32,})(?![\w/+-])",
}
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

    if not args.publish:
        print(git("log", "-p", "--reverse", "--no-color", "--format=commit %H%nAuthor: %an <%ae>%n%n%B", "origin/main..HEAD"))
        print(f"\nThe scan found nothing in {len(commits)} new commit(s). It can't recognize private prose, "
              f"so read everything above.\nIf all of it may be public: --publish {head}\nLock on GitHub: {lock_state()}")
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
