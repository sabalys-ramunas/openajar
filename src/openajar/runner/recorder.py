"""Recorder: turn the actions someone took in a lane into a draft flow.

Action events are structured, one per executed browser action, and carry a structural
locator resolved at action time (never the snapshot ref the agent used):

    {"action": "click" | "type" | "fill" | "select" | "press" | "scroll" | "upload" | "navigate",
     "url": "...", "locator": {"role": "button", "name": "Like", "within": {...}},
     "text": "...", "option": "...", "key": "Enter", "ok": true, "sensitive": false,
     "state_before": {"attributes": {"aria-pressed": "false"}, "value": ...},
     "state_after":  {"attributes": {"aria-pressed": "true"}, "value": ...}}

The interaction layer pushes events with `observe(lane, event)` while a recording is
active. Typed text becomes a param (named from the field's accessible name), with an
inline readback that the field holds it. A click whose target's own state toggled
(aria-pressed, aria-checked, ...) becomes a writing step with a readback of that state;
when pressing renames the control ("Like" becomes "Remove Like"), the readback looks for it
under its new name in the same anchor. Typing into a sensitive field (a password, a code)
is never stored, not even while the recording runs. Typed text becomes a URL param only
where it is a whole path segment or query value.

A navigate to the page a click or a key press was on, or landed on, right after it is the agent's look at
its own work, not a step: when that action sent something (a form's submit, a link: `sent` on its event,
or its element gone from the page after it), the draft leaves the reload out, because on a replay it would
cancel what the action sent before it left (docs/design/intent.md, F1). The driver waits for what an action
sent too; the reload is still no part of what the flow is for.

What the flow is for, in the recording agent's words (flow_record_stop's `purpose` and `steps`), becomes
the draft's description and its steps' labels: short, capped, and read by a rescuer as untrusted text
(runner/rescue/brief.py). A step's phrase goes to the step its action became, and to the wait_for the
recorder put before it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import unquote, unquote_plus, urlsplit, urlunsplit

from openajar.core.errors import InvalidRequest, NotFound
from openajar.core.locator import Locator
from openajar.core.models import Effect, parse_lane_id
from openajar.runner.recordlists import ACTING, ListDrafting, apply_params, trim_trailing_loads
from openajar.runner.store import RunnerStore
from openajar.runner.util import Clock, clip_text

STATE_ATTRS = ("aria-pressed", "aria-checked", "aria-selected", "aria-expanded", "aria-current")
MAX_EVENTS = 2000
_SENSITIVE_RE = re.compile(r"pass(word)?|code|otp|secret|pin\b", re.IGNORECASE)
_NUMBER_RE = re.compile(r"\d[\d.,]*[KkMm]?")
_REGEX_SPECIALS = set("\\^$.|?*+()[]{}/-")  # read the same by Python and the browser


def _sensitive(ev: dict[str, Any]) -> bool:
    loc = ev.get("locator") or {}
    return bool(ev.get("sensitive")) or bool(_SENSITIVE_RE.search(str(loc.get("name") or loc.get("label") or "")))


def _norm(text: Any) -> str:
    return " ".join(str(text).split())


def _name_matches(loc: dict[str, Any], name: str) -> bool:
    want, match = loc.get("name"), loc.get("match", "exact")
    if want is None:
        return True
    if match == "regex":
        try:
            return re.search(want, name) is not None
        except re.error:
            return False
    return _norm(want) in _norm(name) if match == "contains" else _norm(want) == _norm(name)


def _name_like(name: str, match: str) -> tuple[str, str]:
    """(name, match) for a renamed control: count tolerant when the recorded name was."""
    name = _norm(name)
    if match == "regex" and _NUMBER_RE.search(name):
        esc = ["".join("\\" + c if c in _REGEX_SPECIALS else c for c in piece) for piece in _NUMBER_RE.split(name)]
        return "^" + r"\d[\d.,]*[KkMm]?".join(esc) + "$", "regex"
    return name, "exact"


def renamed_after(loc: dict[str, Any] | None, before: dict[str, Any], after: dict[str, Any]) -> str | None:
    """The control's new accessible name when acting renamed it ("Like" -> "Remove Like") and
    the recorded locator no longer matches it; else None."""
    if not loc or not loc.get("role") or loc.get("name") is None:
        return None
    ba = (before.get("attributes") or {}).get("aria-label")
    aa = (after.get("attributes") or {}).get("aria-label")
    if aa is not None:
        new = aa if aa != ba else None
    elif ba is None and before.get("text") is not None and after.get("text") is not None:
        new = after["text"] if _norm(before["text"]) != _norm(after["text"]) else None
    else:
        new = None
    if not new or not _norm(new) or _name_matches(loc, new):
        return None
    return _norm(new)


def _url_with_params(url: str, typed: dict[str, str]) -> str:
    """Typed text becomes ${param} only where it is a whole path segment or query value."""
    if not typed:
        return url
    parts = urlsplit(url)

    def sub(raw: str, decode) -> str | None:
        value = decode(raw)
        return "${" + typed[value] + "}" if value and value in typed else None

    path = "/".join(sub(seg, unquote) or seg for seg in parts.path.split("/"))
    query = []
    for pair in parts.query.split("&") if parts.query else []:
        key, eq, value = pair.partition("=")
        query.append(f"{key}={sub(value, unquote_plus) or value}" if eq else pair)
    return urlunsplit((parts.scheme, parts.netloc, path, "&".join(query), parts.fragment))


def _param_name(locator: dict[str, Any] | None, taken: set[str], fallback: str = "text") -> str:
    raw = (locator or {}).get("name") or (locator or {}).get("label") or fallback
    words = re.findall(r"[a-z0-9]+", raw.lower())
    stop = {"a", "an", "the", "your", "write", "enter", "add", "type", "here", "please"}
    words = [w for w in words if w not in stop][:3] or [fallback]
    name = "_".join(words)[:32].strip("_") or fallback
    if name[0].isdigit():
        name = f"p_{name}"
    if name in ("on", "vars", "trigger", "version", "ctx"):
        name = f"{name}_text"
    base, n = name, 2
    while name in taken:
        name = f"{base}_{n}"
        n += 1
    return name


INPUT_ACTIONS = ("type", "fill", "select", "upload")  # what an action that sends carries
SEND_ACTIONS = ("click", "press")
ACTIONS = ("click", "type", "fill", "select", "press", "scroll", "upload")
RECORDED_DESCRIPTION = "Replays steps recorded in the browser."  # a recording given no purpose
PURPOSE_CHARS = 200   # the flow's purpose, in the recording agent's words
LABEL_CHARS = 60      # one step's phrase
MAX_LABELS = 200


def _phrase(text: Any, limit: int) -> str:
    """One line of plain words, at most `limit` characters."""
    words = " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())
    return words if len(words) <= limit else words[:limit - 3].rstrip() + "..."


def _address(url: Any) -> str:
    return str(url or "").split("#", 1)[0].rstrip("/")


def _sent(ev: dict[str, Any]) -> bool:
    """The action sent something the page went on to load: the event says so, or its element left the page."""
    if ev.get("sent") is not None:
        return bool(ev["sent"])
    return ev.get("state_before") is not None and "state_after" in ev and ev.get("state_after") is None


def labels_for(events: list[dict[str, Any]], phrases: list[str] | None) -> tuple[list[str | None] | None, str | None]:
    """(one label per event or None, a note): the agent's phrases matched to the recording, in order, one per
    browser_navigate and browser_act it made, or one per browser_act only. Any other count matches nothing."""
    if not phrases:
        return None, None
    kept = [ev for ev in events if ev.get("ok") is not False]
    calls = [i for i, ev in enumerate(kept) if ev.get("action") in ("navigate", *ACTIONS)]
    acts = [i for i in calls if kept[i].get("action") != "navigate"]
    clipped = [_phrase(p, LABEL_CHARS) for p in phrases[:MAX_LABELS]]
    for where in (calls, acts):
        if len(where) == len(clipped):
            out: list[str | None] = [None] * len(kept)
            for i, label in zip(where, clipped, strict=True):
                out[i] = label or None
            return out, None
    return None, (f"steps: {len(phrases)} phrase(s) for {len(acts)} action(s) and {len(calls) - len(acts)} "
                  "page load(s) recorded, so no step got one; set the steps' labels with flow_save")


class Recorder:
    def __init__(self, store: RunnerStore, clock: Clock | None = None):
        self.store = store
        self.clock = clock or Clock()

    def active(self, lane: str) -> bool:
        return self.store.get_recording(lane) is not None

    def start(self, lane: str, principal: dict[str, Any] | None = None) -> dict[str, Any]:
        parse_lane_id(lane)
        now = self.clock.now()
        self.store.put_recording(lane, now, principal or {}, [])
        return {"lane": lane, "recording": True, "started_at": now.isoformat()}

    def observe(self, lane: str, event: dict[str, Any]) -> bool:
        """Append an action event if a recording is active on the lane. Returns True if kept."""
        rec = self.store.get_recording(lane)
        if rec is None:
            return False
        events = rec["events"]
        if len(events) >= MAX_EVENTS:
            return False
        ev = dict(event)
        if _sensitive(ev):
            # never stored, not even until the recording stops; the draft drops the step
            ev["sensitive"] = True
            for key in ("text", "option"):
                ev.pop(key, None)
            for key in ("state_before", "state_after"):
                if isinstance(ev.get(key), dict):
                    ev[key] = {k: v for k, v in ev[key].items() if k not in ("value", "text")}
        ev.setdefault("at", self.clock.now().isoformat())
        events.append(ev)
        self.store.put_recording(lane, rec["started_at"], rec["principal"], events)
        return True

    def stop(self, lane: str, *, pulled: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        rec = self.store.get_recording(lane)
        if rec is None:
            raise NotFound(f"no recording is active on {lane}; start one with flow_record_start")
        self.store.delete_recording(lane)
        events = rec["events"] or list(pulled or [])
        return {"lane": lane, "started_at": rec["started_at"], "principal": rec["principal"], "events": events}

    # ------------------------------------------------------------ events -> draft

    def build(self, events: list[dict[str, Any]], *, lane: str, flow_id: str | None = None,
              effect: Effect | str | None = None, title: str | None = None,
              started_at: datetime | None = None, purpose: str | None = None,
              steps: list[str] | None = None) -> tuple[dict[str, Any], list[str]]:
        """Return (draft definition, notes). The draft still needs review: set the effect and
        add a readback for the final action when the recorder could not derive one."""
        draft, notes, _ = self.build_checked(events, lane=lane, flow_id=flow_id, effect=effect, title=title,
                                             started_at=started_at, purpose=purpose, steps=steps)
        return draft, notes

    def build_checked(self, events: list[dict[str, Any]], *, lane: str, flow_id: str | None = None,
                      effect: Effect | str | None = None, title: str | None = None,
                      started_at: datetime | None = None, purpose: str | None = None,
                      steps: list[str] | None = None,
                      params: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str], str | None]:
        """build, plus why the draft must not be saved (None when it may): every action the recording
        saw was dropped, so the flow would only navigate, or an input it saw before an action that sends
        (a click or a key press) was dropped, so the replay would send without it (QA-2 #15). `purpose`
        and `steps` are the recording agent's words (the module's docstring)."""
        ws, name = parse_lane_id(lane)
        stamp = (started_at or self.clock.now()).strftime("%Y%m%d%H%M")
        flow_id = flow_id or f"{ws}.{name}.draft-{stamp}"
        d = _Draft()
        kept = [ev for ev in events if ev.get("ok") is not False]
        labels, mismatch = labels_for(events, steps)
        for i, ev in enumerate(kept):
            d.add(ev, labels[i] if labels else None)
        if mismatch:
            d.notes.append(mismatch)
        if not d.steps:
            raise InvalidRequest("nothing was recorded: no actions with structural locators reached the recorder")
        eff = Effect(effect) if effect else (Effect.DRAFT if d.acted else Effect.READ)
        if not effect and d.acted:
            d.notes.append("recorded with effect 'draft', but every input step counts as commit until the owner "
                           "marks the steps that publish nothing with \"publishes\": false")
        draft = {
            "id": flow_id, "title": title or f"Recorded on {lane}", "lane": lane, "effect": str(eff),
            # what an agent reads in the typed tool; review advice for the author goes in the lint warnings
            "description": _phrase(purpose, PURPOSE_CHARS) or RECORDED_DESCRIPTION,
            "params": {"type": "object", "properties": d.props, "required": d.required, "additionalProperties": False},
            "steps": d.steps,
        }
        if d.outputs:  # what a run returns: the records the marked lists read (runner.recordlists)
            draft["outputs"] = dict(d.outputs)
            if trim_trailing_loads(d.steps):
                d.notes.append("left out the page loads after the last list: they read nothing")
            host = urlsplit(next((ev.get("url") for ev in kept if ev.get("url")), "") or "").hostname
            if host:
                draft["domain"] = host
        if params:
            apply_params(draft, params, d.notes)
        if d.skipped_in_loop:
            d.notes.append(f"left out {d.skipped_in_loop} page load(s) and act(s) after the item's page was marked: the "
                           "loop visits each item itself")
        d.download_note()
        return draft, d.notes, d.problem()


@dataclass
class _Draft(ListDrafting):
    """What build_checked collects while it reads a recording, event by event."""
    steps: list[dict[str, Any]] = field(default_factory=list)
    props: dict[str, Any] = field(default_factory=dict)
    required: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    typed: dict[str, str] = field(default_factory=dict)  # typed value -> param name
    acted: bool = False
    last_nav_index: int | None = None
    dropped: list[str] = field(default_factory=list)       # actions the draft left out
    lost_inputs: list[str] = field(default_factory=list)   # inputs among them (typing, a choice, a file)
    sent_without: list[str] = field(default_factory=list)  # those lost before an action that sends was recorded
    last_send: dict[str, Any] | None = None  # the click or key press the last step came from, if it sent something
    choices: list[tuple[dict[str, Any], str | None, str | None]] = field(default_factory=list)  # select steps:
    # (the step, its form field's name, the option's value), for a visit whose address carries the choice

    def __post_init__(self) -> None:
        self._lists_init()

    def drop(self, action: Any, note: str) -> None:
        self.notes.append(note)
        self.dropped.append(str(action))
        if action in INPUT_ACTIONS:
            self.lost_inputs.append(str(action))

    def add(self, ev: dict[str, Any], label: str | None = None) -> None:
        start = len(self.steps)
        self._add(ev)
        if label:
            for step in self.steps[start:]:
                step["label"] = label
            if ev.get("action") in ("navigate", *SEND_ACTIONS, "select") and len(self.steps) <= start \
                    and self.steps and self.steps[-1]["type"] == "navigate" and ev.get("url"):
                self.steps[-1]["label"] = label  # a load that replaced the one before it, or the steps it carries

    def _add(self, ev: dict[str, Any]) -> None:
        action = ev.get("action")
        loc_data = ev.get("locator")
        if action == "list":
            self.add_list(ev)
            return
        if action == "list_field":
            self.add_list_field(ev)
            return
        if self.in_loop() and action in ("navigate", *ACTIONS):
            self.skipped_in_loop += 1  # the loop visits each item: what the agent did after it is not a step
            return
        if action == "click" and self.click_in_list(ev):
            return
        if action == "select" and _visit(ev, loc_data) and _carried(str(ev.get("url")), *_choice(ev)):
            self._navigate({"action": "navigate", "url": ev["url"], "ok": True})  # the menu took the page there
            self.notes.append(f"the choice {_phrase(ev.get('option'), 40)!r} became part of the address it opened")
            return
        if action in SEND_ACTIONS and _visit(ev, loc_data):
            ev = {"action": "navigate", "url": ev["url"], "ok": True}  # it only took the page somewhere (a GET)
            self._navigate(ev)
            self._typed_into_url()
            return
        if action == "navigate":
            self._navigate(ev)
            return
        if action in ("snapshot", "screenshot", "hover", "read"):
            return
        self.last_send = None
        if action not in ACTIONS:
            self.drop(action, f"dropped an unsupported action: {action!r}")
            return
        if not loc_data and action != "press":
            self.drop(action, f"dropped a {action} with no structural locator (only refs were recorded)")
            return
        try:
            loc = Locator.model_validate(loc_data).model_dump(exclude_none=True) if loc_data else None
        except ValueError as e:
            self.drop(action, f"dropped a {action}: {clip_text(str(e), 120)}")
            return
        if loc is not None and self.last_nav_index is not None and self.last_nav_index == len(self.steps) - 1:
            self.steps.append({"type": "wait_for", "locator": loc})
        self.acted = True
        if action in SEND_ACTIONS and self.lost_inputs:
            self.sent_without = list(self.lost_inputs)
        self._act(ev, action, loc)
        if action in SEND_ACTIONS and _sent(ev):
            self.last_send = ev

    def _typed_into_url(self) -> None:
        """Text typed for a search that the visit's address now carries as its param: the typing is the address's
        job now, so its steps go (and with them the flow's only input steps, for a search that only reads)."""
        nav = self.steps[-1] if self.steps and self.steps[-1]["type"] == "navigate" else None
        if nav is None:
            return
        carried = {name for name in self.props if "${" + name + "}" in nav["url"]}
        if not carried:
            return
        keep = [st for st in self.steps[:-1] if not (st["type"] in ("type", "fill") and st.get("param") in carried)]
        typed_at = {json.dumps(st.get("locator"), sort_keys=True) for st in self.steps[:-1]
                    if st["type"] in ("type", "fill") and st.get("param") in carried}
        keep = [st for st in keep if not (st["type"] == "wait_for" and json.dumps(st.get("locator"), sort_keys=True)
                                         in typed_at)]
        if len(keep) != len(self.steps) - 1:
            self.notes.append(f"the typing of {', '.join(sorted(carried))} became part of the search's address")
        self.steps[:] = [*keep, nav]
        self.acted = any(st["type"] in ACTIONS or st["type"] in ("type", "fill", "click", "press", "select")
                         for st in self.steps)

    def _reload(self, url: str) -> bool:
        """A navigate right after a click or key press that sent something, to the page it was on or landed on."""
        send = self.last_send
        return send is not None and _address(url) in {_address(send.get("url")), _address(send.get("from"))}

    def _navigate(self, ev: dict[str, Any]) -> None:
        url = str(ev.get("url") or "")
        if not url:
            return
        if self._reload(url):
            self.notes.append(f"left out a reload of {_address(url)} right after a {self.last_send['action']} that "
                              "sent something: on a replay it would cancel what was sent before it left")
            return
        self.last_send = None
        step = {"type": "navigate", "url": _url_with_params(url, self.typed)}
        if self.steps and self.steps[-1]["type"] == "navigate":
            self.steps[-1] = step
        else:
            self.steps.append(step)
        self.last_nav_index = len(self.steps) - 1
        self._choices_into_url()

    def _choices_into_url(self) -> None:
        """Choices from a menu (a select) since the page before, whose effect the address just visited carries: its
        query has the menu's field with the chosen value (a filter or a sort sent with GET). The address does the
        choosing now, so the choices go, with the waits for their menus and the plain load of the page they were
        on; for a filter that only reads, they were the flow's only input steps. A choice the address does not
        carry stays a step."""
        nav = self.steps[-1] if self.steps and self.steps[-1]["type"] == "navigate" else None
        if nav is None or not self.choices:
            return
        before = self.steps[:-1]
        since = max((i for i, st in enumerate(before) if st["type"] == "navigate"), default=-1) + 1
        tail = before[since:]
        carried = [(st, ev_name) for st, ev_name, value in self.choices
                   if any(st is t for t in tail) and _carried(nav["url"], ev_name, value)]
        if not carried:
            return
        gone = [st for st, _ in carried]
        menus = {json.dumps(st.get("locator"), sort_keys=True) for st in gone}
        keep_tail = [st for st in tail if not any(st is g for g in gone) and not (
            st["type"] == "wait_for" and json.dumps(st.get("locator"), sort_keys=True) in menus)]
        head = before[:since]
        if not keep_tail and head and head[-1]["type"] == "navigate":
            head = head[:-1]  # the page the menus were on: the visit to the filtered address loads it itself
        self.steps[:] = [*head, *keep_tail, nav]
        self.last_nav_index = len(self.steps) - 1
        self.choices = [c for c in self.choices if not any(c[0] is g for g in gone)]
        names = ", ".join(sorted({str(n) for _, n in carried if n})) or "a menu"
        self.notes.append(f"the choice{'s' if len(gone) != 1 else ''} in {names} became part of the address "
                          f"{_address(nav['url'])} visits: it carries {'them' if len(gone) != 1 else 'it'}")
        self.acted = any(st["type"] in ACTING for st in self.steps)

    def _act(self, ev: dict[str, Any], action: str, loc: dict[str, Any] | None) -> None:
        if action == "click":
            self.steps.append(_click_step(ev, loc))
            self.note_download(ev, self.steps[-1])
        elif action in ("type", "fill"):
            self._typing(ev, action, loc)
        elif action == "select":
            self.steps.append({"type": "select", "locator": loc, "option": str(ev.get("option") or ev.get("text") or "")})
            self.choices.append((self.steps[-1], *_choice(ev)))
        elif action == "press":
            step = {"type": "press", "key": str(ev.get("key") or ev.get("text") or "Enter")}
            if loc:
                step["locator"] = loc
            self.steps.append(step)
        elif action == "scroll":
            self.steps.append({"type": "scroll_to", "locator": loc})
        elif action == "upload":
            pname = _param_name({"name": "file"}, set(self.props), "file")
            self.props[pname] = {"type": "string", "description": "File to upload: a path on the node or a files ref"}
            self.required.append(pname)
            self.steps.append({"type": "upload", "locator": loc, "param": pname})

    def _typing(self, ev: dict[str, Any], action: str, loc: Any) -> None:
        text = str(ev.get("text") or "")
        if _sensitive(ev):
            self.drop(action, "dropped typing into a sensitive field; use login(on) or the vault instead")
            return
        pname = self.typed.get(text) or _param_name(loc, set(self.props))
        if pname not in self.props:
            self.props[pname] = {"type": "string", "description": f"Typed into {Locator(**loc).describe()}",
                                 "examples": [clip_text(text, 80)]}
            self.required.append(pname)
        self.typed[text] = pname
        after = ev.get("state_after") or {}
        cond_kind = "value" if after.get("value") is not None or "value" not in after else "text"
        cond = {"kind": cond_kind, ("equals" if cond_kind == "value" else "contains"): "${" + pname + "}"}
        self.steps.append({"type": "fill" if action == "fill" else "type", "locator": loc, "param": pname,
                           "readback": {"condition": cond}})

    def problem(self) -> str | None:
        """Why the draft must not be saved, or None."""
        sent_without = self.sent_without
        actions = [st for st in self.steps if st["type"] not in ("navigate", "wait_for")]
        if self.dropped and not actions:
            return (f"every action the recording saw ({len(self.dropped)}) was dropped, so the flow would only open "
                    "pages and nothing was saved. Record again, acting on elements the snapshot names "
                    "(see the notes)")
        if sent_without:
            return (f"{len(sent_without)} input{'s' if len(sent_without) != 1 else ''} before a click or key "
                    f"press ({', '.join(sent_without)}) {'were' if len(sent_without) != 1 else 'was'} dropped, "
                    "so the flow would send without them and nothing was saved. Record again (see the notes), "
                    "or save it with flow_save once the steps are whole")
        return None


def _choice(ev: dict[str, Any]) -> tuple[str | None, str | None]:
    """(the menu's form field name, the chosen option's value) of a select event, as far as it says: the choice the
    node read after it was made, else the element's name attribute."""
    got = ev.get("choice") if isinstance(ev.get("choice"), dict) else {}
    attrs = [((ev.get(k) or {}).get("attributes") or {}) for k in ("state_after", "state_before")]
    name = got.get("name") or next((a.get("name") for a in attrs if a.get("name")), None)
    value = got.get("value")
    return (str(name) if name else None), (str(value) if value is not None and str(value) != "" else None)


def _carried(url: str, name: str | None, value: str | None) -> bool:
    """Does the address carry a menu's choice: its query names the menu's field with the chosen value (any value
    when the value is not known), or, for a menu with no field name, holds the value as a whole query value or path
    segment?"""
    parts = urlsplit(url)
    query: dict[str, str] = {}
    for pair in parts.query.split("&") if parts.query else []:
        key, eq, raw = pair.partition("=")
        if eq:
            query.setdefault(unquote_plus(key), unquote_plus(raw))
    if name:
        return name in query and (value is None or query[name] == value)
    if not value:
        return False
    return value in query.values() or value in {unquote(seg) for seg in parts.path.split("/") if seg}


def _visit(ev: dict[str, Any], loc: Any) -> bool:
    """A click (a link, a search form's button) or a key press that sent nothing but the page's own navigation, a GET,
    to another address: on a replay a visit to that address does the same, and only reads (runner.recordlists,
    docs/WORKFLOWS.md "Lists")."""
    if ev.get("wrote") is not False or (ev.get("action") == "click" and not isinstance(loc, dict)):
        return False
    url, came = _address(ev.get("url")), _address(ev.get("from"))
    return bool(url) and url != came and urlsplit(url).scheme in ("http", "https")


def _click_step(ev: dict[str, Any], loc: Any) -> dict[str, Any]:
    """A click, with a readback when the control's state attribute changed (pressed, checked)."""
    step: dict[str, Any] = {"type": "click", "locator": loc}
    before = (ev.get("state_before") or {}).get("attributes") or {}
    after = (ev.get("state_after") or {}).get("attributes") or {}
    changed = [a for a in STATE_ATTRS if a in after and before.get(a) != after.get(a)]
    if changed:
        attr = changed[0]
        step["writes"] = True
        step["readback"] = {"condition": {"kind": "attribute", "name": attr, "equals": after[attr]}}
        step["label"] = f"set {attr} to {after[attr]}"
        new_name = renamed_after(loc, ev.get("state_before") or {}, ev.get("state_after") or {})
        if new_name:  # pressed, the control is found by its new name in the same anchor
            name, match = _name_like(new_name, loc.get("match", "exact"))
            renamed = {k: v for k, v in loc.items() if k not in ("nth", "name", "match")}
            step["readback"]["locator"] = {**renamed, "name": name,
                                           **({"match": match} if match != "exact" else {})}
    return step
