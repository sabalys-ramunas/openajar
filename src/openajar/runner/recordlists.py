"""Lists in a recording: what flow_record_list marks becomes an extract, a for_each and the flow's outputs.

While a flow is recorded, the agent points at one item of a list (flow_record_list): the node finds the repeating
item around it and proposes the fields (runner.record_tools). That lands in the recording as an event:

    {"action": "list", "name": "articles", "url": "...", "items": {locator}, "pick": null,
     "fields": {"title": {spec}, ...}, "count": 20, "present": {"title": 1.0, ...}, "each": false}
    {"action": "list_field", "list": "story", "field": "author", "spec": {...}}

and the recorder (runner.recorder) turns it into steps here:

- **A list** is an `extract` of its fields, with checks from what the page showed: `min_items` (the records seen,
  at most 3), `required` on a field every record had, and a field that holds a date or a number a loose pattern
  (a digit), so a fix the node learns later is held to them (runner.rescue.lists).
- **For each item** (`each`: the agent opened one item and marked its page): what the agent did between the
  list and that page (the click on the item's link) becomes a `for_each` over the list that visits each item's
  address (`navigate ${vars.item.url}`) and reads the item page's fields there. A for_each only reads, so this
  needs the list's link field; without one, the recorder says so and adds nothing. The list then requires only
  what the visits need (its link and title): the item pages' checks are the flow's proof.
- **A download from each item**: a click on a link in an item that downloaded (the page stayed) becomes a
  `for_each` over the list that visits that link of every item, each a read. Either order: the list marked and
  then one link clicked, or the links clicked (the real browser says each loaded no document) and then the list
  marked on that page.
- **Outputs** name what the flow returns: the item pages' records when there is a for_each, else the list.

Params at flow_record_stop (`params={"category": "World", "count": 5}`): each name becomes a param whose value
was that literal in the recording. A text replaces the literal where it is a whole path segment or query value of
a page address, or a link's whole name, and a typed param of that value is renamed; a whole number becomes the
for_each's `count` (how many items a run takes). `suggest` names the literals worth making params.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

MAX_LIST_ITEMS = 50   # an extract the recorder writes reads at most this many records
MAX_EACH = 20         # and a for_each visits at most this many item pages
MAX_PAGES = 5         # and a list with a next link reads at most this many pages
DIGIT = r"\d"
NUMERIC_NAMES = ("date", "price", "number", "time", "points", "score", "count", "year", "amount", "total")
WAIT_MS = 10_000      # a recorded extract waits up to this long for its records to pass
ACTING = ("click", "type", "fill", "select", "press", "scroll_to", "upload")  # steps that act on the page
# a field whose values were dates keeps only the date, wherever it sits in the text (runner.listpropose.DATE_RE)
DATE_CAPTURE = r"(\d{4}-\d{2}-\d{2}|\d{1,2} [A-Z][a-z]{2,8} \d{4}|[A-Z][a-z]{2,8} \d{1,2}, \d{4})"


def extract_step(ev: dict[str, Any], *, single: bool = False) -> dict[str, Any]:
    """An extract from a list event, with the checks the page showed."""
    fields: dict[str, Any] = {}
    present = ev.get("present") or {}
    for name, spec in (ev.get("fields") or {}).items():
        f = {k: v for k, v in spec.items() if k in ("locator", "attr", "read", "pattern", "capture", "format",
                                                     "max_chars", "past")}
        if f.get("attr") == "href":
            f["format"] = "uri"
        elif (ev.get("kinds") or {}).get(name) == "date" and not f.get("capture"):
            f["capture"] = DATE_CAPTURE
        elif not f.get("pattern") and not f.get("capture") and name.rstrip("_0123456789") in NUMERIC_NAMES:
            f["pattern"] = DIGIT
        if float(present.get(name, 0)) >= 0.999:
            f["required"] = True
        fields[name] = f
    count = int(ev.get("count") or 0)
    step: dict[str, Any] = {"type": "extract", "save_as": ev["name"], "items": ev["items"],
                            "max_items": 1 if single else max(1, min(MAX_LIST_ITEMS, max(count, 20))),
                            "min_items": 1 if single else max(1, min(count, 3)), "fields": fields,
                            "timeout_ms": WAIT_MS}
    if ev.get("pick"):
        step["pick"] = ev["pick"]
    if ev.get("next") and not single:  # the list goes on over further pages: follow its next link
        step["more"] = {"next": ev["next"], "max_pages": MAX_PAGES}
        step["max_items"] = max(step["max_items"], MAX_LIST_ITEMS)
    return step


def _bare(url: str) -> str:
    return str(url or "").split("#", 1)[0].rstrip("/")


def trim_trailing_loads(steps: list[dict[str, Any]]) -> int:
    """Page loads after the flow's last read or act read nothing: take them off (how many went)."""
    n = 0
    while len(steps) > 1 and steps[-1].get("type") == "navigate" and "${vars." not in str(steps[-1].get("url")):
        steps.pop()
        n += 1
    return n


def link_field(fields: dict[str, Any]) -> str | None:
    """The list's field that holds each item's address: the one an item's page is visited by."""
    for name, spec in fields.items():
        if spec.get("attr") == "href":
            return name
    return None


class ListDrafting:
    """The list half of the recorder's draft (runner.recorder._Draft)."""

    steps: list[dict[str, Any]]
    notes: list[str]
    acted: bool

    def _lists_init(self) -> None:
        self.lists: dict[str, dict[str, Any]] = {}    # name -> its extract step (the one in the steps)
        self.list_at: dict[str, int] = {}             # name -> index of its extract among the top-level steps
        self.loop: dict[str, Any] | None = None       # the for_each the item pages became
        self.outputs: dict[str, str] = {}
        self.skipped_in_loop = 0
        self.downloads: list[tuple[dict[str, Any], str]] = []  # click steps that downloaded, and the page they were on

    def in_loop(self) -> bool:
        return self.loop is not None

    def add_list(self, ev: dict[str, Any]) -> None:
        name = str(ev.get("name") or "")
        if not name:
            return
        if ev.get("each"):
            self._each(ev)
            return
        step = extract_step(ev)
        clicked: list[dict[str, Any]] = []
        if name in self.list_at:  # marked again (renamed fields, another item): the newest one wins
            self.steps[self.list_at[name]] = step
        else:
            self._load_first(str(ev.get("url") or ""))
            clicked = self._downloads_before(str(ev.get("url") or ""), step["items"])
            self.list_at[name] = len(self.steps)
            self.steps.append(step)
        self.lists[name] = step
        self.loop = None
        self.outputs = {name: name}
        if clicked:
            self._downloads_into_loop(name, clicked)

    def note_download(self, ev: dict[str, Any], step: dict[str, Any]) -> None:
        """A click step on a link that downloaded: the browser sent a navigation (a GET) that loaded no document,
        and the page stayed where it was."""
        loc = step.get("locator") or {}
        here = str(ev.get("url") or "").split("#")[0]
        if ev.get("no_document") is True and ev.get("wrote") is False and loc.get("role") == "link" \
                and here and here == str(ev.get("from") or "").split("#")[0]:
            self.downloads.append((step, here))

    def download_note(self) -> None:
        """Clicks that downloaded and stayed clicks (no list marked around them): what they cost, and the fix."""
        left = [st for st, _ in self.downloads if any(st is s for s in self.steps)]
        if left:
            self.notes.append(
                f"{len(left)} click(s) downloaded a file each and stay clicks: a click makes the flow commit (each "
                "run asks the owner) and fetches only those rows. Record again and mark the list with "
                "flow_record_list on one of its rows (before or after clicking its link): the flow then visits that "
                "link of every row, a read that asks nobody")

    def _downloads_before(self, url: str, items: dict[str, Any]) -> list[dict[str, Any]]:
        """The steps since the page's load when they are only clicks that downloaded from inside an item of the list
        now marked on that same page (and the wait before the first): what a loop of visits does for every item."""
        last_nav = max((i for i, st in enumerate(self.steps) if st.get("type") == "navigate"), default=-1)
        tail = self.steps[last_nav + 1:]
        clicks = [st for st in tail if st.get("type") == "click"]
        page = url.split("#")[0]
        if not clicks or not all(any(st is d and at == page for d, at in self.downloads) for st in clicks):
            return []
        if not all(_inside(st.get("locator") or {}, items) for st in clicks):
            return []
        locs = {json.dumps(st.get("locator"), sort_keys=True) for st in clicks}
        waits_ok = all(st.get("type") == "click" or (st.get("type") == "wait_for" and json.dumps(
            st.get("locator"), sort_keys=True) in locs) for st in tail)
        return tail if waits_ok else []

    def _downloads_into_loop(self, name: str, clicked: list[dict[str, Any]]) -> None:
        loop = self._download_loop(name)
        if loop is None:
            return  # the clicks stay clicks (the note says why)
        n = sum(1 for st in clicked if st.get("type") == "click")
        self.steps[:] = [st for st in self.steps if not any(st is c for c in clicked)]
        self.list_at[name] = next(i for i, st in enumerate(self.steps) if st is self.lists[name])
        self.loop = loop
        self.steps.append(loop)
        self.acted = any(st.get("type") in ACTING for st in self.steps)  # the clicks were the acts: now it only reads
        self.notes.append(f"the {n} click(s) on a link in an item of {name!r} that downloaded before the list was "
                          "marked became a visit to that link of every item")

    def _download_loop(self, outer: str) -> dict[str, Any] | None:
        """A for_each over the list that visits its items' link field (a download each), or None with a note."""
        lst = self.lists[outer]
        links = [n for n, f in lst["fields"].items() if f.get("attr") == "href"]
        same = [n for n in links if (lst["fields"][n].get("locator") or {}).get("role") == "link"]
        pick = (same or links)[:1]
        if not pick or len(links) > 1 and len(same) != 1:
            self.notes.append(f"a link in an item of {outer!r} was clicked, but which of its address fields it is "
                              "is unclear: the click stays one click")
            return None
        return {"type": "for_each", "over": outer, "as": "item",
                "max_items": max(1, min(MAX_EACH, int(lst.get("max_items") or MAX_EACH))),
                "steps": [{"type": "navigate", "url": "${vars.item." + pick[0] + "}",
                           "label": f"get the file of one of the {outer}"}]}

    def _load_first(self, url: str) -> None:
        """A list marked on the page the browser already showed when the recording started: the flow loads that page
        first, or a replay would read whatever page is open."""
        navs = [st for st in self.steps if st.get("type") == "navigate"]
        if url and (not navs or _bare(navs[-1]["url"]) != _bare(url)) and not self._on_page_after_act(url):
            self.steps.append({"type": "navigate", "url": url})

    def _on_page_after_act(self, url: str) -> bool:
        """Did an act since the last navigate (a click) take the page to `url`? Then the act is how it got there."""
        last_nav = max((i for i, st in enumerate(self.steps) if st.get("type") == "navigate"), default=-1)
        return any(st.get("type") in ("click", "press") for st in self.steps[last_nav + 1:]) and bool(url)

    def _each(self, ev: dict[str, Any]) -> None:
        name = str(ev["name"])
        if name in self.list_at and self.loop is None and len(self.list_at) == 1:
            name = ev["name"] = f"{name}_page"  # the item's page under the list's own name: keep the two apart
        outer = next((n for n in reversed(list(self.list_at)) if n != name), None)
        if self.loop is not None and self.loop["steps"][1]["save_as"] == name:  # marked again: replace the read
            self.loop["steps"][1] = extract_step(ev, single=True)
            self.lists[name] = self.loop["steps"][1]
            return
        if outer is None:
            self.notes.append(f"list {name!r} is marked for each item, but no list was marked before it: mark the "
                              "list first (flow_record_list on one of its items), then open one item")
            return
        at = self.list_at[outer]
        lst = self.lists[outer]
        url = link_field(lst["fields"])
        if url is None:
            self.notes.append(f"list {outer!r} has no field with each item's address, so its items cannot be visited "
                              "one by one: add one with flow_record_list(field='url') on an item's link")
            return
        _loop_needs(lst, url)
        dropped = len(self.steps) - at - 1
        del self.steps[at + 1:]  # opening the one item by hand: the loop visits each item instead
        if dropped:
            self.notes.append(f"the {dropped} step(s) that opened one item became a visit to each item's address")
        body = [{"type": "navigate", "url": "${vars.item." + url + "}", "label": f"open one of the {outer}"},
                extract_step(ev, single=True)]
        self.loop = {"type": "for_each", "over": outer, "as": "item",
                     "max_items": max(1, min(MAX_EACH, int(lst.get("max_items") or MAX_EACH))), "steps": body}
        self.steps.append(self.loop)
        self.lists[name] = body[1]
        self.outputs = {outer: name}

    def click_in_list(self, ev: dict[str, Any]) -> bool:
        """A click on a link inside the marked list's item that left the page where it was (a download): the flow
        visits that link of every item instead (a for_each of visits, each a read). True when it became one."""
        loc = ev.get("locator") or {}
        if self.loop is not None or not self.list_at or loc.get("role") != "link" or ev.get("wrote") is not False:
            return False
        outer = next(reversed(list(self.list_at)))
        if len(self.steps) != self.list_at[outer] + 1 or str(ev.get("url") or "").split("#")[0] != str(
                ev.get("from") or "").split("#")[0]:
            return False  # something came between, or the page went elsewhere (an item's page: each=true)
        loop = self._download_loop(outer)
        if loop is None:
            return False
        self.loop = loop
        self.steps.append(self.loop)
        self.notes.append(f"a click on a link in one item of {outer!r} that left the page where it was (a download) "
                          "became a visit to that link of every item")
        return True

    def add_list_field(self, ev: dict[str, Any]) -> None:
        step = self.lists.get(str(ev.get("list") or ""))
        name, spec = str(ev.get("field") or ""), ev.get("spec")
        if step is None or not name or not isinstance(spec, dict):
            self.notes.append(f"a field {name!r} was marked for a list this recording has no step for")
            return
        f = {k: v for k, v in spec.items() if k in ("locator", "attr", "read")}
        if f.get("attr") == "href":
            f["format"] = "uri"
        if ev.get("required", True):
            f["required"] = True
        step["fields"][name] = f
        anchored = ev.get("anchors")
        if isinstance(anchored, dict):  # a field added can anchor the others (runner.listanchors): all again
            for fname, fspec in step["fields"].items():
                fspec.pop("past", None)
                if isinstance(anchored.get(fname), dict) and anchored[fname]:
                    fspec["past"] = dict(anchored[fname])


TITLES = ("title", "headline", "heading", "name", "subject")


def _loop_needs(lst: dict[str, Any], url: str) -> None:
    """A list read only to visit its items (their pages are what the flow returns) is checked by what the visits
    need: each item's address, and its title. Its other fields stay, no longer required: none of them is returned,
    and a field the page lost or moved (a card of plain boxes with no paragraph) would fail a list that still holds
    every item to visit, while each item's page keeps its own checks."""
    for name, spec in lst["fields"].items():
        if name != url and name.rstrip("_0123456789") not in TITLES:
            spec.pop("required", None)


def _inside(loc: dict[str, Any], items: dict[str, Any]) -> bool:
    """Is a locator anchored inside an element of the list items' kind (`link within row #2`, items `row`)?"""
    role = items.get("role")
    node = loc.get("within")
    while isinstance(node, dict):
        if role and node.get("role") == role:
            return True
        node = node.get("within")
    return False


# ---------------------------------------------------------------- params at the stop


def _replace_in_url(url: str, value: str, name: str) -> tuple[str, bool]:
    """`value` as ${name} where it is a whole path segment or query value (decoded), and whether it was."""
    parts = urlsplit(url)
    hit = False
    segs = []
    for seg in parts.path.split("/"):
        if seg and unquote(seg) == value:
            segs.append("${" + name + "}")
            hit = True
        else:
            segs.append(seg)
    query = []
    for pair in parts.query.split("&") if parts.query else []:
        key, eq, val = pair.partition("=")
        if eq and unquote(val.replace("+", " ")) == value:
            query.append(f"{key}=${{{name}}}")
            hit = True
        else:
            query.append(pair)
    return urlunsplit((parts.scheme, parts.netloc, "/".join(segs), "&".join(query), parts.fragment)), hit


def _walk(steps: list[dict[str, Any]]):
    for step in steps:
        yield step
        for key in ("steps", "then", "else"):
            if isinstance(step.get(key), list):
                yield from _walk(step[key])


def apply_params(draft: dict[str, Any], params: dict[str, Any], notes: list[str]) -> None:
    """Make each named literal of the recording a param of the draft (the module's docstring)."""
    props: dict[str, Any] = draft["params"]["properties"]
    required: list[str] = draft["params"]["required"]
    for name, value in params.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", str(name)) or name in ("on", "vars", "trigger", "version"):
            notes.append(f"param {name!r}: a name is lowercase_with_underscores")
            continue
        if isinstance(value, bool) or value is None:
            notes.append(f"param {name!r}: give the value it had in the recording (a text or a whole number)")
            continue
        if isinstance(value, int):
            _count_param(draft, name, value, notes)
            continue
        _text_param(draft, props, required, name, str(value), notes)


def _count_param(draft: dict[str, Any], name: str, value: int, notes: list[str]) -> None:
    loops = [s for s in _walk(draft["steps"]) if s.get("type") == "for_each"]
    if not loops:
        lists = [s for s in draft["steps"] if s.get("type") == "extract"]
        if not lists:
            notes.append(f"param {name!r}: a number says how many items to take, and this flow reads no list "
                         "(mark one with flow_record_list)")
            return
        loop = lists[-1]  # how many records the list reads
    else:
        loop = loops[0]
    most = int(loop["max_items"])
    if value > most:
        loop["max_items"] = most = min(MAX_EACH if loop["type"] == "for_each" else MAX_LIST_ITEMS * MAX_PAGES, value)
    if loop["type"] == "extract":
        loop["min_items"] = min(int(loop.get("min_items") or 1), value)
    else:  # the list the loop goes over reads only as many records as the loop takes (fifty stories read for three
        # timed out on a real section page)
        lst = next((s for s in draft["steps"] if s.get("type") == "extract" and s.get("save_as") == loop.get("over")),
                   None)
        if lst is not None and not lst.get("count"):
            lst["count"] = name
            lst["min_items"] = min(int(lst.get("min_items") or 1), value)
    loop["count"] = name
    draft["params"]["properties"][name] = {"type": "integer", "minimum": 1, "maximum": most,
                                            "default": max(1, min(value, most)),
                                            "description": "how many items to take", "show": True}


def _text_param(draft: dict[str, Any], props: dict[str, Any], required: list[str], name: str, value: str,
                notes: list[str]) -> None:
    used = 0
    for old, prop in list(props.items()):  # a typed text of that value: the param it already is, renamed
        if value in (prop.get("examples") or []) and old != name:
            props[name] = {**props.pop(old), "description": prop.get("description") or name}
            required[:] = [name if r == old else r for r in required]
            _rename_refs(draft["steps"], old, name)
            used += 1
    for step in _walk(draft["steps"]):
        if isinstance(step.get("url"), str) and "${vars." not in step["url"]:
            step["url"], hit = _replace_in_url(step["url"], value, name)
            used += hit
        loc = step.get("locator")
        if step.get("type") == "click" and isinstance(loc, dict) and loc.get("name") == value:
            loc["name"] = "${" + name + "}"
            used += 1
    if not used:
        lowered = [s["url"] for s in _walk(draft["steps"]) if isinstance(s.get("url"), str)
                   and _replace_in_url(s["url"], value.lower(), name)[1]]
        hint = (f" (the address has it as {quote(value.lower())!r}: give that)" if lowered else "")
        notes.append(f"param {name!r}: {value!r} is not a page address part, a link's name or a typed text in this "
                     f"recording, so nothing became a param{hint}")
        return
    if name not in props:
        props[name] = {"type": "string", "description": name.replace("_", " "), "examples": [value[:80]],
                       "show": True}
    if name not in required:
        required.append(name)


def _rename_refs(steps: list[dict[str, Any]], old: str, new: str) -> None:
    for step in _walk(steps):
        if step.get("param") == old:
            step["param"] = new
        for key in ("url", "text"):
            if isinstance(step.get(key), str):
                step[key] = step[key].replace("${" + old + "}", "${" + new + "}")
        rb = step.get("readback") or {}
        cond = rb.get("condition") or {}
        for key in ("equals", "contains"):
            if isinstance(cond.get(key), str):
                cond[key] = cond[key].replace("${" + old + "}", "${" + new + "}")


def suggest(draft: dict[str, Any]) -> list[str]:
    """Literals of the recording worth making params, in a few words each: what a person would change next time."""
    out: list[str] = []
    for step in _walk(draft["steps"]):
        url = step.get("url")
        if isinstance(url, str) and "${" not in url:
            parts = urlsplit(url)
            for seg in [s for s in parts.path.split("/") if s][-2:]:
                word = unquote(seg)
                if re.fullmatch(r"[A-Za-z][\w-]{1,40}|\d{4}-\d{2}", word) and not re.fullmatch(r"\d+", word):
                    out.append(f"{word!r} in {parts.path} (a category, a month, a name?)")
            for pair in parts.query.split("&") if parts.query else []:
                key, eq, val = pair.partition("=")
                if eq and val and key.lower() not in ("page", "p", "offset"):
                    out.append(f"{unquote(val)!r} for {key}= (a search, a filter?)")
    loops = [s for s in _walk(draft["steps"]) if s.get("type") == "for_each"]
    if loops and not loops[0].get("count"):
        out.append(f"how many items to take (now {loops[0]['max_items']}): count=5")
    for name, prop in draft["params"]["properties"].items():
        if prop.get("examples"):
            out.append(f"typed text {name!r} is already a param")
    return list(dict.fromkeys(out))[:6]
