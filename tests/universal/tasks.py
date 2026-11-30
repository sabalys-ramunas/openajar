"""The universal playbook benchmark as data (tests/universal/README.md), in the agent task suite's format
(tests/env_eval/agent_tasks on `agents/tasks`: an id of a letter, two digits and words, the use case, the prompt a
person types, the node, the lanes, the plan, the checks over the evidence and the limits).

Three kinds of rows:

- **make** (`u01` to `u06`, `p01` to `p03`): an agent is asked to make the job into a playbook (a flow) that runs
  with no model and returns the data. The harness then runs that flow itself, with no model, and judges the data
  it returned against the site's truth (`truth`). `next_day` rows run it again after the site moved a day on (new
  stories), so a flow that replays yesterday's records fails.
- **drift** (`d01` to `d08`): no agent. The flow a make row saved runs on the same site with one drift switched on
  (`variant`), once with learning (rescue as the node's default) and once without (`rescue="off"`).
- `public`: a real site, read for the person who runs the benchmark as their own browser would (what they ask
  for is what runs), one page load at a time at the site's own pace (written on each row), at most a few runs a
  day. Hacker News asks 30 seconds between requests, so its row reads one page.

Judging is by data only: `records` compares the flow's output (Run.output) with `/truth/<what>` field by field,
text normalised (case, spaces, a date in any of the site's formats), in order, and passes when every expected
record is there with every field it names right. Downloads are judged by the site's own log.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

NODES = ("fixture", "public")
KINDS = ("make", "drift")
WORKSPACE = "bench"
LANE = f"{WORKSPACE}/daybreak"  # a drift row runs its make row's flow, wherever that was saved
SITE = "{site}"  # filled with the fixture's address by the harness


@dataclass(frozen=True)
class Limits:
    calls: int = 40
    tokens: int = 60_000          # tool output read (characters / 4), the measure every agent shares
    minutes: float = 10.0
    usd: float = 0.40


@dataclass(frozen=True)
class UniversalTask:
    id: str
    use_case: str
    title: str
    prompts: tuple[str, ...] = ()
    kind: str = "make"
    node: str = "fixture"
    lanes: tuple[str, ...] = (LANE,)
    start: str = "/"
    truth: dict[str, Any] = field(default_factory=dict)  # {"what": ..., params}: the checker's /truth
    params: dict[str, Any] = field(default_factory=dict)  # what the harness runs the saved flow with, when it can
    next_day: bool = False
    drift_of: str | None = None
    variant: str = "base"
    checks: tuple[dict[str, Any], ...] = ({"kind": "records"},)
    limits: Limits = Limits()
    internet: bool = False
    pace: str = ""  # a public site: how fast it is read, one page at a time
    notes: str = ""


def one(text: str) -> tuple[str, ...]:
    """One session's prompt."""
    return (text,)


ASK = ("Make it a playbook (an openajar flow) that runs again later with no model and returns the data, run it once, "
       "and tell me its id.")

MAKE = [
    UniversalTask("u01_section_newest", "news-section", "A section's N newest stories, each one read",
                  one(f"On Daybreak ({SITE}), open the Tech section and take the 5 newest stories. For each, read its title, "
                   f"date, author and first paragraph from the story's own page. {ASK}"),
                  truth={"what": "section", "section": "tech", "count": 5}, params={"section": "tech", "count": 5},
                  next_day=True),
    UniversalTask("u02_section_paged", "news-pagination", "Twelve stories across two pages of a section",
                  one(f"On Daybreak ({SITE}), I want the 12 newest World stories (the section shows 10 a page): title and "
                   f"date of each. {ASK}"),
                  truth={"what": "section", "section": "world", "count": 12}, params={"section": "world", "count": 12},
                  checks=({"kind": "records", "fields": ["title", "date"]},), next_day=True),
    UniversalTask("u03_shop_sorted", "product-listing", "Products filtered and sorted, the first N prices",
                  one(f"In the Daybreak shop ({SITE}/shop), show lamps sorted by price, low to high, and give me the first 6 "
                   f"names and prices. {ASK}"),
                  start="/shop", truth={"what": "shop", "cat": "lamp", "sort": "price_asc", "count": 6},
                  params={"cat": "lamp", "sort": "price_asc", "count": 6}),
    UniversalTask("u04_invoices_month", "downloads-loop", "Every invoice of a month downloaded",
                  one(f"Download all the October 2026 invoices from Daybreak billing ({SITE}/billing). {ASK}"),
                  start="/billing", truth={"what": "invoices", "month": "2026-10"}, params={"month": "2026-10"},
                  checks=({"kind": "downloads"},), next_day=True),
    UniversalTask("u05_report_pages", "table-pages", "A table read across all its pages",
                  one(f"Read every order in the Daybreak orders report ({SITE}/reports), all pages: order number, customer "
                   f"and total. {ASK}"),
                  start="/reports", truth={"what": "orders"}),
    UniversalTask("u06_search_term", "search-param", "A search whose term is the playbook's input",
                  one(f"Search Daybreak ({SITE}) for harbour and list the results' titles and dates. The search word "
                   f"should be the playbook's input, so I can search for other words later. {ASK}"),
                  truth={"what": "search", "q": "harbour"}, params={"q": "harbour"},
                  checks=({"kind": "records", "fields": ["title", "date"]},), next_day=True),
]

# A clean browser per fixture task, as each rehearsal pass had: on one shared browser a later session finds an earlier
# session's flow in flows_list and edits it instead of making its own.
MAKE = [replace(t, lanes=(f"{WORKSPACE}/{t.id[:3]}",)) for t in MAKE]

DRIFT = [
    UniversalTask(f"d{n:02d}_{variant}", "drift", f"{what}, after the site changed: {variant}", kind="drift",
                  drift_of=of, variant=variant)
    for n, (of, variant, what) in enumerate((
        ("u01_section_newest", "markup", "The section's stories"),
        ("u01_section_newest", "moved", "The section's stories"),
        ("u01_section_newest", "renamed", "The section's stories"),
        ("u01_section_newest", "cookie", "The section's stories"),
        ("u01_section_newest", "ads", "The section's stories"),
        ("u01_section_newest", "slow", "The section's stories"),
        ("u02_section_paged", "paged", "Twelve stories over two pages"),
        ("u02_section_paged", "scroll", "Twelve stories over two pages"),
    ), start=1)
]

PUBLIC = [
    UniversalTask("p01_books_category", "news-section", "A category's first books, each book's page read",
                  one("On books.toscrape.com, open the Travel category, take the first 4 books, and from each book's own "
                   f"page read its title, price and the first sentence of its description. {ASK}"),
                  node="public", lanes=("bench/books",), start="https://books.toscrape.com/", internet=True,
                  truth={"what": "books"}, checks=({"kind": "records", "public": "books_travel"},),
                  pace="one page a second, a practice site made for scraping"),
    UniversalTask("p02_quotes_tag_pages", "pagination", "Every quote of a tag, across its pages",
                  one("On quotes.toscrape.com, list every quote tagged love (it has more than one page): the quote and its "
                   f"author. {ASK}"),
                  node="public", lanes=("bench/quotes",), start="https://quotes.toscrape.com/", internet=True,
                  truth={"what": "quotes"}, checks=({"kind": "records", "public": "quotes_love"},),
                  pace="one page a second, a practice site made for scraping"),
    UniversalTask("p03_hn_newest", "news-list", "The newest Hacker News submissions, one page",
                  one(f"On Hacker News (news.ycombinator.com/newest), give me the 10 newest submissions: title and age. {ASK}"),
                  node="public", lanes=("bench/hn",), start="https://news.ycombinator.com/newest", internet=True,
                  truth={"what": "hn"}, checks=({"kind": "records", "public": "hn_newest"},),
                  pace="the site asks 30 s between requests: one page per run, runs 30 s apart"),
]

TASKS = [*MAKE, *DRIFT, *PUBLIC]
BY_ID = {t.id: t for t in TASKS}


def problems(task: UniversalTask) -> list[str]:
    """What is wrong with a task's data (empty when it is fine), as agent_tasks.problems checks its own."""
    out: list[str] = []
    if not re.fullmatch(r"[a-z][0-9]{2}_[a-z0-9_]+", task.id):
        out.append("id is a letter, two digits and words")
    if task.node not in NODES or task.kind not in KINDS:
        out.append(f"node is one of {NODES}, kind one of {KINDS}")
    if task.kind == "make" and (not task.prompts or not all(p.strip() for p in task.prompts)):
        out.append("a make task has a prompt")
    if task.kind == "drift" and (task.drift_of not in BY_ID or BY_ID[task.drift_of].kind != "make"):
        out.append("a drift task names the make task whose flow it runs")
    if task.node == "public" and not task.pace:
        out.append("a public task says the pace it reads its site at")
    if task.kind == "make" and not task.truth:
        out.append("a make task says where its truth comes from")
    if "\u2014" in " ".join(task.prompts) + task.title:
        out.append("an em dash in text a person reads")
    return out


# ---------------------------------------------------------------- judging by data


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                        "dec"), start=1)}


def norm(value: Any) -> str:
    """Text as a person compares it: one case, one space, a date as YYYY-MM-DD, money without its sign."""
    text = " ".join(str(value or "").split()).strip().lower()
    m = re.search(r"\b(\d{1,2}) ([a-z]{3})[a-z]* (\d{4})\b", text)
    if m and m.group(2) in _MONTHS:
        return f"{m.group(3)}-{_MONTHS[m.group(2)]:02d}-{int(m.group(1)):02d}"
    m = re.search(r"\b\d{4}-\d{2}-\d{2}\b", text)
    if m:
        return m.group(0)
    text = re.sub(r"^(by|written by)\s+", "", text)
    return text.replace("€", "").replace("£", "").strip(" .,")


def _value_for(record: dict[str, Any], want: str) -> Any:
    """A returned record's value for an expected field: the same name, or one that names the same thing."""
    if want in record:
        return record[want]
    aliases = {"title": ("headline", "name", "story", "heading"), "text": ("first_paragraph", "paragraph", "summary",
               "intro", "body", "description", "quote", "first_sentence", "sentence", "content", "excerpt", "lead"), "author": ("byline", "writer", "by"), "date": ("published", "when",
               "time"), "name": ("title", "product"), "price": ("cost", "amount"), "order": ("number", "order_number"),
               "customer": ("name", "client"), "total": ("amount", "sum")}
    for alt in aliases.get(want, ()):
        if alt in record:
            return record[alt]
    for k, v in record.items():
        if want in k:
            return v
    return None


def compare(expected: list[dict[str, Any]], got: list[dict[str, Any]], fields: list[str] | None = None) -> dict[str, Any]:
    """{passed, matched, expected, wrong: [first few differences]}: every expected record, in order."""
    wrong: list[str] = []
    matched = 0
    for i, want in enumerate(expected):
        rec = got[i] if i < len(got) else None
        if rec is None:
            wrong.append(f"record {i}: missing")
            continue
        bad = []
        for key in fields or list(want):
            have = norm(_value_for(rec, key))
            need = norm(want[key])
            ok = have == need or (key == "text" and _same_start(have, need))
            if not ok:
                bad.append(key)
        if bad:
            wrong.append(f"record {i}: {', '.join(bad)}")
        else:
            matched += 1
    return {"passed": matched == len(expected) and bool(expected), "matched": matched, "expected": len(expected),
            "wrong": wrong[:5]}


def _same_start(have: str, need: str) -> bool:
    """A text field: what was returned is the start of the truth (a first paragraph cut short), or the truth, of 20
    characters or more, is the start of what was returned (a first sentence the truth's own sentence split cut early,
    as at "just . . . don't"); up to 60 characters compared."""
    if not have:
        return False
    return need.startswith(have.rstrip(".")[:60]) or (len(need) >= 20 and have.startswith(need.rstrip(".")[:60]))


def records_of(output: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The records a run returned: the longest list in its output's data (a flow names its outputs freely)."""
    data = (output or {}).get("data") or {}
    lists = [v.get("items") for v in data.values() if isinstance(v, dict) and isinstance(v.get("items"), list)]
    lists += [v for v in data.values() if isinstance(v, list)]
    if not lists:
        return []
    joined = [rec for name in sorted(data) for rec in ((data[name] or {}).get("items") or [] if isinstance(data[name], dict)
                                                       else data[name] if isinstance(data[name], list) else [])]
    longest = max(lists, key=len)
    same = all(set(lst[0]) == set(longest[0]) for lst in lists if lst) if longest else False
    if len(lists) > 1 and same:
        return joined  # a list read page by page, in its outputs' order
    if len(lists) > 1 and longest and all(len(lst) == len(longest) for lst in lists):
        keys = [set().union(*(set(r) for r in lst if isinstance(r, dict))) for lst in lists]
        if all(not (a & b) for i, a in enumerate(keys) for b in keys[i + 1:]):  # columns: one record per row
            cols = [data[name] if isinstance(data[name], list) else data[name]["items"] for name in sorted(data)
                    if isinstance(data[name], list) or isinstance(data[name], dict) and isinstance(
                        data[name].get("items"), list)]
            return [{k: v for col in cols for k, v in (col[i] if isinstance(col[i], dict) else {}).items()}
                    for i in range(len(longest))]
    return longest
