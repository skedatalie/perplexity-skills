# Perplexity skills

Skills for Perplexity Computer, one folder each in `skills`.

- `claude-led-claim-check`: checks claims and quotations against their sources
- `claude-led-prior-art`: finds the closest existing work to an idea
- `claude-led-research`: answers a research question from several sources

`custom-instructions.md` is the text for Perplexity's custom instructions setting.

Changing a file here does not change Perplexity. After an edit, import the plugin again in Perplexity or replace the saved skill with the new files.

`scripts/claude_lead.py` is the same file in all three skills. Change it in all three together.

## This repository is public

Perplexity only reads public repositories, so everything here is public, including the history and the commit messages. Never put keys, names, addresses, private links or writing that is due to be published but isn't out yet in it.

Don't use `git push`. Publish with the guard:

1. Commit with a noreply email address, such as `noreply@anthropic.com`.
2. Run `python3 guard/publish.py --terms FILE`. FILE is the private list of names and phrases that must not appear here. It is kept outside this repository.
3. The guard first looks for listed phrases, keys, addresses and paths on this machine. If it finds none, it sends the added text to Perplexity Decider, which holds anything that looks like a password, private facts, writing meant for publication or a private computer. It needs `PERPLEXITY_API_KEY`, and it stops if Perplexity doesn't answer. Add a held piece's id to `guard/reviewed.txt` only after the owner has read the piece and said it may be public.
4. Read the whole diff it prints. Both checks can miss private prose.
5. Run it again with `--publish` and the commit it names.

If GitHub refuses the push, the lock is on. Only the owner turns it off, under Settings > Rules > Rulesets, and turns it back on after the release.
