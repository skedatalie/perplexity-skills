#!/usr/bin/env python3
"""Lets Claude plan and judge a research job that this agent carries out.

  start  JOB            make the job folder (then write JOB/task.md)
  plan   JOB            a paid Claude call: task.md -> plan.json
  check  JOB            free: is evidence.json complete? are passages on their pages?
  review JOB            a paid Claude call: evidence.json -> review.json
  render JOB            free: review.json + evidence.json -> report.md

Standard library and curl only. The API key never appears here: the platform's credential
vault adds it to requests to api.anthropic.com. Every call is logged in
JOB/ledger.json, and a call that could pass the job's limits is refused.
"""
import argparse, html, json, os, re, subprocess, sys, tempfile, time
import urllib.request
from pathlib import Path

URL = os.environ.get("CLAUDE_API_URL", "https://api.anthropic.com/v1/messages")
PRICES = {"claude-opus-5-6": (4.0, 20.0), "claude-sonnet-5-6": (2.0, 10.0)}  # USD per 1M tokens
EFFORT = "xhigh"
MAX_OUTPUT = 128000            # the model's own maximum, thinking included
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

    for attempt in (1, 2):
        try:
            code, retry_after, text = post(body, headers)
            if code == 200:
                reply = read_stream(text)
                break
        except (ConnectionError, ValueError) as e:
            entry["status"] = "no reply"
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
                 answered_by=reply.get("model"), status=reply.get("stop_reason"))
    save(job / "ledger.json", log)
    if reply.get("stop_reason") != "end_turn":
        stop(f"Claude stopped early ({reply.get('stop_reason')}). Nothing was saved.")
    texts = [b["text"] for b in reply.get("content", []) if b.get("type") == "text"]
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
        with urllib.request.urlopen(request, timeout=20) as r:
            if not r.headers.get_content_type().startswith("text/"):
                return None
            raw = r.read(5_000_000).decode(r.headers.get_content_charset() or "utf-8", "replace")
    except Exception:
        return None
    raw = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", raw)
    raw = re.sub(r"</?(?:a|abbr|b|cite|em|i|mark|q|small|span|strong|sub|sup|u)\b[^>]*>", "", raw,
                 flags=re.I)
    return plain(html.unescape(re.sub(r"<[^>]+>", " ", raw)))


def cmd_check(job, _):
    plan, evidence = load(job / "plan.json"), load(job / "evidence.json")
    found = problems_in(plan, evidence)
    if found:
        stop("fix evidence.json, then check again:\n- " + "\n- ".join(found))
    urls = {s["id"]: s["url"] for s in evidence["sources"]}
    pages, counts = {}, {"on page": 0, "not on page": 0, "not checked": 0}
    for item in evidence["items"]:
        for f in item.get("findings", []):
            url = urls[f["source_id"]]
            if url not in pages:
                pages[url] = page_text(url)
            page = pages[url]
            f["passage_check"] = ("not checked" if page is None else
                                  "on page" if plain(f["passage"]) in page else "not on page")
            counts[f["passage_check"]] += 1
            if f["passage_check"] == "not on page":
                print(f"item {item['id']}: this passage was not found at {url}: {f['passage'][:90]}")
    save(job / "evidence.json", evidence)
    print("Evidence is complete. Passages: " + ", ".join(f"{v} {k}" for k, v in counts.items()))


def cmd_review(job, args):
    plan, evidence = load(job / "plan.json"), load(job / "evidence.json")
    found = problems_in(plan, evidence)
    if found:
        stop("run check first:\n- " + "\n- ".join(found))
    if any("passage_check" not in f for i in evidence["items"] for f in i.get("findings", [])):
        stop("some passages are new since the last check. Run check first.")
    user = json.dumps({"task": (job / "task.md").read_text(encoding="utf-8"),
                       "plan": plan, "evidence": evidence}, ensure_ascii=False)
    review = ask_claude(job, "review", prompt("review.md"), user, REVIEW_SCHEMA, args.model)
    if sorted(ids_of(review)) != sorted(ids_of(plan)):
        stop("the review doesn't cover each item of the plan exactly once. Nothing was saved.")
    known = {s["id"] for s in evidence["sources"]}
    unknown = {s for i in review["items"] for s in i["source_ids"]} - known
    if unknown:
        stop(f"the review cites sources that don't exist: {sorted(unknown)}. Nothing was saved.")
    save(job / "review.json", review)
    reviews = sum(c["stage"] == "review" and c["status"] == "end_turn"
                  for c in ledger(job)["calls"])
    gaps = [i for i in review["items"] if i["follow_up_searches"]]
    if gaps and reviews <= FOLLOW_UPS:
        print("FOLLOW UP on these, add what you find to evidence.json, then check and review:")
        for i in gaps:
            print(f"- {i['id']}: " + " | ".join(i["follow_up_searches"]))
    else:
        print("Review done. Run render.")


def cmd_render(job, _):
    plan, evidence, review = (load(job / f"{n}.json") for n in ("plan", "evidence", "review"))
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
    out += ["", f"Claude calls: {len(calls)}, about ${sum(c['usd'] for c in calls):.2f}. "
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
