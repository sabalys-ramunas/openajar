"""How an extract finds its list, apart from what it checks: the shape a learned fix may change.

An extract step (runner.steps.ExtractStep) has two halves:

- **where** the records are: `items` (the repeating element), `pick`, and per field its `locator` and what it
  reads (`attr` or `read`). The page owns this half, and it drifts: a list's markup changes, a field moves.
- **what** a record must be: per field `pattern`, `format`, `capture`, `host`, `max_chars`, `required`, the
  labels, and on the step `min_items`, `max_items` and `save_as`. The flow's author owns this half, and for a
  read flow it is the readback: a run is proven by the records passing it.

A `ListShape` is the first half alone. It is what `ExtractStep.alternates` holds (tried in order when the
primary shape's records fail the checks) and what a list fix adds (`add_list_alternate`,
runner.rescue.lists). A shape names the step's fields and nothing else, so a fix can never change, drop or
add a check: it can only say where to look.

`ListMore` is how an extract reads past the first screen: a `next` link it follows (its address, read from
the page and loaded as a navigation is, on the flow's own site) up to `max_pages`, or `scroll` times it
scrolls the last record into view for the page to load more. Both only read.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import Field, model_validator

from openajar.core.locator import ATTR_NAME_RE, Locator, StrictModel

MAX_LIST_ALTERNATES = 4
MAX_PAGES = 20
MAX_SCROLLS = 20
MAX_EXTRACT_WAIT_MS = 60_000  # the longest an extract waits for its records to pass, learned or written
MAX_PAST = 8
PAST_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def check_past(past: dict[str, int] | None, locator: Locator | None) -> None:
    """`past` (runner.listanchors) belongs to a field found by its place: which of the elements before it held which
    other field."""
    if not past:
        return
    if locator is None or not locator.nth:
        raise ValueError("past belongs to a field found by its place (a locator with nth of 1 or more)")
    if len(past) > MAX_PAST:
        raise ValueError(f"past names at most {MAX_PAST} fields")
    for name, j in past.items():
        if not PAST_NAME_RE.match(str(name)) or isinstance(j, bool) or not isinstance(j, int) or not 0 <= j < locator.nth:
            raise ValueError("past maps a field name to the place (from 0, before the field's own) of the element "
                             "that held it")


class ShapeField(StrictModel):
    """Where one field of a record is: the item itself, or the one element `locator` finds inside it, and what
    is read there (an attribute, or text). `past`, for a field found by its place, is what the elements before it
    held (runner.listanchors): checked on every read, so a field the page shifted is noticed."""

    locator: Locator | None = None
    attr: str | None = Field(default=None, pattern=ATTR_NAME_RE)
    read: Literal["own_text", "text", "value"] | None = None
    past: dict[str, int] | None = None

    @model_validator(mode="after")
    def _one(self) -> ShapeField:
        if (self.attr is None) == (self.read is None):
            raise ValueError("a field reads exactly one of attr (a machine attribute) or read (text)")
        check_past(self.past, self.locator)
        return self


class ListShape(StrictModel):
    """Where a list's records are, for every field the step declares (and only those), and, for a step that
    reads further pages, how the page shows more: where its link to the next page is (`next`, in place of
    `more.next`), or that it loads more as the reader scrolls (`scroll`: at most that many loads, in place of the
    next link), for a list that moved from pages to scrolling."""

    items: Locator
    pick: Literal["outermost", "card"] | None = None
    fields: dict[str, ShapeField] = Field(min_length=1, max_length=30)
    next: Locator | None = None
    scroll: int | None = Field(default=None, ge=1, le=MAX_SCROLLS)

    @model_validator(mode="after")
    def _one_way(self) -> ListShape:
        if self.next is not None and self.scroll is not None:
            raise ValueError("a shape shows more one way: next (a link) or scroll (loads as the reader scrolls)")
        return self


class ListMore(StrictModel):
    """Read past the first screen: follow `next` (a link) up to `max_pages` pages in all, or scroll the last
    record into view `scroll` times. One of the two."""

    next: Locator | None = None
    max_pages: int | None = Field(default=None, ge=2, le=MAX_PAGES)
    scroll: int | None = Field(default=None, ge=1, le=MAX_SCROLLS)

    @model_validator(mode="after")
    def _one(self) -> ListMore:
        if (self.next is None) == (self.scroll is None):
            raise ValueError("more reads further one way: next (a link, with max_pages) or scroll (a count)")
        if self.next is not None and self.max_pages is None:
            raise ValueError("more.next needs max_pages: how many pages to read in all")
        if self.scroll is not None and self.max_pages is not None:
            raise ValueError("max_pages belongs to more.next")
        return self


def shape_of(step: object) -> ListShape:
    """The primary shape of an extract step: its items, pick and each field's locator and read."""
    fields = {name: ShapeField(locator=f.locator, attr=f.attr, read=f.read, past=getattr(f, "past", None))
              for name, f in step.fields.items()}
    more = getattr(step, "more", None)
    return ListShape(items=step.items, pick=getattr(step, "pick", None), fields=fields,
                     next=more.next if more is not None else None)


def check_shape(shape: ListShape, names: set[str], what: str) -> None:
    """A shape covers exactly the step's fields: a fix says where each one is, and adds or drops none."""
    have = set(shape.fields)
    for name, f in shape.fields.items():
        if f.past and (not set(f.past) <= names or name in f.past):
            raise ValueError(f"{what}: field {name}'s past names other fields of the step")
    if have != names:
        missing, extra = sorted(names - have), sorted(have - names)
        words = "; ".join(x for x in (f"missing {', '.join(missing)}" if missing else "",
                                      f"not a field of the step: {', '.join(extra)}" if extra else "") if x)
        raise ValueError(f"{what} names the step's fields, all of them and no others ({words})")
