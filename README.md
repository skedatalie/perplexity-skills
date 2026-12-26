# Perplexity skills

Skills for Perplexity Computer, one folder each in `skills`.

- `claude-led-claim-check`: checks claims and quotations against their sources
- `claude-led-prior-art`: finds the closest existing work to an idea
- `claude-led-research`: answers a research question from several sources

`custom-instructions.md` is the text for Perplexity's custom instructions setting.

Changing a file here does not change Perplexity. After an edit, import the plugin again in Perplexity or replace the saved skill with the new files.

`scripts/claude_lead.py` is the same file in all three skills. Change it in all three together.

## This repository is public

Perplexity only reads public repositories, so everything here is public, including the history and the commit messages. Never put keys, names, addresses, private links or pre-published writing in it. Pre-published means professional work its owner has decided to try to publish. Hobby writing and other drafts don't count.

Don't use `git push`. Publish with the guard:

1. Commit with a noreply email address, such as `noreply@anthropic.com`.
2. Run `python3 guard/publish.py --terms FILE`. FILE is the private list of names and phrases that must not appear here. It is kept outside this repository.
3. The guard checks the text in this order, and stops at the first step that finds something:
   - On this machine, it looks for listed phrases, keys, addresses and paths, and for words from the pre-published pieces. Keep a copy of each piece in a folder called `pre-published`, next to FILE.
   - On this machine, Perplexity's PII-Tracer looks for names, addresses, dates and other personal details. It needs `pip install torch transformers`, downloads 1.2 GB the first time, and uses about 1.5 GB of memory while it runs.
   - Perplexity Decider, over the internet, reads the added text and holds anything that looks like a password, private facts or a private computer. It needs `PERPLEXITY_API_KEY`.

   If a step can't run, nothing is published. Add a held piece's id to `guard/reviewed.txt` only after the owner has read the piece and said it may be public.
4. Read the whole diff it prints. The checks can miss private prose.
5. Run it again with `--publish` and the commit it names.

If GitHub refuses the push, the lock is on. Only the owner turns it off, under Settings > Rules > Rulesets, and turns it back on after the release.
