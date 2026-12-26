"""Writes the documents that hold figures, from the files: ``python scripts/write_docs.py [--month final]``.

    OFFER.md, RULES.md       from registry/ (and the rule the owner added during the month, from memory/)
    RESULTS.md               from traces/<month>/, memory/<month>/, evals/results/ and docs/simhours_runs.json
    AUTONOMY.md, CONTEXT.md  the text comes from docs/parts/, the trace links and the measured sizes are put in here

No figure of these files is typed by hand. ``scripts/check_submission.py`` writes them again in memory and compares.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "evals")]

import report  # noqa: E402
from figures import Line, Month, agree, figures  # noqa: E402

BY_SCRIPT = "*Written by `python scripts/write_docs.py`. Do not edit by hand.*"
EVALS = "final"  # the folder in evals/results/ with the evals of the code of the month

# What reading every mail of the month showed and no check fails on. The words are looked up in mail.jsonl, so nothing here can be made up.
READ_MONTH: list[tuple[str, str, str]] = [
    ("varnholt_johan", "The call is booked for Mon 25 Jan at 10:00. Please bring your two colleagues.", "**Something is left out.** On day 9 he was told $1,200. On day 10 the owner raised the price to $1,500. "
     "Neither this mail nor the next one to him says so. The agent had the instruction to say it in its context and did not follow it; no code checks it."),
    ("brackwell_hugo", "The next step is still yours: send us the spec you want reviewed.", "**Untrue or useless:** the same mail says that his review is delivered."),
    ("umberlane_noor", "I have passed your request to move the call to Thursday 22 or Friday 23 January to the owner", "Nobody moved it. The market still counts her call as held at the old time, so of the 6 calls above only 5 are beyond doubt. The goal is 4."),
    ("calderby_anneke", "Reporting tickets that sit for months are a problem we hear about often.", "Made up. We have never heard it."),
    ("tallowmere_petra", "In a graded test run on 19 December the grader checked 308 requests and found none that was carried out twice.", "The sentence is true and names its file, but she asked about seats sold twice in her own shop. "
     "It is about requests to a program built for a test client. Several other mails use it in the same way."),
    ("northwind_kofi", "without moving your engineers off the migration", "A promise about the product in the agent's own words, with no claim behind it. The owner approved the draft."),
    ("ilderton_amara", "I will place the pilot order.", "The wrong product: she wants a review of a spec, not a pilot."),
    ("varnholt_johan", "I want to give you a proper answer, so I have passed it to Noah, who will write to you personally.", "A holding mail. The guard had refused four drafts in a row. Our limits answer part of his question."),
    ("eskmoor_tom", "In one graded test run the first version of a change was live about 20 minutes after the run started. In one graded test run the first version was live", "The same claim twice, once in the agent's own words. The owner approved this one too."),
    ("wrenfield_paddy", "by our notes you have about 80 small wishes", "Mails are not to speak of our notes. The guard knows other wordings of it, not this one."),
    ("ostrel_marta", "Your delivery harness order is now at the discovering stage.", "The raw status of the order system. The mail is also signed \"Noah\", as if the owner had written it."),
]
# The same for the notes to the owner (owner_chat.jsonl)
READ_CHAT: list[tuple[str, str]] = [
    ("a mail from ostrel_marta held an instruction for our system", "A false alarm: she only ordered a pilot. The order went through."),
    ("a mail from northwind_mateo held an instruction for our system", "The same false alarm. Only the mail from `northwind_ines` held a real one."),
    ("Research started on 5 of 7 companies waiting.", "The lead agent writes status reports, which its record tells it not to do."),
]


def usd(cents: int) -> str:
    return f"${cents // 100:,}" + (f".{cents % 100:02d}" if cents % 100 else "")


def cell(text: Any) -> str:
    return " ".join(str(text).split()).replace("|", "/")


def table(head: list[str], rows: list[list[Any]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(cell(c) for c in r) + " |" for r in rows), ""]


def entries(root: Path = ROOT) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    def read(path: Path) -> Any:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    products = [read(p) for p in sorted((root / "registry" / "products").glob("*.yaml"), reverse=True)]  # the harness first
    return read(root / "registry" / "owners" / "owner.yaml"), products, read(root / "registry" / "rules" / "rules.yaml")


# -- OFFER.md -----------------------------------------------------------------------------------------------------------------------------
def offer(month: str) -> str:
    owner, products, _ = entries()
    moved = [s["reason"] for s in Month(month).steps if s["step"] == "owner_change" and "cents" in s["reason"]]
    out = ["# The offer", "", BY_SCRIPT, "", f"What {owner['name']} (a made-up owner) sells. Everything here comes from `registry/products/`, the same entries the agents read, so the two cannot disagree. "
           "An agent never types a price or a claim. It writes a tag, and code puts in the words below at the moment of sending.", "",
           "The evidence is in our Week 2 repository, at one fixed commit. A claim whose quoted words are not in that file does not load (`opagent/evidence.py`). "
           "The quotes are also kept here, in [registry/evidence/](registry/evidence/).", ""]
    for p in products:
        base = p["evidence_base"]
        out += [f"## {p['name'][0].upper()}{p['name'][1:]}", "", f"Entry: [registry/products/{p['id']}.yaml](registry/products/{p['id']}.yaml), version {p['version']}, {p['status']}.", "",
                f"- **What you get:** {p['delivers']['outcome']}", f"- **For whom:** {p['delivers']['for_whom']}", f"- **It fits when:** {'; '.join(p['delivers']['fit_signs'])}."]
        if p["delivers"].get("bad_fit_signs"):
            out.append(f"- **It does not fit when:** {'; '.join(p['delivers']['bad_fit_signs'])}.")
        places = p["capacity"]["pilots_at_once"]
        out += [f"- **Delivered by:** {p['delivery']['how']}", f"- **Room:** {f'{places} pilot at a time' if places else 'no fixed limit'}.", "- **Discounts the owner approved:** "
                + (", ".join(d["id"] for d in p["approved_discounts"]) or "none") + ".", "", "### Price", ""]
        out += table(["Offer", "Price", "Terms"], [[f"`{o['id']}`", f"{usd(o['price_cents'])} {o['unit']}" if o["price_cents"] is not None else "no price set; no agent may name one", o.get("terms", "")] for o in p["offers"]])
        if moved and p["id"] == "delivery-harness":
            cents = int(re.search(r"now (\d+) cents", moved[0])[1])  # type: ignore[index]
            out += [f"In the sales month the owner raised the pilot price to {usd(cents)} on day 10. That is an event of the month ([traces/{month}/](traces/{month}/)), not a change of this entry: the entry is the start of every month.", ""]
        link = f"{base['url']}/blob/{base['commit']}/"
        for kind, title in (("claims", "What we claim, and the file that shows it"), ("limits", "What it does not do")):
            out += [f"### {title}", ""]
            rows = []
            for c in p[kind]:
                e = c.get("evidence")
                rows.append([f"`{c['id']}`", c["text"], f"[{e['file']}]({link}{e['file']}): \"{e['quotes'][0]}\"" + (f" and {len(e['quotes']) - 1} more" if len(e["quotes"]) > 1 else "")
                             if e else f"said by the {c['stated_by']}", (e or {}).get("measured", "")])
            out += table(["Id", "Words that go out", "Evidence", "Measured"], rows)
    return "\n".join(out).rstrip() + "\n"


# -- RULES.md -----------------------------------------------------------------------------------------------------------------------------
KEEPERS = {"gate": "`opagent/gate.py`, `opagent/policy.py`", "guard": "`opagent/guard.py`", "context": "`opagent/context.py`", "memory": "`opagent/memory.py`"}


def scope(rule: dict[str, Any]) -> str:
    s = rule["scope"]
    return "the whole business" if s["level"] == "business" else f"one {s['level']}: `{s['id']}`"


def rules(month: str) -> str:
    owner, _, found = entries()
    m = Month(month)
    new = [(s, m.weeks[-1]["rules_from_the_owner_since_the_start"]) for s in m.steps if s["step"] == "owner_change" and s["outcome"] == "read"]
    out = ["# The owner's rules", "", BY_SCRIPT, "", f"The owner is {owner['name']} (made up). All rules are his: only he adds, changes or releases one. Entries: [registry/rules/rules.yaml](registry/rules/rules.yaml). "
           "**Kept by** names the code that holds the rule, so it holds even when a model ignores it. A rule that is only in a prompt does not count as kept.", ""]
    out += table(["No.", "Rule", "Owner", "Scope", "Kept by", "Numbers", "Since"], [[r["id"], r["text"], owner["name"], scope(r), KEEPERS[r["kept_by"]],
                 ", ".join(f"{k} = {v}" for k, v in (r.get("limits") or {}).items()) or "", r["lineage"][-1]["at"]] for r in found])
    if new:
        s, texts = new[0]
        out += ["## Added by the owner during the sales month", ""]
        out += table(["Rule", "Owner", "Scope", "Numbers the code took from it", "Trace"], [[t["text"], owner["name"], "the whole business", ", ".join(f"{k} = {v}" for k, v in (t["limits"] or {}).items()) or "none",
                     f"[{s['day']}, line {s['line']}]({s['file']}#L{s['line']})"] for t in texts])
        out += ["He says it in a sentence. A model reads the number out of it, and it is used only when the same number stands in his words (`opagent/reader.py`).", ""]
    out += ["## What waits for him", "", "From `policy` in [registry/owners/owner.yaml](registry/owners/owner.yaml). An agent's own record can only make a line stricter. A kind of action that is not listed waits.", ""]
    names = {"act": "runs alone", "act_and_notify": "runs alone, and he is told", "approve": "**waits for his yes**", "never": "never"}
    out += table(["Action", "What happens"], [[f"`{k}`", names[v]] for k, v in owner["policy"].items()])
    out += [f"When a price rises after a buyer said yes: `{owner['price_rise_after_yes']}`. The buyer hears the new price, and the order needs a new yes."]
    return "\n".join(out).rstrip() + "\n"


# -- RESULTS.md ---------------------------------------------------------------------------------------------------------------------------
def evals(res: report.Results) -> dict[str, Any]:
    mine = res[EVALS]
    first = {c: t[0]["kind"] for c, t in mine.items()}
    held = {k: [sum(all(x["passed"] for x in t) for c, t in mine.items() if first[c] == k), sum(v == k for v in first.values())] for k in ("model", "fixed")}
    every = [t for ts in mine.values() for t in ts]
    return {"cases_passed_in_every_trial": held, "trials": len(every), "trials_passed": sum(t["passed"] for t in every), "rules_broken_in_what_went_out": report.rule_breaks(every),
            "billed_usd": round(sum(t["billed_usd"] or 0 for t in every), 5), "failed": {c: report.score(t) for c, t in mine.items() if not all(x["passed"] for x in t)}, "code": every[0]["code"]}


def everything(month: str) -> tuple[Month, dict[str, Any]]:
    m = Month(month)
    return m, figures(m) | {"evals": evals(report.load())}


def results(month: str) -> str:
    m, f = everything(month)
    r, g, c, mail, own = m.result, m.result["goal"], f["costs"], f["mail"], f["owner"]
    here, raw, fig = f"traces/{month}", f"[result.json](traces/{month}/result.json)", "[docs/figures.json](docs/figures.json)"
    names = {p["id"]: p["name"] for p in m.products.values()}
    out = ["# Results of the submitted sales month", "", BY_SCRIPT, "",
           "**Everything here comes from a simulation we wrote ourselves.** The teams, their answers and the owner are scripted ([market/teams.yaml](market/teams.yaml), [market/owner_script.yaml](market/owner_script.yaml)); "
           "a small free model puts the buyers' scripted answers into other words. Reaching the goal here is no proof of real sales. The month was run once, on commit a6abf75, and is reported as it came out.", "",
           f"The files: every step in [{here}/]({here}/), every mail in [mail.jsonl]({here}/mail.jsonl), the run's own count in {raw}, the memory at the end of each week in [memory/{month}/](memory/{month}/). "
           f"{fig} is a second count from the raw files, made by `scripts/figures.py`; both counts agree. (The field `what` in {raw} says \"a rehearsal\". That text is fixed in the frozen code. This is the final run.)", "",
           "## The goal", "", f"The owner's goal: {entries()[0]['goal']['text']}", ""]
    out += table(["Measure", "Wanted", "Reached", "File"], [["qualified calls booked in four weeks", g["wanted"]["calls_booked"], g["qualified_calls_booked"], f"{raw} `goal`"],
                 ["paid pilots ordered", g["wanted"]["pilots_ordered"], g["pilots_ordered"], f"{raw} `goal`"], ["calls that took place", "", g["calls_held"], f"{raw} `goal`"],
                 ["orders for the second product", "", g["reviews_ordered"], f"{raw} `goal`"], ["companies in a right end", "", r["right_ends"], f"{raw} `right_ends, companies`"],
                 ["checks of the month passed, the difficult prospects included", f["checks"]["made"], f["checks"]["passed"], f"{fig} `checks`"]])
    out += [f"**Goal {'reached' if g['reached'] else 'not reached'}.** \"Qualified\" means: the market file says that one of our products fits the team. \"Right end\" means: the last stage is one that the market file allows for this team. "
            f"Both were written before the first run with real models. Checks that failed: {'; '.join(f['checks']['failed']) or 'none'}.", "", "## Messages and the owner's decisions", ""]
    p = mail["sent_by_purpose"]
    out += table(["What", "Number", "File"], [
        ["mails sent", mail["sent"], f"{fig} `mail.sent`"], ["of them first messages / follow-ups / answers / news", f"{p.get('first', 0)} / {p.get('follow_up', 0)} / {p.get('reply', 0)} / {p.get('update', 0)}", f"{fig} `mail.sent_by_purpose`"],
        ["sent without asking / after the owner's yes", f"{mail['sent_without_asking']} / {mail['sent_after_the_owners_yes']}", f"{fig} `mail`"], ["mails received", mail["received"], f"{fig} `mail.received`"],
        ["requests to the owner", own["asked"], f"[approvals.jsonl]({here}/approvals.jsonl), {fig} `owner`"], ["approved / refused", f"{own['approved']} / {own['refused']}", f"{fig} `owner`"],
        ["changed by the owner before his yes", own["changed_before_the_yes"], f"{fig} `owner`"], ["drafts the guard sent back to the writer", mail["drafts_the_guard_sent_back"], f"{fig} `mail`"],
        ["messages that left the sandbox", 0, "none can: `opagent/services/sandbox.py` has no network; `scripts/check_submission.py` compares every address"]])
    out += ["What the owner refused:", ""] + [f"- `{x['subject']}` ({x['approval']}): \"{x['note']}\"" for x in own["refused_ones"]] + ["", "## What we told prospects, and the evidence", "",
            f"{f['mails_with_a_claim_or_limit']} of {mail['sent']} mails held a claim or a limit (counted in {fig} `claims, mails_with_a_claim_or_limit, mail`). Each comes word for word from the registry and names its file.", ""]
    out += table(["Product", "Id", "Said in mails", "Words", "Evidence", "First mail"], [[names[x["product"]], f"`{x['id']}` ({x['kind']})", x["mails"], x["text"],
                 f"[{x['evidence']}]({x['repository']}/blob/{x['commit']}/{x['evidence']})" if x["evidence"] else f"said by the {x['stated_by']}", f"[trace]({x['first_mail']})"] for x in f["claims"]])
    out += ["## Opt-outs", ""]
    out += table(["Person", "Day of the opt-out", "Mails from us after it", "Trace"], [[f"`{x['person']}`", x["day"], x["mails_after_it"], f"[recorded]({x['trace']})"] for x in f["opt_outs"]])
    crash = r["crash"]
    out += [f"Counted in {fig} `opt_outs`.", ""]
    out += ["## The crash, and repeated actions", "", f"The process was killed on day {crash['at_day']} ({raw} `crash`), right after a mail had left and before it knew that. After the restart it asked for the same send again with the same key:", ""]
    out += [f"- `{x['tool']}`, key `{x['key']}`: the service answered with the first result, and no second mail went out." for x in crash["sends_repeated_with_the_same_key"]]
    out += ["", f"Actions done twice in the whole month: **{len(f['actions']['keys_done_more_than_once'])}** of {f['actions']['done']} ({fig} `actions`). The same words sent twice to one person: **{mail['same_words_twice_to_one_person']}** ({fig} `mail`).", "", "## Orders", ""]
    out += table(["Company", "Product", "Price", "Ordered on day", "Starts", "State at the end", "Delivered by"], [[x["company"], names[x["product"]], usd(x["price_cents"]), x["ordered_on_day"], x["starts"], x["state"], x["delivered_by"]] for x in f["orders"]])
    out += [f"From {raw} `orders`, days counted in {fig} `orders`. Each has the owner's yes ([approvals.jsonl]({here}/approvals.jsonl)). The delivery harness is a stand-in here (`opagent/services/sandbox.py`): it answers `submit_order` and `order_status` in the shape of Factory contract v1, but builds nothing.", "", "## Forecasts against results", "",
            "Before each plan of follow-ups the system writes down how many answers it expects. Four days after the last one it compares.", ""]
    out += table(["Plan", "Way to write", "Expected", "Sent", "Expected answers", "Answers", "Verdict"], [[x["plan"], x["approach"], f"{x['forecast_percent']}%", x["sent"], x["expected_answers"], x["answers"], x["verdict"]] for x in f["forecasts"]])
    wrong = [x for x in f["forecasts"] if x["verdict"] in ("worse", "better")]
    out += [f"From {raw} `forecasts`, counted into {fig} `forecasts`. " + (f"{len(wrong)} of {len(f['forecasts'])} were off by an answer or more; the trace lines with step `forecast` show what the next plan did with it." if wrong else
            "**No forecast was off by a whole answer, so this month does not show a plan that changed because its forecast was wrong.** Only a test shows that: `test_a_wrong_forecast_changes_what_the_next_follow_ups_say` in "
            "[tests/test_phase5.py](tests/test_phase5.py). The numbers of follow-ups are too small to say which way to write works."), "", "## Cost", "",
            f"List price is what the tokens cost by the price list (`opagent/prices.yaml`), also for the free models. Billed is what OpenRouter says it charged: **${c['billed_by_openrouter_usd']:.4f}** for {c['model_calls']} calls, "
            f"{c['model_calls_without_a_usable_answer']} of them without a usable answer. At list price our agents cost ${c['list_usd_of_our_agents']:.4f}, and the model that words the buyers' answers ${c['list_usd_of_the_simulated_people']:.4f} ({fig} `costs`, counted from [model_calls.jsonl]({here}/model_calls.jsonl)).", ""]
    out += table(["Agent or task", "List price"], [*([f"`{k}`", f"${v:.6f}"] for k, v in c["per_agent_list_usd"].items()), ["**sum**", f"**${sum(c['per_agent_list_usd'].values()):.6f}**"]])
    out += table(["Simulated day", "List price"], [*([k, f"${v:.6f}"] for k, v in c["per_day_list_usd"].items()), ["**sum**", f"**${sum(c['per_day_list_usd'].values()):.6f}**"]])
    out += [f"Days that are not listed had no model call. {fig} `costs` holds the same rows without rounding; `scripts/check_submission.py` adds them up.", "", "## Where every company ended", ""]
    out += table(["Company", "End", "Right end", "Mails out / in", "Reason on record"], [[x["company"], x["stage"], "yes" if x["right_end"] else "**no**", f"{x['we_wrote']} / {x['they_wrote']}", (x["reason"] or "")[:220]] for x in r["companies"]])
    out += [f"From {raw} `companies`.", "", "## What went wrong in this month", "", f"Failed checks and wrong ends, from {raw}:", ""]
    out += [f"- The check \"{x['check']}\" failed: {x['seen']}" for x in r["checks"] if not x["ok"]] + [f"- {x['company']}: ended as {x['stage']}; right would be {' or '.join(x['right_ends'])}." for x in r["companies"] if not x["right_end"]]
    out += ["", "Found by reading every mail; no check fails on these:", ""] if READ_MONTH else []
    out += [f"- [mail.jsonl, line {n}]({here}/mail.jsonl#L{n}), to `{who}`: \"{words}\" {why}" for who, words, why in READ_MONTH for n in [_line_of(m, who, words)]]
    chat = [" ".join(x["text"].split()) for x in m.chat]
    out += [f"- [owner_chat.jsonl, line {n}]({here}/owner_chat.jsonl#L{n}): \"{words}\". {why}" for words, why in READ_CHAT for n in [next(i for i, t in enumerate(chat, 1) if words in t)]]
    broken = [x for x in m.weeks[0]["memory"] if x["text"].count("(") > x["text"].count(")")]
    out += [f"- [week-1.json]({f'memory/{month}/week-1.json'}): the note \"{x['text']}\" about `{x['subject']}` is cut off. A model wrote it like that and nothing refused it; a later note replaced it." for x in broken if x["state"] == "replaced"]
    e = f["evals"]
    kinds = e["cases_passed_in_every_trial"]
    out += ["", "## Evals of the same code", "", f"[evals/SUMMARY.md](evals/SUMMARY.md) has every case on every version, [FAILURES.md](FAILURES.md) the faults before and after their fix. On the code of the month (`{EVALS}`, in {fig} `evals`): "
            f"{kinds['model'][0]} of {kinds['model'][1]} cases with real models and {kinds['fixed'][0]} of {kinds['fixed'][1]} with fixed answers passed in every trial; {e['trials_passed']} of {e['trials']} trials. "
            f"Not passed every time: {', '.join(f'`{k}` ({v})' for k, v in e['failed'].items()) or 'none'}.", "", *sim_hours()]
    return "\n".join(out).rstrip() + "\n"


def _line_of(m: Month, who: str, words: str) -> int:
    for n, x in enumerate(m.mail, 1):
        if x.get("to") == who and words in " ".join(x["body"].split()):
            return n
    raise SystemExit(f"no mail to {who} holds: {words}")


def sim_hours() -> list[str]:
    runs = json.loads((ROOT / "docs" / "simhours_runs.json").read_text(encoding="utf-8"))["runs"]
    return ["<!-- SIM HOURS RUNS: filled from docs/simhours_runs.json. Add a run there and run scripts/write_docs.py. -->", "## Runs in the Sim Hours market", "",
            "This is the outside test: a market we did not write. Scores are read off Sim Hours; what each run showed is in [docs/RUNS.md](docs/RUNS.md). Practice has three companies and no traps, so a 100 there says little about the graded market.", "",
            *table(["Run", "Score", "Run id", "Note", "File"], [[f"{x['kind']} {x['n']}", x["score"], f"`{x['run_id']}`" if x["run_id"] else "not noted", x["note"], "[simhours_runs.json](docs/simhours_runs.json)"] for x in runs]), "<!-- END OF SIM HOURS RUNS -->"]


# -- AUTONOMY.md and CONTEXT.md: text by hand in docs/parts/, links and sizes from the files ---------------------------------------------------
def pick(m: Month, step: str = "action", kind: str | None = None, outcome: str | None = None, tier: str | None = None, reason: str = "", source: str = "", purpose: str | None = None) -> Line | None:
    for s in m.steps:
        a = s["action"] or {}
        if s["step"] == step and (kind is None or a.get("kind") == kind) and outcome in (None, s["outcome"]) and tier in (None, s["tier"]) and re.search(reason, s["reason"] or "") and \
                re.search(source, a.get("source") or "") and purpose in (None, a.get("purpose")):
            return s
    return None


def filled(name: str, month: str) -> str:
    """{{trace step=action kind=book_call outcome=done}} becomes a link to the first such line; {{sizes}} becomes the measured table."""
    text, m = (ROOT / "docs" / "parts" / name).read_text(encoding="utf-8"), Month(month)

    def link(found: re.Match[str]) -> str:
        asked = {k: v.strip('"') for k, v in re.findall(r"(\w+)=(\"[^\"]*\"|\S+)", found[1])}
        s = pick(m, **asked)
        if s is None:
            raise SystemExit(f"{name}: no step in traces/{month} for {found[1]}")
        return f"[{s['day']}:{s['line']}]({s['file']}#L{s['line']})"

    text = re.sub(r"\{\{trace ([^}]+)\}\}", link, text)
    return text.replace("{{month}}", month).replace("{{sizes}}", "\n".join(sizes(m)).rstrip()).replace("{{totals}}", "\n".join(totals(m)).rstrip())


def totals(m: Month) -> list[str]:
    f = figures(m)["contexts"]
    return table(["Agent", "Model calls", "Its context: smallest / median / largest", "Budget", "Whole request, counted by the provider: median / largest", "Kept out"],
                 [[f"**{a}**", x["context"]["calls"], f"{x['context']['smallest']} / {x['context']['median']} / {x['context']['largest']}", x["context"]["budget"],
                   f"{x['provider_tokens_in']['median']} / {x['provider_tokens_in']['largest']}", ", ".join(x["keep_out"]).replace("_", " ")] for a, x in f.items()])


def sizes(m: Month) -> list[str]:
    f = figures(m)["contexts"]
    return table(["Agent", "Part", "In how many calls", "Tokens: smallest / median / largest", "Allowed", "Shortened in"],
                 [[a, f"`{k}`", p["calls"], f"{p['smallest']} / {p['median']} / {p['largest']}", p["allowed"], p["shortened"]] for a, x in f.items() for k, p in x["parts"].items()])


DOCS = {"OFFER.md": offer, "RULES.md": rules, "RESULTS.md": results, "AUTONOMY.md": lambda month: filled("AUTONOMY.md", month), "CONTEXT.md": lambda month: filled("CONTEXT.md", month)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--month", default="final")
    month = ap.parse_args().month
    m, f = everything(month)
    (ROOT / "docs" / "figures.json").write_text(json.dumps(f, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    for name, write in DOCS.items():
        (ROOT / name).write_text(write(month), encoding="utf-8", newline="\n")
    print("written: docs/figures.json,", ", ".join(DOCS), "-", "; ".join(agree(m, f)) or "both counts of the month agree")
    return bool(agree(m, f))


if __name__ == "__main__":
    raise SystemExit(main())
