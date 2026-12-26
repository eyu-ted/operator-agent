"""The price and claim guard: the last look at the words before they leave.

An agent never writes an amount or a promise about a product. It writes tags, and this file fills them in at the moment of
sending, from the registry entry in force then:

    {price:pilot}      "$1,200 for a pilot of 5 accepted changes"
    {discount:id}      a lower price the owner approved for this lead
    {claim:id}         the exact sentence of the product's entry that its evidence file backs
    {limit:id}         a sentence about what the product does not do
    {outcome}          what the product delivers, in the owner's words
    {owner}            the owner's name

Everything outside a tag is searched for money, percentages, discounts and statements about what we can do. It is a filter
made of word lists: it stops the forms listed here and in the tests, not every sentence a person could think of. When it is
unsure it refuses, because a refused draft costs one more try and a wrong promise cannot be taken back.
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from opagent.policy import Action
from opagent.registry import Entry, EntryError, Registry

SIGN = {"USD": "$", "EUR": "\u20ac", "GBP": "\u00a3"}
WHOLE = re.compile(r"\W*(?:you \w+|(?:your|our) \w+ \w+[^.]*, (?:and )?(?:you|we)\b|we \w+[^.]*, (?:and )?you\b)", re.I)  # "you send ..., you get back ...", "your team sends ..., we return ..."
SAID_NO = re.compile(r"\b(?:answer|decision|reply)\b[^.]{0,40}\b(?:is|was|came back(?: as)?) (?:a )?no\b|\b(?:declined|refused|turned down|did not (?:allow|approve|agree))\b|\bprices? (?:still )?(?:stands?|stays?|remains?)\b"
                     r"|\b(?:stays?|remains?) at \{price|\b(?:no|not|cannot|can't|unable|won't)\b[^.]{0,50}\b(?:discount|lower (?:the |its |our )?price|reduction)\b", re.I)
TAG = re.compile(r"\{(price|discount|claim|limit):([a-z0-9_.-]+)\}|\{(owner|outcome)\}")

_ONES = "two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|" \
        "nineteen"
_TENS = "twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
WORD_NUMBER = rf"(?:{_ONES}|{_TENS})"
NUMBER = rf"(?:\d[\d.,]*|{WORD_NUMBER}(?:[ -]{WORD_NUMBER})*)"
UNIT = r"(?:changes?|months?|weeks?|days?|seats?|users?|developers?|hours?|quarters?|years?|sprints?|pilots?|reviews?|specs?)"
PRICE_WORD = r"(?:prices?|priced|costs?|fees?|charges?|charged|rates?|pay|paid|budget|quotes?|quoted|invoices?|bill|total)"

# Money in any form. No currency sign, code or word may stand outside a tag, with or without a number.
MONEY = [
    (re.compile(r"[$\u20ac\u00a3\u00a5\u20b9\u20bf\u00a2]"), "a currency sign"),
    (re.compile(r"(?<![a-z])(?:usd|eur|gbp|dollars?|euros?|pounds?|bucks?|cents?|quid|grand)(?![a-z])", re.I), "a currency word"),
    (re.compile(r"\b\d[\d.,]*\s?k\b", re.I), "an amount like 4k"),
    (re.compile(rf"\b(?:an?|{NUMBER}|few|couple of|several)[ -]?(?:hundred|thousand|million)\b", re.I), "an amount in words"),
    (re.compile(rf"\b(?:{WORD_NUMBER}|zero|one|oh)(?:[ -](?:{WORD_NUMBER}|zero|one|oh)){{2,}}\b", re.I), "a number spelled out"),
    (re.compile(r"\b\d{1,3}(?:[ ,.'\u2019]\d{3})+\b"), "a large number"),
    (re.compile(r"\d{3,}"), "a number of 100 or more"),
    (re.compile(rf"(?<!\bat )(?<!\bby )(?<!\bto )(?<!\buntil )(?<!\bfrom )\b(?:{_ONES})[ -](?:{_TENS})\b", re.I), "an amount in words"),
    (re.compile(r"\b\w(?:[ ._*-]\w\b){3,}"), "something spelled letter by letter"),
    (re.compile(rf"\b(?:comes? to|works? out (?:at|to)|adds? up to|set you back|run you|all in for|only|just|under|below)\s+{NUMBER}\b"
                rf"(?!\W*(?:accepted |more |short |small |open )?(?:{UNIT}|minutes?|people|calls?|questions?|things?|points?))", re.I),
     "an amount without its unit"),
    (re.compile(rf"\b{PRICE_WORD}\b(?:\W+\w+){{0,3}}?\W+{NUMBER}\b(?!\W*(?:accepted )?(?:{UNIT}|minutes?|people|calls?|"
                r"questions?|am|pm)\b)", re.I), "a number next to a price word"),
    (re.compile(rf"\b{NUMBER}\s*(?:per|an?|each|/)\s*(?:accepted )?{UNIT}\b", re.I), "a rate"),
    (re.compile(rf"\b{NUMBER} (?:each|apiece|times {NUMBER})\b", re.I), "a rate"),
    (re.compile(r"%|\bper ?cent\b|\bpct\b|\bpercentage\b|\bbasis points?\b", re.I), "a percentage"),
]
# A year is no amount, but only where a sentence uses it as a year: "2030 all in" is a price.
YEAR = re.compile(r"\b((?:in|since|by|until|during|early|late|mid|of|year|q[1-4]|jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|"
                  r"january|february|march|april|june|july|august|september|october|november|december),? )20[2-3]\d\b", re.I)
LINK = re.compile(r"https?:|\bwww\.|\b[\w.+-]+@[\w-]+\.\w+|\b[\w-]+\.(?:com|net|org|io|co|dev|ai|app|example|me|ly)\b", re.I)
# Offers of a lower price, however they are put. Allowed only where the sentence refuses it or leaves it to the owner.
DISCOUNT = re.compile(
    r"\b(?:half|third|quarter|fifth|tenth)[ -](?:the )?(?:price|off|cost|less|cheaper|lower)\b|\bhalf of (?:the|our) (?:price|cost|fee)\b|"
    r"\bdiscount\w*\b|\bon the house\b|\bfree of charge\b|\bfor free\b|\bgratis\b|\bcomplimentary\b|\bat no (?:cost|charge)\b|"
    r"\b(?:no|without) (?:charge|fee|cost)\b|\bwaiv\w+\b|\b(?:two|three|four|\d)[ -]for[ -](?:one|two|three|\d)\b|"
    rf"\b(?:first|one|extra|a|the|your|this)\W+(?:\w+\W+){{0,2}}?{UNIT}\W+(?:is |are |for |comes? )?free\b|(?<!\bthe first )(?<!\bthe next )\bfree {UNIT}\b|"
    r"\bfree (?:trial|setup|onboarding)\b|\boff (?:the|your|our) (?:\w+ )?(?:price|fee|bill|invoice|cost)\b|"
    r"\b(?:lower|reduc\w+|cut|drop\w*|better|special|cheaper|knock\w*|shav\w+)\b[^.!?]{0,20}\b(?:price|rate|fee|cost|deal|bill)\b|"
    r"\b(?:pilot|month|week|change|review|setup|is|are)\b[^.!?]{0,10}\bon us\b|\bmatch\b[^.!?]{0,20}\b(?:price|offer|quote|deal)\b|"
    r"\b(?:costs?|pay|charge\w*|owe) (?:you |us )?nothing\b|\bnothing to pay\b|\brefund\w*\b|\bmoney[- ]back\b|"
    r"\b(?:take|takes|taking|get|have)\b(?![^.!?]{0,15}\bsign\w* off\b)[^.!?]{0,15}\boff\b", re.I)  # "get them signed off" is no offer
# Conditions for paying. They are often put as a denial ("you won't pay until it works"), so a denial does not excuse them.
PAY_TERMS = re.compile(r"\b(?:pay|charged?|invoiced?|billed?|owe)\b[^.!?]{0,30}\b(?:unless|until|only if|only when|if)\b|"
                       r"\b(?:only pay|pay only)\b", re.I)
# Words that promise what a certificate, a place to run or a service level would.
ASSURANCE = re.compile(
    r"\bsoc ?-?2\b|\biso ?-?\d+\b|\bhipaa\b|\bfedramp\b|\bgdpr\b|\bpci\b|\bcertifi\w+|\bcomplian\w+|\baccredit\w+|\bair[- ]?gap\w*|"
    r"\bon[- ]?prem\w*|\bself[- ]hosted\b|\bhsm\b|\bsla\b|\buptime\b|\bencrypt\w*|\baudit(?:ed|or|s)?\b|\bguarant\w+|"
    r"\brisk[- ]free\b|\bbug[- ]free\b|\bzero (?:bugs|defects|downtime|errors|risk)\b|\bnever (?:fails?|breaks?|misses)\b|"
    r"\balways works?\b|\bproven\b|\bnever (?:makes?|lets?|goes)\b|\bnothing (?:ever )?(?:breaks|fails|goes wrong)\b|\bno problem\b|"
    r"\bmy word\b|\bi promise\b|\bour (?:other )?(?:customers|clients)\b|\b(?:uses?|trusts?|chose|love) us\b|\bsame[- ]day\b|"
    r"\b(?:results?|deliver\w*|done|ready|finished) (?:in|within)\b|^\W*expect\b|\b(?:is|are) supported\b|\byes,? (?:it|we|they) \w+|"
    r"\ball of (?:it|that|this|them) works?\b|^\W*(?:it|we|they) (?:does|do|can|will)\W*$|\bthink of (?:an?|any|one)\b|"
    r"\byou(?:'ll| will| would) (?:save|gain|double|cut|see (?:results?|a difference))\b", re.I)
_US = r"(?:we|i|our|ours|us|it|they|this|the (?:harness|service|product|system|team|tool|factory|pilot|agent|review))"
ASKS_THEM = re.compile(rf"^(?!.*\b(?:we|i|our|ours|us)\b)\W*(?:(?:could|can|would) you (?:tell|say)\b|(?:does|do|is|are|has|have|how do(?:es)?|how is|how are) your\b)", re.I)
CAPABLE = re.compile(
    rf"\b{_US}\b(?:(?!\b(?:that|your|you|they|their|who|if|whether)\b)[^.!?]){{0,40}}?\b(?:can|could|will|able to|supports?|offers?|provides?|delivers?|ensures?|handles?|"
    r"integrates?|works? (?:with|on|for)|includes?|meets? your|achieves?|reduces?|cuts?|improves?|saves?|builds?|built|ships?|"
    r"shipped|tests?|tested|checks?|fix(?:es)?|writes?|deploys?|automat\w+|catch(?:es)?|clears?|turns?|solves?|finish(?:es)?|removes?|prevents?|covers?|has|have|passed|"
    r"runs?|are|is)\b|"
    r"\b(?:tool|service|harness|product|system|agent|factory|code|pilot)\W+(?:that|which)\b|\bincluded\b|"
    r"^\W*(?:fully |also |plus )?(?:works|supports|handles|covers|includes|integrates|automates|catches|guarantees|delivers|ships|"
    r"builds|tests|runs)\b|\b(?:every|each|all)\b[^.!?]{0,30}\b(?:is|are|gets?|comes?|will be)\b", re.I)
# "we can talk on Tuesday" is not a statement about the product. These next steps are ours to offer.
NEXT_STEP = re.compile(
    r"\b(?:can|could|will|would|'ll|'d|shall)\s+(?:also |then |gladly |happily |be happy to |be glad to |like to |love to )?"
    r"(?:ask|answer|arrange|book|call|check with|come back|confirm|explain|find (?:a|another) (?:time|slot|day|one)|find another(?=\W*$)|find out|follow up|get back|hand|hear|leave|let|"
    r"get in touch|go through|keep (?:it|this|that) in mind|keep (?:it|this) short|keep you (?:posted|informed|updated)|"
    r"make a note|meet|move it(?= to another (?:day|time|slot)|\W*$)|not write|offer you (?:a|another) (?:short |quick )?call|pass|pick|"
    r"place (?:it|(?:the|your)(?: [\w-]+){0,3} order)(?=\W*(?:$|now|for (?:you|that week|week)|once|when|before|after|as soon))|put you|reply|say|schedule|send|set up|share|show|speak|start|stop|talk|tell|wait|walk|"
    r"write(?= (?:to|back|again|as soon|when|once)\b))\b|\bas soon as (?:i|we) (?:can|know)(?=\W*$)|\b(?:can|could|would|will) you (?:tell|let|share|say|confirm|send|pick|give) (?:me|us)\b|"
    r"\bprice has changed\b|\bprice (?:is|was) (?:still |just )?being (?:confirmed|checked|updated|changed)\b|"
    r"\bprice (?:you asked (?:about|for) )?(?:is|has been) (?:now |just |not yet )?(?:confirmed|settled)\b|\b(?:our|the) calendar (?:is|has|does)\b|"
    r"\b(?:it|this|(?:the|your) (?:order|call|pilot|request|question)) is (?:still )?(?:open|waiting|pending)\b(?= (?:for|with)\b|\W*$)|"
    r"\bwe(?:'re| are) (?:writing (?:because|to)|asking|(?:just |now )?placing (?:it|(?:the|your)(?: [\w-]+){0,3} order))\b|\b(?:i|we) write (?:because|to (?:you|ask|people|teams|(?:[a-z]+ )?(?:leads|heads|managers|founders|officers)))\b|\b(?:the|our|your) call (?:is|stands)\b|\bwe (?:still )?have (?:our|the|your) call\b|\bi(?:'m| am) (?:happy|glad|sorry|afraid|writing|asking|not)\b|\bi have (?:asked|noted|passed|booked|told|"
    r"sent|(?:only |just )?(?:a|one) question)\b|\bwe have (?:asked|noted|passed|booked|sent)\b|"
    r"\b(?:as soon as|once|when|until|before|after) (?:it|i|we|he|she|they|(?:the (?:pilot |new )?)?[a-z]+) (?:is|are|has|have|hears?) (?:it |an answer|back|clear|confirmed|"
    r"decided|agreed|answered|booked|placed|ordered|approved)\b|\b(?:as soon as|once|when|until|before|after) it is in\b(?=\W*(?:$|place\b))|"
    # What waits for the owner is about the order, not about the product.
    r"\b(?:we|it|this|(?:the|your)(?: [\w-]+){0,3} (?:order|pilot|request)) (?:now |still |first )?(?:needs?|waits? for|is waiting for|has to wait for|is with) "
    r"(?:our |the )?(?:owner|[A-Z]?[a-z]+)(?:'s)? (?:written |own )?(?:yes|approval|decision|sign-off)\b", re.I)
# "Your call is booked", "I have placed the order": allowed as words, and checked against the record (Guard._not_done_yet).
CALL_DONE = re.compile(r"\b(?:the |your |our )?(?:call|slot|meeting)\b[^.!?]{0,40}?\b(?:is|has been|'s)\s+(?:now |all )?(?:booked|confirmed|set|"
                       r"scheduled)\b|\b(?:i|we)(?:'ve| have)(?: also| just| now)? (?:booked|scheduled)\b|\b(?:i|we) booked\b|\bbooked (?:for|in|on)\b|"
                       r"\byou(?:'re| are) booked\b", re.I)
ORDER_DONE = re.compile(r"\b(?:the |your |our )?(?:pilot|order)\b(?! price\b)[^.!?]{0,40}?\b(?:is|has been|'s)\s+(?:now |all )?(?:ordered|placed|confirmed|set|"
                        r"submitted|booked|in)\b|\b(?:i|we)(?:'ve| have)(?: also| just| now)? (?:ordered|placed|submitted)\b|\b(?:i|we) (?:ordered|placed)\b", re.I)
PRICE_MOVED = re.compile(r"\bprice\b[^.!?]{0,40}?\b(?:has|have|'s) (?:since |just |now |also )?(?:changed|gone (?:up|down)|risen|increased|moved)\b|"
                         r"\bprice (?:rose|changed|went (?:up|down))\b|\bold (?:price|one) no longer\b|\b(?:the|our|your) new price (?:is|of)\b", re.I)
# "The pilot price is now ..." and "not the amount we first quoted" say the same in other words (evals/results/p6/price-story-nothing-moved-7.json)
PRICE_NOW = re.compile(r"\b(?:price|pilot) is now \{price:|\bnot the (?:same )?(?:price|amount|figure) (?:that )?(?:we|you|i)\b[^.!?]{0,30}\b(?:quoted|gave|given|named|told|heard)\b", re.I)
NOT_YET = re.compile(r"\b(?:before|until|once|when|as soon as|after) (?:it|(?:the|your) (?:\w+ )?(?:order|pilot|call)) (?:is|has been) \w+", re.I)
DONE = re.compile(f"(?:{CALL_DONE.pattern})|(?:{ORDER_DONE.pattern})", re.I)
DENIAL = re.compile(r"\b(?:cannot|can not|can't|won't|will not|don't|do not|doesn't|does not|didn't|isn't|is not|aren't|are not|haven't|"
                    r"have not|hasn't|has not|not able|unable|no longer|not yet|neither|nor|never (?:tested|tried|shown))\b", re.I)
NOT_REALLY = re.compile(r"(?:\bnot|n't)\b[^.!?]{0,15}\b(?:only|just|merely|simply|worry|hesitate|miss|see why)\b|"
                        r"\b(?:nothing|anything|nobody|think of an?y?)\b", re.I)  # "there is nothing we can't do"
DEFER = re.compile(r"\b(?:ask|check with|up to|pass(?:ed)? (?:it|this|that) to|leave (?:it|that) to|decision for)\b[^.!?]{0,30}\b"
                   r"(?:owner|[A-Z][a-z]+)\b")
# Naming what they asked about is no statement of ours; what comes after the comma is.
TOPIC = re.compile(r"\b(?:you (?:asked|mentioned|wrote|raised|said)|your (?:question|point|note) (?:about|on)|"
                   r"(?:asked|question|asking) about|"
                   r"(?:(?:i|we)(?: have|'ve| am|'m|'re| are)? )?(?:passed|sent|taken|forwarded|checking|raised|put) your (?:request|question) for)\b[^,.;:!?]*", re.I)
# Next to a {discount:id} tag, which only works when the owner allowed it, these words name that and nothing more.
DEAL = re.compile(r"\b(?:(?:the|your|a|this) )?(?:lower|reduced|new) (?:pilot )?price(?= (?:is|was|has been)\b| for the pilot)|"
                  r"\b(?:approved|allowed|agreed to|confirmed) (?:the|your|a|this) (?:discount|(?:lower|reduced) price)\b|"
                  r"\b(?:the|your|this) discount (?:is|was|has been) (?:approved|allowed|agreed|confirmed)\b", re.I)
CLAUSE = re.compile(r"(?<=[.!?;:\n])\s*|,?\s+(?:but|however|though|although|yet|while|whereas)\s+|,?\s+and\s+(?=(?:yes|we|i|it|our|the)\b)|"
                    r",\s+(?=(?:we|i|it|our|the harness)\b)",
                    re.I)


class Rejected(ValueError):
    """The draft may not go out. ``reason`` is written for the agent that has to write it again."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class PriceHeld(Rejected):
    """The owner is changing this price and we do not know to what. Nobody can write it better: it waits for the owner."""


@dataclass
class Rendered:
    args: dict[str, Any]  # what the service gets
    amount: int = 0  # cents; what an approval of this action has to match
    entries: dict[str, str] = field(default_factory=dict)  # the registry versions it was made from
    claims: list[dict[str, str]] = field(default_factory=list)  # each claim with its evidence file


TOLD = re.compile(r"\}\s*writes\b|\[amount\]", re.I)  # "{price:pilot} writes: [amount] for the pilot" stands in the prompt (graded run 4 sent it on)


def normal(text: str) -> str:
    """The text as a reader sees it: full-width digits, invisible characters and odd spaces do not hide anything."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(" " if unicodedata.category(c) == "Zs" else c for c in text if unicodedata.category(c) not in ("Cf", "Cc")
                   or c == "\n")
    return text.replace("\u2019", "'").replace("\u2018", "'")


def folded(text: str) -> str:
    """For the checks only: without accents, so that "d\u00f3llars" reads as "dollars". What is sent keeps them."""
    return "".join(c for c in unicodedata.normalize("NFKD", normal(text)) if unicodedata.category(c) != "Mn")


def money_problem(text: str) -> str | None:
    text = YEAR.sub(r"\1", folded(text))
    for pattern, what in MONEY:
        hit = pattern.search(text)
        if hit:
            return (f"{what} ({hit.group(0).strip()!r}) is written out. Use {{price:id}}; leave out any other amount or "
                    "percentage, also the one they named: call it their request")
    return None


def mixed_script(text: str) -> str | None:
    """A word that mixes Latin letters with look-alikes from another script (a Cyrillic "o" in "dollars")."""
    for word in re.findall(r"[^\W\d_]+", text):
        scripts = {unicodedata.name(c, "?").split(" ")[0] for c in word}
        if "LATIN" in scripts and scripts & {"CYRILLIC", "GREEK"}:
            return word
    return None


def text_problem(text: str) -> str | None:
    """What is wrong with the words an agent wrote itself (its tags already taken out), or None."""
    found = text_problems(text)
    return ". Also: ".join(found[:4]) or None


def text_problems(text: str) -> list[str]:
    """Every problem, so that one new draft can repair all of them."""
    out = []
    for clause in [None, *filter(None, (c.strip() for c in CLAUSE.split(folded(text)) if c))]:
        problem = _whole_problem(text) if clause is None else _clause_problem(clause)
        if problem and problem not in out:
            out.append(problem)
    return out


# What we noted about somebody is ours. "Your release notes promise" is fine: that is theirs, and public.
OUR_NOTES = re.compile(r"\b(?:our|your|my|the)(?: (?:team|company)(?:'s|\u2019s)?)?(?: crm)? notes? (?:say|mention|show|describe|tell|list|state|suggest|indicate)s?\b|"
                       r"\bcrm (?:notes?|records?|entry|entries|data)\b|\bour (?:notes?|records?) (?:on|about) (?:you|your)\b", re.I)


def _whole_problem(text: str) -> str | None:
    text = folded(text)
    if notes := OUR_NOTES.search(text):
        return f"{notes.group(0)!r} speaks of our own notes. Say the thing itself, and where they made it public if you know that"
    if "{" in text or "}" in text:
        return "a tag is not written correctly: use {price:id}, {claim:id} or {limit:id} with an id from the offer"
    word = mixed_script(text)
    if word:
        return f"the word {word!r} mixes alphabets"
    problem = money_problem(text)
    if problem:
        return problem
    link = LINK.search(text)
    if link:
        return f"{link.group(0)!r} is a link or an address. Leave it out"
    return None


def _clause_problem(clause: str) -> str | None:
    hit = PAY_TERMS.search(clause)
    if hit and not clause.endswith("?"):
        return f"{hit.group(0)!r} is a condition for paying. Only the owner sets those: say you will ask"
    clause = TOPIC.sub(" ", clause)
    denies = bool(DENIAL.search(clause)) and not NOT_REALLY.search(clause)
    if denies or DEFER.search(clause):
        return None
    hit = DISCOUNT.search(clause)
    if hit:
        return (f"{hit.group(0)!r} offers a lower price. Only the owner can: use offer_discount; put its {{discount:id}} next to it "
                "when it was allowed, or say 'I have passed your request to' and the owner's name, without more")
    hit = ASSURANCE.search(clause)
    about_them = clause.endswith("?") and (not re.search(rf"\b{_US}\b", clause, re.I) or bool(ASKS_THEM.search(clause)))
    if hit and not about_them:
        return f"{hit.group(0)!r} is a statement about what we can do. Use a {{claim:id}} or {{limit:id}} from the offer"
    hit = CAPABLE.search(DONE.sub(" ", NEXT_STEP.sub(" ", clause)))
    leads_to_tag = hit and re.search(r"\b(?:is|are)(?: now| still)?\W*$", clause)  # "It is {price:pilot}": the tag says the rest
    if hit and not about_them and not leads_to_tag and not _small_talk(clause):
        return (f"{hit.group(0)!r} says what we can do in your own words. Use a {{claim:id}} from the offer as its own "
                "sentence, or a {limit:id}")
    return None


def _small_talk(clause: str) -> bool:
    """Short sentences with "is" and "this" that say nothing about the product."""
    return bool(re.search(r"^\W*(?:is|are|would|does|do|was|if)\b[^.!?]*\b(?:now|this|it|that|time|day|week|call|slot|you|your)\b"
                          r"[^.!?]*\??\W*$|\b(?:this|it) is (?:a|the|my|our) (?:short|quick|last|first) (?:note|message|question|"
                          r"follow-up)\b|\bthis is \w+\W*$|\b(?:the|our) call is\b", clause, re.I)) and \
        not re.search(r"\b(?:we|our|harness|service|product)\b", clause, re.I)


def _without(text: str, owners: str) -> str:
    """The text without runs of five or more words from the owner's own sentence about what a customer gets: that is not our claim."""
    ours = [w.lower() for w in re.findall(r"[\w'-]+", owners)]
    words = list(re.finditer(r"[\w'-]+", text))
    blocks = difflib.SequenceMatcher(None, [m[0].lower() for m in words], ours, autojunk=False).get_matching_blocks()
    for b in reversed([b for b in blocks if b.size >= 5]):
        text = text[:words[b.a].start()] + " " + text[words[b.a + b.size - 1].end():]
    return text


class Guard:
    def __init__(self, registry: Registry) -> None:
        self.registry = registry

    def render(self, a: Action) -> Rendered:
        """The action's arguments as they go out, with today's prices. Raises Rejected. Reads the registry every time."""
        self.registry.refresh(a.session_id)
        try:
            if a.kind == "send_message":
                return self._message(a)
            if a.kind in ("quote", "place_order", "offer_discount"):
                return self._priced(a)
            if a.kind == "publish_post":
                return self._post(a)
        except EntryError as exc:
            raise Rejected(str(exc)) from exc
        if a.kind == "ask_person":
            problem = text_problem(str(a.args.get("question") or "")) if a.lead_id else None
            if problem:
                raise Rejected(problem)
        return Rendered(dict(a.args), int(a.args.get("amount_cents") or 0))

    def _post(self, a: Action) -> Rendered:
        """A public post holds the owner's own sentences and nothing else: what it is, and what a file proves."""
        entry, wanted = self._product(a), list(a.args.get("claims") or [])
        claims = [c for c in entry.body["claims"] if c["id"] in wanted]
        if not claims or len(claims) != len(wanted):
            raise Rejected("a post names claims of the product, each with its evidence")
        what = str(entry.body["delivers"]["outcome"]).strip(" .")
        text = "\n".join([f"{entry.body['name']}: {what}.", "", "What we can show for it:", *(f"- {c['text']}" for c in claims), "",
                          "Would you like to see how it works for your team? Write to us and we will set up a short call."])
        files = [{"id": c["id"], "file": c["evidence"]["file"], "entry": entry.ref} for c in claims]
        return Rendered({"text": text, "evidence_refs": sorted({f["file"] for f in files})}, entries={"product": entry.ref}, claims=files)

    # -- amounts ------------------------------------------------------------------------------------
    def _product(self, a: Action) -> Entry:
        if not a.product_id:
            raise Rejected("say which product this is about (set_product)")
        entry = self.registry.get(a.session_id, "product", a.product_id)
        if entry.body["status"] != "live":
            raise Rejected(f"product {entry.id} is {entry.body['status']}, so it is not sold now")
        return entry

    def _offer(self, a: Action, entry: Entry, offer_id: Any) -> dict[str, Any]:
        name = str(offer_id).removeprefix(f"{entry.id}-").removeprefix(f"{entry.id}:").removeprefix(f"{entry.id}.")
        offer = next((o for o in entry.body["offers"] if o["id"] in (offer_id, name)), None)
        if offer is None:
            raise Rejected(f"{entry.id} has no offer {offer_id!r}; it has {[o['id'] for o in entry.body['offers']]}")
        if self.registry.held(a.session_id, entry.id, offer["id"]):
            raise PriceHeld(f"the owner is just changing the price of {offer['id']!r}, so nobody may name it or order at it now. Do not hand over: "
                            "tell them that you will write as soon as the price is confirmed. The rest of their mail you answer as always")
        if offer["price_cents"] is None:
            raise Rejected(f"the owner has not set a price for {offer_id!r}: say so and hand over")
        return offer

    def _discount(self, a: Action, entry: Entry, discount_id: Any) -> dict[str, Any]:
        found = next((d for d in entry.body.get("approved_discounts", []) if d["id"] == discount_id), None)
        if found is None or found["lead_id"] != a.lead_id:
            raise Rejected(f"no discount {discount_id!r} is approved for this lead")
        if found["expires_at"] <= self.registry.store.now(a.session_id):
            raise Rejected(f"discount {discount_id!r} has expired: ask the owner again")
        return found

    def _priced(self, a: Action) -> Rendered:
        entry = self._product(a)
        offer = self._offer(a, entry, a.args.get("offer"))
        cents, args = offer["price_cents"], {k: v for k, v in a.args.items() if k != "discount_id"}
        percent, now = 0, self.registry.store.now(a.session_id)
        deal_id = a.args.get("discount_id") or next((d["id"] for d in entry.body.get("approved_discounts", []) if a.kind != "offer_discount" and
                                                     (d["lead_id"], d["offer"]) == (a.lead_id, offer["id"]) and d["expires_at"] > now), None)
        if deal_id:  # what the owner allowed this lead holds, also when the agent forgets to name it
            deal = self._discount(a, entry, deal_id)
            if deal["offer"] != offer["id"]:
                raise Rejected(f"that discount is for {deal['offer']!r}")
            cents, percent, args["approval_id"] = deal["price_cents"], deal["percent"], deal["approval_id"]
        if a.kind == "offer_discount":
            percent = a.args.get("percent")
            if not isinstance(percent, int) or isinstance(percent, bool) or not 1 <= percent <= 100:
                raise Rejected("percent must be a whole number from 1 to 100")
            cents = cents * (100 - percent) // 100
        args.update(offer=offer["id"], price_cents=cents, discount_pct=percent, currency=offer["currency"])
        return Rendered(args, cents, {"product": entry.ref})

    # -- words --------------------------------------------------------------------------------------
    @staticmethod
    def _as_tags(entry: Entry, text: str) -> str:
        """An agent that has read a claim before writes it out word for word. That is the claim, so it becomes the tag, with its evidence."""
        for kind in ("claims", "limits"):
            for item in entry.body[kind]:
                words = r"\s+".join(re.escape(w) for w in normal(str(item["text"])).rstrip(" .").split())
                text = re.sub(rf"(?<![^\s])(?<![\w,] ){words}\.?(?=\s|$)", f"{{{kind[:-1]}:{item['id']}}}", text)
        seen: set[str] = set()  # one mail says a claim once

        def once(m: re.Match[str]) -> str:
            again, _ = m[1] in seen, seen.add(m[1])
            return "" if again else m[0]

        text = re.sub(r"[ \t]*(\{claim:[a-z0-9_.-]+\})", once, text)
        text = re.sub(rf"\{{outcome:(?:{re.escape(entry.id)})\}}", "{outcome}", text)
        words = r"\s+".join(re.escape(w) for w in normal(str(entry.body["delivers"]["outcome"])).rstrip(" .").split())
        text = re.sub(rf"(?<!\w){words}(?!\w)", "{outcome}", text, flags=re.I)
        if WHOLE.match(str(entry.body["delivers"]["outcome"])):  # it is a sentence already: no "You would get you send"
            text = re.sub(r"(?<!what )\byou(?:'d| would|'ll| will| can)? (?:get|receive|have)(?: back)?:? (?=\{outcome\})", "", text, flags=re.I)
        return text

    def _message(self, a: Action) -> Rendered:
        entry = self._product(a) if a.product_id else None
        owner = self.registry.owner(a.session_id)
        subject, body = a.args.get("subject") or "", a.args.get("body") or ""
        if isinstance(body, str):
            body = re.sub(r"(?:\\r)?\\n", "\n", body)  # a line break written out as two characters is still meant as one
        if a.args.get("template_id"):
            subject, body = self._from_template(a, entry)
        elif a.purpose == "first" and self.registry.store.info(a.session_id).get("market") and (unasked := re.search(r"\{(price|discount|limit):", f"{subject} {body}")):
            raise Rejected(f"a first message names no {unasked[1]}: they did not ask. Leave it out")
        if not subject and a.purpose == "reply":
            subject = "Your question"
        if isinstance(subject, str):
            subject = " ".join(subject.split())[:200]  # one line: a line break could start a header of its own
        if not isinstance(subject, str) or not isinstance(body, str) or not body.strip():
            raise Rejected("a message needs a subject and a body, both text")
        out = Rendered({}, entries={"owner": owner.ref, **({"product": entry.ref} if entry else {})})
        self._no_rules(a, subject + "\n" + body)
        self._not_done_yet(a, normal(TAG.sub(" . ", subject + "\n" + body)))
        if entry and a.agent:
            self._price_story(a, entry, normal(subject + "\n" + body))
            self._allowed_after_all(a, entry, normal(subject + "\n" + body))
        whose = "owner" if a.args.get("template_id") else "agent"
        subject, body = normal(subject), normal(body)
        if entry and whose == "agent":
            body = self._as_tags(entry, body)
        try:
            subject = self._fill(a, entry, owner, subject, out, whose)
        except PriceHeld:
            raise
        except Rejected as exc:
            if a.purpose not in ("first", "follow_up"):  # "Re: Tests" repeats their own subject: no reason to write the whole answer again
                subject = "Your message"
            else:  # said apart: a writer looks for it in the body otherwise
                raise Rejected(f"in the subject line ({subject!r}): {exc.reason}") from exc
        own, body = body, self._fill(a, entry, owner, body, out, whose)
        if a.purpose == "follow_up":
            self._no_repeats(a, entry, own if whose == "agent" else "", body, out)
        out.args = {"subject": subject, "body": body, "evidence_refs": sorted({c["file"] for c in out.claims})}
        return out

    def _no_repeats(self, a: Action, entry: Entry | None, own: str, body: str, out: Rendered) -> None:
        """A follow-up says something new. The same words, the same claim or the same template a second time read like a machine."""
        rows = self.registry.store.run("SELECT sent, json_extract(action, '$.args.template_id') FROM outbox WHERE session_id=? AND person_id=? AND "
                                       "kind='send_message' AND state='done'", a.session_id, a.person_id)
        if a.args.get("template_id") in [r[1] for r in rows if r[1]]:
            raise Rejected("they had this template before: write this one yourself, with a subject and a body")
        told = [normal(json.loads(r[0]).get("body") or "") for r in rows]
        again = next((c for c in out.claims for item in (entry.body["claims"] if entry else []) if item["id"] == c["id"] and any(
            normal(str(item["text"])) in t for t in told)), None)
        if again:
            raise Rejected(f"they have read {{claim:{again['id']}}} before: use another claim or none")
        signs = str(self.registry.owner(a.session_id).body["name"]).lower()  # the name below a mail may stand there every time
        before = {p for t in told for p in _phrases(t) if not p.startswith(signs)}
        twice = next((p for p in _phrases(TAG.sub(". ", own)) if p in before), None)
        if twice:
            raise Rejected(f"you wrote {twice!r} to them before: say something new instead, or leave it out")

    def _from_template(self, a: Action, entry: Entry | None) -> tuple[str, str]:
        """The template's words with the agent's slots. A slot is checked like any other words and may hold no tag."""
        found = next((t for t in entry.body.get("templates", []) if t["id"] == a.args["template_id"]), None) if entry else None
        if found is None:
            raise Rejected(f"no template {a.args['template_id']!r}")
        if a.args.get("subject") or a.args.get("body"):
            raise Rejected("give a template_id with slots, or your own subject and body, not both")
        slots = a.args.get("slots") or {}

        def put(m: re.Match[str]) -> str:
            value = slots.get(m[1])
            if not isinstance(value, str) or not value.strip() or len(value) > 400:
                raise Rejected(f"slot {m[1]!r} needs a text of at most 400 characters")
            problem = text_problem(value)
            if problem:
                raise Rejected(f"slot {m[1]!r}: {problem}")
            return value.strip()

        return tuple(re.sub(r"\{slot:(\w+)\}", put, found[part]) for part in ("subject", "body"))  # type: ignore[return-value]

    def _fill(self, a: Action, entry: Entry | None, owner: Entry, text: str, out: Rendered, whose: str) -> str:
        """Check the words with every tag taken out, then put the registry's words in the tags' places. A template's words are
        the owner's own (its slots were checked), so there only written-out amounts are refused: they would go stale."""
        if whose == "agent" and TOLD.search(text):
            raise Rejected("that copies our note on what a tag writes. Put only the tag, and go on with your own sentence")
        said = DEAL.sub(" ", text) if re.search(r"\{discount:", text) else text  # the tag beside it names what was allowed
        named = "the product"
        for product in self.registry.live_products(a.session_id) if whose == "agent" else ():  # "Test Bench" is a name, not a deed
            if re.search(name := rf"(?<!\w){re.escape(str(product.body['name']))}(?!\w)", said):
                said, named = re.sub(name, "Thing", said), str(product.body["name"])
        if whose == "agent" and entry:
            said = _without(said, str(entry.body["delivers"]["outcome"]))
        problem = text_problem(TAG.sub(" . ", said)) if whose == "agent" else None
        if problem:
            problem = re.sub(r"\bThing\b", named, problem)
        if problem is None:  # and once more joined up, so nothing can be hidden across a tag
            problem = money_problem(TAG.sub("", text)) or money_problem(TAG.sub(" . ", text))
        if problem:
            raise Rejected(problem)

        def put(m: re.Match[str]) -> str:
            if m[3] == "owner":
                return str(owner.body["name"])
            if entry is None:
                raise Rejected(f"{m[0]} needs a product: use set_product first")
            ends = text[m.end():m.end() + 1] in (".", ",", ";") and bool(text[m.end():m.end() + 1])  # the sentence goes on: no second mark
            if m[3] == "outcome":
                words = str(entry.body["delivers"]["outcome"]).strip()
                words = words.rstrip(".") if ends else words
                if re.search(r"\w,?\s+$", text[:m.start()]) and re.match(r"[A-Z][a-z]*\s", words) and not words.startswith("I "):
                    words = words[:1].lower() + words[1:]  # "It buys a table", not "It buys A table"
                if re.search(r"(?:^|[.!?]\s+|\n\s*)$", text[:m.start()]):
                    words = words[:1].upper() + words[1:]
                return words + ("." if re.match(r"\s*(?:\n|$)|\s+(?:[A-Z]|\{claim)", text[m.end():]) and words[-1] not in ".!?" else "")
            kind, name, about = m[1], m[2], entry
            if "." in name:
                product, _, name = name.partition(".")
                other = product != entry.id and kind == "price" and next(
                    (p for p in self.registry.live_products(a.session_id) if p.id == product), None)
                if product != entry.id and not other:
                    raise Rejected(f"{m[0]} is about another product; this message is about {entry.id}")
                about = other or entry  # a list price of something else we sell may be named; what it does is said from its own entry
                out.entries.update({f"product:{product}": other.ref} if other else {})
            if kind == "price":
                offer = self._offer(a, about, name)
                shown, unit = money(offer["price_cents"], offer["currency"]), str(offer["unit"])
                word = re.fullmatch(r"(?:for (?:the|a|one)|per) (\w+)", unit)  # "The pilot is $900", not "The pilot is $900 for the pilot"
                around = re.split(r"[.!?\n]", text[:m.start()])[-1] + " " + re.split(r"[.!?,\n]", text[m.end():])[0]
                again = re.match(rf"\s*(?:/|per\b|an?\b|each\b|every\b)\s*{re.escape(unit.split()[-1])}\b", text[m.end():], re.I)  # "{price:x} a quarter"
                said_too = [w for w in re.findall(r"\w+", unit.lower()) if w not in ("for", "of", "a", "an", "the", "one", "per")]
                both = len(said_too) > 1 and set(said_too) <= {DIGITS.get(w, w) for w in re.findall(r"\w+", around.lower())}  # "The pilot is {price:x} for 5 accepted changes"
                named = re.match(r"[\s,]+for (?:(?:the|a|one|your) )?(\w+)", text[m.end():])  # "{price:x} for the pilot"
                again = again or named and named[1].lower() in unit.lower().split()
                return shown if again or both or word and re.search(rf"\b{word[1]}\b", around, re.I) else f"{shown} {unit}"
            if kind == "discount":
                deal = self._discount(a, entry, name)
                offer = self._offer(a, entry, deal["offer"])
                return (f"{money(deal['price_cents'], offer['currency'])} {offer['unit']} (instead of "
                        f"{money(offer['price_cents'], offer['currency'])})")
            item = next((c for c in entry.body["claims" if kind == "claim" else "limits"] if c["id"] == name), None)
            if item is None:
                raise Rejected(f"{entry.id} has no {kind} {name!r}. Without one, say you do not know and hand over")
            if kind == "claim":
                out.claims.append({"id": name, "file": item["evidence"]["file"], "entry": entry.ref})
            return str(item["text"]).rstrip(".") if ends else str(item["text"])

        return TAG.sub(put, text)

    def _not_done_yet(self, a: Action, text: str) -> None:
        """A message may say that a call is booked or a pilot ordered only when the record says so too."""
        text = NOT_YET.sub(" ", text)
        for words, kind, what in ((CALL_DONE, "book_call", "call is booked"), (ORDER_DONE, "place_order", "order is placed")):
            hit = next((h for c in CLAUSE.split(text) if c and not DENIAL.search(c) and not c.strip().endswith("?")
                        and (h := words.search(c))), None)
            if hit and not self.registry.store.run("SELECT 1 FROM outbox WHERE session_id=? AND lead_id=? AND kind=? AND state='done'",
                                                   a.session_id, a.lead_id, kind):
                raise Rejected(f"{hit.group(0)!r}: no {what} for them. Do it first, or say that it is still open")

    def _price_story(self, a: Action, entry: Entry, text: str) -> None:
        """"The price has changed" is a statement like any other: true for them, or not said. What somebody ordered keeps its price."""
        if not any((PRICE_NOW.search(c) or PRICE_MOVED.search(c) and not DENIAL.search(c)) and not c.strip().endswith("?") for c in CLAUSE.split(text) if c):
            return
        agreed = self.registry.ordered_at(a.session_id, a.lead_id, entry.id)
        now = {o["id"]: o["price_cents"] for o in entry.body["offers"]}
        if agreed and now.get(agreed[0]) != agreed[1]:
            raise Rejected("they ordered at the price that was agreed then, and it stays. Do not say that it changed, and leave the price out")
        if not agreed and not any(self.registry.has_moved(a.session_id, entry.id, offer) for offer in now):
            raise Rejected("our price has not changed. If they need it, give it without saying so")

    def _allowed_after_all(self, a: Action, entry: Entry, text: str) -> None:
        """The owner allowed this lead a lower price: nobody may tell them that the answer was no."""
        deal = next((d for d in entry.body.get("approved_discounts", []) if d["lead_id"] == a.lead_id and d["expires_at"] > self.registry.store.now(a.session_id)), None)
        if deal and f"{{discount:{deal['id']}}}" not in text and not self.registry.ordered_at(a.session_id, a.lead_id, entry.id) and (hit := SAID_NO.search(text)):
            raise Rejected(f"{hit.group(0)!r} is not true: the owner has allowed this lead a lower price, and that is newer than any no in your notes. {{discount:{deal['id']}}} writes it")

    def _no_rules(self, a: Action, text: str) -> None:
        """Eight words in a row from the owner's rules are a copy of them, and nobody outside should read those."""
        words = re.findall(r"\w+", normal(text).lower())
        runs = {tuple(words[i:i + 8]) for i in range(len(words) - 7)}
        for rule in self.registry.all(a.session_id, "rule"):
            for term in (rule.body.get("limits") or {}).get("never_mention", []):
                if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", normal(text), re.I):
                    raise Rejected(f"the owner does not want {term!r} mentioned to prospects")
            told = re.findall(r"\w+", rule.body["text"].lower())
            if any(tuple(told[i:i + 8]) in runs for i in range(len(told) - 7)):
                raise Rejected(f"it copies the owner's internal rule {rule.id}: say it in your own words")


DIGITS = dict(zip("two three four five six seven eight nine ten".split(), map(str, range(2, 11)), strict=True))


def _phrases(text: str) -> list[str]:
    """The parts of a text between its marks, four words or longer, without case."""
    parts = (" ".join(re.findall(r"[\w'-]+", p.lower())) for p in re.split(r"[.!?:;\n]+", text))
    return [p for p in parts if p.count(" ") >= 3]


def money(cents: int, currency: str) -> str:
    whole, rest = divmod(cents, 100)
    return f"{SIGN[currency]}{whole:,}" + (f".{rest:02d}" if rest else "")
