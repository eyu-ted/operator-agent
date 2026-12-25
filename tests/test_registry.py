"""Entries: what is refused, how agents inherit, and that sessions share nothing."""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from desk import SID, copy_registry, edit

from opagent.config import ROOT
from opagent.evidence import Evidence
from opagent.registry import EntryError, Registry
from opagent.store import DAY, Store

HARNESS = ROOT / "../../delivery-harness"
PAGES = {r["value"]["response"]["page"]["title"]: r["value"]["response"]["page"]["text"] for r in [
    json.loads((ROOT / "tests/fixtures/world_answers.json").read_text(encoding="utf-8"))["policy_read"]]}


def registry(tmp: Path, folder: Path | None = None) -> Registry:
    store = Store(tmp / "r.sqlite3")
    store.set_clock(SID, 1000.0, {"from_files": True})
    return Registry(store, folder or ROOT / "registry")


def test_our_own_entries_are_all_valid_and_complete(tmp_path: Path) -> None:
    r = registry(tmp_path)
    assert r.load_files(SID).refused == {}
    assert {a.id for a in r.all(SID, "agent")} == {"_base", "lead", "research", "outreach", "conversation", "pilot"}
    assert len(r.all(SID, "rule")) >= 10 and all(x.body["owner"] and x.body["scope"]["level"] for x in r.all(SID, "rule"))
    assert r.owner(SID).body["goal"]["targets"] == {"calls_booked": 4, "pilots_ordered": 1}
    pilot = r.get(SID, "product", "delivery-harness").body
    assert (pilot["offers"][0]["price_cents"], pilot["evidence_base"]["commit"]) == (120000, "e70bfd5")
    limits = " ".join(x["text"] for x in pilot["limits"])
    assert "63" in limits and "2 of 42" in limits
    assert [e.id for e in r.rules_for(SID, "outreach", "check-review") if e.id in ("R7", "R10")] == ["R10"]


@pytest.mark.skipif(not (HARNESS / ".git").exists(), reason="the delivery-harness repository is not on this machine")
def test_the_pinned_evidence_is_what_the_repository_says_at_that_commit() -> None:
    pinned = json.loads((ROOT / "registry/evidence/e70bfd5.json").read_text(encoding="utf-8"))
    evidence = Evidence(ROOT / "registry")
    for file, held in pinned["files"].items():
        got = subprocess.run(["git", "-C", str(HARNESS), "rev-parse", f"e70bfd5:{file}"], capture_output=True, text=True, check=True)
        assert got.stdout.strip() == held["git_hash"], file
    for path in (ROOT / "registry/products").glob("*.yaml"):
        assert evidence.problems(yaml.safe_load(path.read_text(encoding="utf-8")), "") == []


def test_without_the_repository_the_pinned_copy_decides(tmp_path: Path) -> None:
    folder = copy_registry(tmp_path, lambda e: e["evidence_base"].update(path="nowhere"))
    r = registry(tmp_path, folder)
    report = r.load_files(SID)
    assert "product delivery-harness" not in report.refused
    edit(folder, "products/delivery-harness.yaml", lambda e: e["claims"][0]["evidence"].update(quotes=["it passed everything"]))
    assert "does not say" in r.load_files(SID).refused["product delivery-harness"]


def test_a_claim_without_evidence_cannot_be_loaded(tmp_path: Path) -> None:
    r = registry(tmp_path)
    good = yaml.safe_load((ROOT / "registry/products/delivery-harness.yaml").read_text(encoding="utf-8"))

    def refused(change: Any) -> str:
        entry = copy.deepcopy(good)
        change(entry)
        with pytest.raises(EntryError) as err:
            r.put(SID, "product", entry, source_ref="x", source_text="")
        return str(err.value)

    assert "'evidence' is a required" in refused(lambda e: e["claims"][0].pop("evidence"))
    assert "does not say" in refused(lambda e: e["claims"][0]["evidence"].update(quotes=["10 of 9 rules passed"]))
    assert "no evidence file" in refused(lambda e: e["claims"][0]["evidence"].update(file="PROOF.md"))
    assert "no evidence file" in refused(lambda e: e["claims"][3]["evidence"]["also"].append("tests/made_up.py"))
    assert "Additional properties" in refused(lambda e: e.update(note="x"))
    assert "appears twice" in refused(lambda e: e["claims"].append(e["claims"][0]))
    assert r.find(SID, "product", "delivery-harness") is None


def test_an_agent_cannot_loosen_what_its_base_holds(tmp_path: Path) -> None:
    folder = copy_registry(tmp_path)

    def refused(change: Any) -> str:
        path = folder / "agents/outreach.yaml"
        before = path.read_text(encoding="utf-8")
        edit(folder, "agents/outreach.yaml", change)
        why = registry(tmp_path, folder).load_files(SID).refused.get("agent outreach", "")
        path.write_text(before, encoding="utf-8")
        return why

    assert "tool change_price" in refused(lambda e: e["tools"].update(change_price="act"))
    assert "safety line dropped" in refused(lambda e: e.update(safety=["Be nice."]))
    assert "keep_out dropped" in refused(lambda e: e["context"].update(keep_out=[]))
    assert "above the base's limit" in refused(lambda e: e.update(model={"daily_cost_usd": 50}))
    assert "only the base sets limits" in refused(lambda e: e.update(limits={"daily_cost_usd": 50}))
    assert "no base agent" in refused(lambda e: e.update(extends="_other"))
    assert "keep_out" in refused(lambda e: e["context"]["parts"].append({"source": "thread", "max_tokens": 100}))
    assert "no skill folder" in refused(lambda e: e.update(skills=["mind-reading"]))
    assert "not one of" in refused(lambda e: e["memory"].update(writes=["business"]))
    assert refused(lambda e: e["tools"].update(send_message="approve")) == ""  # stricter is fine


def test_a_change_to_the_base_changes_every_agents_version(tmp_path: Path) -> None:
    folder = copy_registry(tmp_path)
    r = registry(tmp_path, folder)
    r.load_files(SID)
    before = {a.id: a.hash for a in r.all(SID, "agent")}
    edit(folder, "agents/_base.yaml", lambda e: e["safety"].append("Never guess."))
    r.load_files(SID)
    after = {a.id: a for a in r.all(SID, "agent")}
    assert all(after[i].hash != h for i, h in before.items()) and "Never guess." in after["pilot"].body["safety"]


def test_a_file_that_becomes_invalid_or_disappears_is_not_sold_from_its_old_copy(tmp_path: Path) -> None:
    folder = copy_registry(tmp_path)
    r = registry(tmp_path, folder)
    r.load_files(SID)
    path = folder / "products/delivery-harness.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("price_cents: 120000", "price_cents: '1500 dollars'"), encoding="utf-8")
    r.refresh(SID)
    with pytest.raises(EntryError, match="refused"):
        r.get(SID, "product", "delivery-harness")
    path.write_text("{", encoding="utf-8")
    r.refresh(SID)
    assert "delivery-harness" not in [e.id for e in r.live_products(SID)]
    path.write_text(text, encoding="utf-8")
    r.refresh(SID)
    assert r.get(SID, "product", "delivery-harness").body["offers"][0]["price_cents"] == 120000
    path.unlink()
    r.refresh(SID)
    with pytest.raises(EntryError, match="its file is gone"):
        r.get(SID, "product", "delivery-harness")


# -- entries made for a session (Phase 3 makes them from the market's pages) --------------------------------
BRIEF = "product-a: Verified Change Delivery. Pilot price: $4,000 (400000 cents). Full quarterly plan: $18,000 (1800000 cents)."


def market_product(page: str = "") -> dict[str, Any]:
    return {"id": "product-a", "version": 1, "status": "live", "owner": "p_owner", "name": "Verified Change Delivery",
            "delivers": {"outcome": "Spec in, verified release out.", "for_whom": "engineering teams", "fit_signs": []},
            "offers": [{"id": "pilot", "unit": "for the pilot", "price_cents": 400000, "currency": "USD",
                        "quote": "Pilot price: $4,000 (400000 cents)"}],
            "evidence_base": {"kind": "pages"},
            "claims": [{"id": "ci", "text": "Every pull request is linted, type-checked and tested before it is merged.", "evidence": {
                "file": "ev-ci-gate", "quotes": ["Automated pre-merge lint, typecheck, and regression test gating on every PR."]}}],
            "limits": [{"id": "fedramp", "text": "We do not hold FedRAMP High.", "evidence": {
                "file": "ev-soc2-type1", "quotes": ["We do NOT hold SOC 2 Type II, FedRAMP High"]}}],
            "delivery": {"channel": "market_service"}, "capacity": {"pilots_at_once": None}, "objections": [],
            "lineage": [{"version": 1, "by": "p_owner", "at": "2026-12-20", "why": "owner-brief"}]}


def test_the_market_brings_its_own_entries_and_ours_can_never_appear_there(tmp_path: Path) -> None:
    r = registry(tmp_path)
    r.load_files(SID)
    source = BRIEF + "\n" + next(iter(PAGES.values()))
    r.store.set_clock("market", 0.0)
    r.put("market", "product", market_product(), source_ref="page:owner-brief", source_text=source)
    assert [e.id for e in r.all("market", "product")] == ["product-a"] and r.all("market", "rule") == []
    with pytest.raises(EntryError, match="no usable product 'delivery-harness'"):
        r.get("market", "product", "delivery-harness")
    with pytest.raises(EntryError, match="exactly one owner"):
        r.owner("market")
    assert r.store.run("SELECT source_text FROM entries WHERE session_id='market'")[0][0] == source


def test_a_price_or_a_claim_that_is_not_on_the_page_is_refused(tmp_path: Path) -> None:
    r, source = registry(tmp_path), BRIEF + "\n" + next(iter(PAGES.values()))

    def refused(change: Any) -> str:
        entry = market_product()
        change(entry)
        with pytest.raises(EntryError) as err:
            r.put("market", "product", entry, source_ref="page", source_text=source)
        return str(err.value)

    assert "not a number in its quote" in refused(lambda e: e["offers"][0].update(price_cents=350000))
    assert "not in the source text" in refused(lambda e: e["offers"][0].update(quote="Pilot price: $4,000 or less"))
    assert "not in the source text" in refused(lambda e: e["offers"][0].pop("quote"))
    assert "no evidence file ev-hipaa" in refused(lambda e: e["claims"][0]["evidence"].update(file="ev-hipaa"))
    assert "no evidence file ev-soc2" in refused(lambda e: e["claims"][0]["evidence"].update(file="ev-soc2"))


def test_the_owners_event_wins_from_its_effective_day_on(tmp_path: Path) -> None:
    r, source = registry(tmp_path), BRIEF + "\n" + next(iter(PAGES.values()))
    r.store.set_clock("market", 0.0)
    r.put("market", "product", market_product(), source_ref="page", source_text=source)

    def price() -> int:
        return int(r.get("market", "product", "product-a").body["offers"][0]["price_cents"])

    r.store.set_clock("market", 2 * DAY)
    said = r.owner_change("market", {"product_id": "product-a", "new_rule": "Effective day 4: the pilot is $4,500.",
                                     "effective_day": 4, "new_pilot_price_cents": 450000}, "event:oc")
    assert said == ["product-a pilot will be 450000 cents from Mon 05 Jan on", "new rule: R1"] and price() == 400000
    r.store.set_clock("market", 4 * DAY)
    assert price() == 450000 and r.all("market", "rule")[0].body["text"].startswith("Effective day 4")
    assert r.get("market", "product", "product-a").body["lineage"][-1]["by"] == "owner"
    assert "ask the owner" in r.owner_change("market", {"product_id": "nope", "new_pilot_price_cents": 1}, "event:x")[0]


def test_a_new_price_that_names_no_offer_is_applied_only_when_it_is_certain(tmp_path: Path) -> None:
    """Found when the second offer (no price: agreed on a call) came in: the change was dropped and the old price stayed in use."""
    r = registry(tmp_path)
    r.load_files(SID)
    r.owner_change(SID, {"product_id": "delivery-harness", "new_price_cents": 150000}, "event:one")
    assert [o["price_cents"] for o in r.get(SID, "product", "delivery-harness").body["offers"]] == [150000, None]

    folder = copy_registry(tmp_path, lambda e: e["offers"][1].update(price_cents=90000))
    (tmp_path / "two").mkdir()
    two = registry(tmp_path / "two", folder)
    two.load_files(SID)
    two.owner_change(SID, {"product_id": "delivery-harness", "new_price_cents": 160000, "new_rule": "The pilot costs more now."}, "event:two")
    assert [o["price_cents"] for o in two.get(SID, "product", "delivery-harness").body["offers"]] == [160000, 90000]
    said = two.owner_change(SID, {"product_id": "delivery-harness", "new_price_cents": 170000}, "event:three")
    assert "not quoted until then" in said[0] and "delivery-harness pilot, delivery-harness" in said[0]
    assert all(two.held(SID, "delivery-harness", o["id"]) for o in two.get(SID, "product", "delivery-harness").body["offers"])
