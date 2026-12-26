#!/usr/bin/env python3
"""Lets Claude plan and judge a research job that this agent carries out.

  start  JOB            make the job folder (then write JOB/task.md)
  plan   JOB            a paid Claude call: task.md -> plan.json
  check  JOB            free: is evidence.json complete? are passages on their pages?
  review JOB            a paid Claude call: evidence.json -> review.json
  render JOB            free: review.json + evidence.json -> report.md

Reviews after the first cover only the items whose evidence changed, and none is paid for when
nothing changed. Standard library and curl only, plus pdftotext for PDFs when it is installed. The API key never appears here: the platform's credential
vault adds it to requests to api.anthropic.com. Every call is logged in
JOB/ledger.json, and a call that could pass the job's limits is refused.
"""
import argparse, hashlib, html, json, os, re, shutil, subprocess, sys, tempfile, time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

URL = os.environ.get("CLAUDE_API_URL", "https://api.anthropic.com/v1/messages")
PRICES = {"claude-opus-5-6": (4.0, 20.0), "claude-sonnet-5-6": (2.0, 10.0)}  # USD per 1M tokens
EFFORT = "xhigh"
MAX_OUTPUT = 128000            # the model's own maximum, thinking included
SHORT_PAGE = 150               # fewer words is a browser check or an empty shell, not the page
FOLLOW_UPS = 2                 # extra rounds of searching Claude may ask for
MAX_PLANS, MAX_REVIEWS = 2, 5  # room for a retry after a failed call
MAX_USD = 10.00                # stops a runaway job; a normal one is far below it
SKILL = Path(__file__).resolve().parent.parent
CONFIG = json.loads((SKILL / "prompts" / "config.json").read_text(encoding="utf-8"))


def stop(message, code=1):
    print("STOP: " + message)
    sys.exit(code)


def obj(props):
    return {"type": "object", "properties": props, "required": list(props),
            "additionalProperties": False}


TEXT = {"type": "string"}
TEXTS = {"type": "array", "items": TEXT}
PLAN_SCHEMA = obj({
    "items": {"type": "array", "items": obj({
        "id": TEXT, "question": TEXT, "settled_by": TEXT,
        "searches": TEXTS, "where_to_look": TEXTS})},
    "assumptions": TEXTS,
})
REVIEW_SCHEMA = obj({
    "items": {"type": "array", "items": obj({
        "id": TEXT, "verdict": {"type": "string", "enum": CONFIG["verdicts"]},
        "answer": TEXT, "source_ids": TEXTS, "weakness": TEXT,
        "follow_up_searches": TEXTS})},
    "summary": TEXT,
})


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        stop(f"{path.name} is missing.")
    except json.JSONDecodeError as e:
        stop(f"{path.name} is not valid JSON ({e}).")


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def ledger(job):
    path = job / "ledger.json"
    return load(path) if path.exists() else {"calls": []}


def post(body, headers):
    """POST with curl, because urllib can't use the vault's HTTPS proxy.
    Returns (HTTP status, retry-after or None, reply text). The reply is streamed, so
    Claude can think for as long as it needs; only five silent minutes end the call."""
    with tempfile.TemporaryDirectory() as tmp:
        sent, got, head = (Path(tmp) / n for n in ("sent", "got", "head"))
        sent.write_text(json.dumps(body), encoding="utf-8")
        # Headers go in on stdin, so a key is never visible in the process list.
        lines = "".join(f"{k}: {v}\n" for k, v in headers.items())
        try:
            run = subprocess.run(
                ["curl", "-sS", "-N", "--speed-limit", "1", "--speed-time", "300", "-H", "@-", "--data-binary", f"@{sent}",
                 "-D", str(head), "-o", str(got), "-w", "%{http_code}", URL],
                input=lines, capture_output=True, text=True)
        except FileNotFoundError:
            raise ConnectionError("curl is not installed")
        if run.returncode:
            raise ConnectionError(run.stderr.strip() or f"curl exit {run.returncode}")
        wait = re.findall(r"(?im)^retry-after:\s*(\S+)", head.read_text(errors="replace"))
        text = got.read_text(encoding="utf-8", errors="replace") if got.exists() else ""
        return int(run.stdout), (wait[-1] if wait else None), text


def read_stream(text):
    """Put a streamed reply back together as one message."""
    message, blocks, done = {}, {}, False
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        event = json.loads(line[5:])
        kind = event.get("type")
        if kind == "message_start":
            message = event["message"]
        elif kind == "content_block_start":
            blocks[event["index"]] = event["content_block"]
        elif kind == "content_block_delta" and event["delta"].get("type") == "text_delta":
            blocks[event["index"]]["text"] += event["delta"]["text"]
        elif kind == "message_delta":
            message.update(event["delta"])
            message.setdefault("usage", {}).update(event.get("usage") or {})
        elif kind == "message_stop":
            done = True
        elif kind == "error":
            raise ValueError(f"Claude reported {event.get('error')}")
    if not done:
        raise ValueError("the reply was cut off")
    message["content"] = [blocks[i] for i in sorted(blocks)]
    return message


def ask_claude(job, stage, system, user, schema, model):
    log = ledger(job)
    limit = MAX_PLANS if stage == "plan" else MAX_REVIEWS
    # A call refused for its credential never ran, so it doesn't use up the limit.
    if sum(c["stage"] == stage and c["status"] not in ("http 401", "http 403")
           for c in log["calls"]) >= limit:
        stop(f"this job has already used its {limit} {stage} call(s).")
    price_in, price_out = PRICES[model]
    # Three characters a token overstates English, so this is a ceiling.
    ceiling = ((len(system) + len(user)) / 3 * price_in + MAX_OUTPUT * price_out) / 1e6
    spent = sum(c["usd"] for c in log["calls"])
    if spent + ceiling > MAX_USD:
        stop(f"${spent:.2f} is spent and this call could cost ${ceiling:.2f}, "
             f"over the ${MAX_USD:.2f} limit for one job.")

    body = {"model": model, "max_tokens": MAX_OUTPUT, "stream": True, "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": EFFORT,
                              "format": {"type": "json_schema", "schema": schema}},
            "fallbacks": "default"}
    headers = {"Content-Type": "application/json", "anthropic-version": "2026-10-21",
               "anthropic-beta": "server-side-fallback-2026-07-01"}
    if os.environ.get("ANTHROPIC_API_KEY"):
        headers["x-api-key"] = os.environ["ANTHROPIC_API_KEY"]

    # Counted before sending, at its ceiling: a call that times out may still be billed.
    entry = {"stage": stage, "model": model, "usd": round(ceiling, 4), "status": "sent"}
    log["calls"].append(entry)
    save(job / "ledger.json", log)
    began = time.monotonic()

    for attempt in (1, 2):
        try:
            code, retry_after, text = post(body, headers)
            if code == 200:
                reply = read_stream(text)
                break
        except (ConnectionError, ValueError) as e:
            entry.update(status="no reply", seconds=round(time.monotonic() - began))
            save(job / "ledger.json", log)
            stop(f"no usable reply from Claude ({e}). It may still have been billed.")
        detail = text[:400]
        if code in (429, 529) and attempt == 1:
            try:
                wait = float(retry_after or 20)
            except ValueError:
                wait = 20
            time.sleep(min(wait, 60))
            continue
        entry.update(usd=0, status=f"http {code}")
        save(job / "ledger.json", log)
        if code in (401, 403):
            stop("Claude refused the credential. Run this command through the saved "
                 "credential for api.anthropic.com, as step 2 of SKILL.md shows. If you did, "
                 f"its custom header should be x-api-key. {detail}")
        stop(f"Claude returned HTTP {code}. {detail}")

    usage = reply.get("usage", {})
    tokens_in = sum(usage.get(k) or 0 for k in (
        "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    tokens_out = usage.get("output_tokens") or 0
    entry.update(usd=round((tokens_in * price_in + tokens_out * price_out) / 1e6, 4),
                 tokens_in=tokens_in, tokens_out=tokens_out,
                 answered_by=reply.get("model"), status=reply.get("stop_reason"),
                 seconds=round(time.monotonic() - began))
    save(job / "ledger.json", log)
    if reply.get("stop_reason") != "end_turn":
        stop(f"Claude stopped early ({reply.get('stop_reason')}). Nothing was saved.")
    texts = [b["text"] for b in reply.get("content", []) if b.get("type") == "text"]
    # Kept as it came, so a paid reply is never lost to a later problem.
    (job / f"reply-{len(log['calls'])}-{stage}.txt").write_text("\n".join(texts), encoding="utf-8")
    try:
        return json.loads(texts[-1])
    except (IndexError, json.JSONDecodeError):
        stop("Claude's reply was not usable JSON. Nothing was saved.")


def prompt(name):
    return (SKILL / "prompts" / name).read_text(encoding="utf-8")


def ids_of(plan):
    return [i["id"] for i in plan["items"]]


def cmd_start(job, _):
    job.mkdir(parents=True, exist_ok=True)
    print(f"Job folder ready. Write the request to {job / 'task.md'}.")


def cmd_plan(job, args):
    if (job / "plan.json").exists():
        stop("plan.json already exists. Use it.")
    task = job / "task.md"
    if not task.exists() or not task.read_text(encoding="utf-8").strip():
        stop("task.md is missing or empty.")
    plan = ask_claude(job, "plan", prompt("plan.md"),
                      task.read_text(encoding="utf-8"), PLAN_SCHEMA, args.model)
    ids = ids_of(plan)
    if not ids or len(set(ids)) != len(ids):
        stop("the plan has no items or repeats an id.")
    save(job / "plan.json", plan)
    print(json.dumps(plan, indent=2, ensure_ascii=False))


def problems_in(plan, evidence):
    found = []
    sources = {s.get("id"): s for s in evidence.get("sources", [])}
    items = {i.get("id"): i for i in evidence.get("items", [])}
    for sid, s in sources.items():
        for field in ("cite", "url", "access"):
            if not s.get(field):
                found.append(f"source {sid}: no {field}")
    for pid in ids_of(plan):
        item = items.get(pid)
        if item is None:
            found.append(f"item {pid}: missing")
            continue
        if not item.get("findings") and not item.get("not_found"):
            found.append(f"item {pid}: no findings, and not_found doesn't say where you looked")
        for n, f in enumerate(item.get("findings", []), 1):
            if not (f.get("passage") or "").strip():
                found.append(f"item {pid} finding {n}: no exact passage")
            if f.get("source_id") not in sources:
                found.append(f"item {pid} finding {n}: unknown source {f.get('source_id')}")
    return found


def plain(text):
    text = text.translate(str.maketrans("\u2018\u2019\u201c\u201d\u2013\u2014\u00a0", "''\"\"-- "))
    return re.sub(r"\s+", " ", text).strip().lower()


def page_text(url):
    """The page's text, or None when it can't be read as text here."""
    if not url.startswith(("http://", "https://")):
        return None
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=30) as r:
            kind, raw = r.headers.get_content_type(), r.read(60_000_000)
            charset = r.headers.get_content_charset() or "utf-8"
        if raw[:5] == b"%PDF-":
            if not shutil.which("pdftotext"):
                return None
            raw = subprocess.run(["pdftotext", "-q", "-", "-"], input=raw, capture_output=True,
                                 timeout=120).stdout.decode("utf-8", "replace")
            return plain(re.sub(r"(\w)-\n(\w)", r"\1\2", raw)) or None
        if not kind.startswith("text/"):
            return None
        raw = raw.decode(charset, "replace")
    except Exception:
        return None
    raw = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw)
    raw = re.sub(r"</?(?:a|abbr|b|cite|em|i|mark|q|small|span|strong|sub|sup|u)\b[^>]*>", "", raw,
                 flags=re.I)
    return plain(html.unescape(re.sub(r"<[^>]+>", " ", raw)))


def mark(finding, url):
    """Ties a check to the passage and page it was made for, so a later edit shows."""
    return hashlib.sha256(f"{url}\n{finding['passage']}".encode()).hexdigest()[:16]


def cmd_check(job, _):
    plan, evidence = load(job / "plan.json"), load(job / "evidence.json")
    found = problems_in(plan, evidence)
    if found:
        stop("fix evidence.json, then check again:\n- " + "\n- ".join(found))
    urls = {s["id"]: s["url"] for s in evidence["sources"]}
    findings = [(item["id"], f, urls[f["source_id"]])
                for item in evidence["items"] for f in item.get("findings", [])]
    # A passage already found on its page needs no second look unless it was edited.
    todo = [x for x in findings
            if x[1].get("passage_check") != "on page" or x[1].get("checked") != mark(x[1], x[2])]
    wanted = list({url for _, _, url in todo})
    with ThreadPoolExecutor(12) as pool:
        pages = dict(zip(wanted, pool.map(page_text, wanted)))
    for pid, f, url in todo:
        page = pages[url]
        there = page is not None and plain(f["passage"]) in page
        f["passage_check"] = ("on page" if there else "not checked"
                              if page is None or len(page.split()) < SHORT_PAGE else "not on page")
        f["checked"] = mark(f, url)
        if f["passage_check"] == "not on page":
            print(f"item {pid}: this passage was not found at {url}: {f['passage'][:90]}")
    save(job / "evidence.json", evidence)
    counts = [f["passage_check"] for _, f, _ in findings]
    print("Evidence is complete. Passages: " + ", ".join(
        f"{counts.count(k)} {k}" for k in ("on page", "not on page", "not checked")))


def fingerprints(evidence):
    """For each item, a mark of what a verdict could rest on: its passages and their sources."""
    sources = {s["id"]: s for s in evidence["sources"]}
    return {i["id"]: hashlib.sha256(json.dumps(
        [[f.get("text"), f["passage"], f.get("passage_check"), sources[f["source_id"]]]
         for f in i.get("findings", [])], sort_keys=True).encode()).hexdigest()[:16]
        for i in evidence["items"]}


ROUND_NOTE = """

This is a later round, which changes the rule about returning every plan item. earlier_review holds your rulings so far, and review_these lists the items to rule on now, because their evidence is new or they have no ruling yet. Return each of those exactly once. Also return any other item whose ruling the new evidence should change. Leave the rest out of items: their earlier rulings stand and are kept word for word. Write summary for the whole job, covering every item. evidence.searches lists the searches already run, so ask in follow_up_searches only for something different that could still change a verdict."""


def cmd_review(job, args):
    plan, evidence = load(job / "plan.json"), load(job / "evidence.json")
    found = problems_in(plan, evidence)
    if found:
        stop("run check first:\n- " + "\n- ".join(found))
    urls = {s["id"]: s["url"] for s in evidence["sources"]}
    if any(f.get("checked") != mark(f, urls[f["source_id"]])
           for i in evidence["items"] for f in i.get("findings", [])):
        stop("some passages are new or edited since the last check. Run check first.")
    ids, now = ids_of(plan), fingerprints(evidence)
    earlier = load(job / "review.json") if (job / "review.json").exists() else None
    judged = earlier["judged"] if earlier else {}
    todo = [i for i in ids if judged.get(i) != now[i]]
    if not todo:
        print("Review done: no evidence has changed since Claude last ruled, so it wasn't asked "
              "again. Run render.")
        return
    material = {"task": (job / "task.md").read_text(encoding="utf-8"), "plan": plan,
                "evidence": evidence}
    system = prompt("review.md")
    if earlier:
        system += ROUND_NOTE
        material["earlier_review"] = {k: earlier[k] for k in ("items", "summary")}
        material["review_these"] = todo
    reply = ask_claude(job, "review", system, json.dumps(material, ensure_ascii=False),
                       REVIEW_SCHEMA, args.model)

    # Keep every usable ruling. One that is missing, or cites a source that isn't there, is
    # asked for again on its own.
    known, new = {s["id"] for s in evidence["sources"]}, {}
    for item in reply["items"]:
        if item["id"] in ids and set(item["source_ids"]) <= known:
            new[item["id"]] = item
    kept = {i["id"]: i for i in earlier["items"]} if earlier else {}
    missing = [i for i in todo if i not in new]
    for i in missing:
        kept.pop(i, None)
    rulings = {**kept, **new}
    judged = {i: now[i] for i in rulings}
    rounds = (earlier["rounds"] if earlier else 0) + (not missing)
    save(job / "review.json", {"items": [rulings[i] for i in ids if i in rulings],
                               "summary": reply["summary"], "judged": judged, "rounds": rounds})
    if missing:
        print(f"REVIEW AGAIN: Claude left out {', '.join(missing)}. Run review once more. It asks "
              "only about those.")
        return
    gaps = [i for i in new.values() if i["follow_up_searches"]]
    if gaps and rounds <= FOLLOW_UPS:
        print("FOLLOW UP on these, add what you find to evidence.json, then check and review:")
        for i in gaps:
            print(f"- {i['id']}: " + " | ".join(i["follow_up_searches"]))
    else:
        print("Review done. Run render.")


def cmd_render(job, _):
    plan, evidence, review = (load(job / f"{n}.json") for n in ("plan", "evidence", "review"))
    left = [i for i in ids_of(plan) if i not in ids_of(review)]
    if left:
        stop(f"there is no ruling yet on {', '.join(left)}. Run review again first.")
    questions = {i["id"]: i["question"] for i in plan["items"]}
    findings = {i["id"]: i.get("findings", []) for i in evidence["items"]}
    out = [f"# {CONFIG['title']}", "", review["summary"], ""]
    for i in review["items"]:
        out += [f"## {i['id']}. {questions[i['id']]}", "", f"**{i['verdict']}.** {i['answer']}", ""]
        for f in findings.get(i["id"], []):
            if f["source_id"] in i["source_ids"]:
                out += [f"> {' '.join(f['passage'].split())}", ">",
                        f"> [{f['source_id']}], passage {f.get('passage_check', 'not checked')}", ""]
        if i["weakness"]:
            out += [f"Weakness: {i['weakness']}", ""]
    used = {s for i in review["items"] for s in i["source_ids"]}
    out += ["## Sources", ""]
    for s in evidence["sources"]:
        if s["id"] in used:
            out.append(f"- [{s['id']}] {s['cite']}. {s.get('locator') or 'no locator'}. "
                       f"{s['access']}. {s['url']} Free full text: {s.get('full_text') or 'none found'}")
    out += ["", "## Search record", ""]
    out += [f"- Searched: {q}" for q in evidence.get("searches", [])]
    out += [f"- Could not open: {p}" for p in evidence.get("unopened", [])]
    out += [f"- Assumed: {a}" for a in plan["assumptions"]]
    calls = ledger(job)["calls"]
    minutes = sum(c.get("seconds", 0) for c in calls) / 60
    out += ["", f"Claude calls: {len(calls)}, {minutes:.0f} minutes, about ${sum(c['usd'] for c in calls):.2f}. "
            "Every source here was found and quoted by Perplexity. Open one before relying on it."]
    (job / "report.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"Wrote {job / 'report.md'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["start", "plan", "check", "review", "render"])
    parser.add_argument("job", type=Path)
    parser.add_argument("--model", choices=list(PRICES), default="claude-opus-5-6")
    args = parser.parse_args()
    globals()["cmd_" + args.command](args.job, args)


if __name__ == "__main__":
    main()
