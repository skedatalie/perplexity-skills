"""Looks for personal details in text with Perplexity's PII-Tracer. Runs on this machine only.

The model is 1.2 GB. It is downloaded once, and loaded only for a check. Needs torch and transformers.
"""
from scan import SAFE_EMAIL

MODEL = "perplexity-ai/PII-Tracer"
REVISION = "d25c16f2e57e321f6d2527715c01df9112f956f5"  # pinned, because the model comes with code that runs here
# What the model marks in this repository's own files, all of it public already.
PUBLIC = {"Claude", "noreply", "api.anthropic.com", "custom-cred:<id>@api.anthropic.com", REVISION,
          "skedatalie", "skedatalie/perplexity-skills"}
KINDS = {"private_person": "a person's name", "private_email": "an email address", "private_phone": "a phone number",
         "private_address": "an address or place", "private_date": "a personal date", "private_url": "a private link",
         "account_number": "an account number", "secret": "a password or key", "other_pii": "another personal detail"}


class Missing(Exception):
    """The model can't run here, so nothing can be cleared."""


def load():
    try:
        from transformers import AutoModel
        return AutoModel.from_pretrained(MODEL, revision=REVISION, trust_remote_code=True)
    except (ImportError, OSError, ValueError, RuntimeError) as e:
        raise Missing(type(e).__name__) from e


def personal_details(texts):
    """Yields (text, kinds found) for each text with a personal detail that isn't already public."""
    texts = list(texts)
    if not texts:
        return
    model = load()
    for text in texts:
        kinds = set()
        for span in model.predict(text)[0]:
            found = text[span.start:span.end].replace("\\", "").strip(" \t\n<>\"'`(),.")
            if not SAFE_EMAIL.fullmatch(found) and found not in PUBLIC:
                kinds.add(KINDS.get(span.label, span.label))
        if kinds:
            yield text, sorted(kinds)
