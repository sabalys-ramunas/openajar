"""The outline as agents read it (S3-06): a link's target on the link's line, no [cursor=pointer] on a role that is
actionable anyway, nameless single-child generic wrappers left out, and every parser of outlines reading the target
from either form (` -> /path` now, a `- /url:` line in older outlines and saved fixtures)."""

from __future__ import annotations

from openajar.keepalive.visit import outline_nodes
from openajar.node.snapshot import build_outline, find_refs, parse_line
from openajar.pilot.page import parse_page
from openajar.runner import flowtest
from openajar.runner.siteapis import discover

RAW = """\
- generic [ref=e1]:
  - generic [ref=e2]:
    - link "Next" [ref=e3] [cursor=pointer] [box=1,2,3,4]:
      - /url: /ok2
    - link [ref=e4] [cursor=pointer]:
      - /url: "https://example.com/a?b: c"
      - img "logo" [ref=e5]
  - button "Go" [ref=e6] [cursor=pointer]
  - generic [ref=e7] [cursor=pointer]: Show more
  - generic [ref=e8]:
    - generic [ref=e9]:
      - paragraph [ref=e10]: hello
"""


def test_the_outline_is_compact_and_keeps_every_ref():
    text, refs, _ = build_outline(RAW)
    assert text.splitlines() == [
        "- generic:",
        "  - generic:",
        '    - link "Next" [ref=e3] -> /ok2',
        '    - link [ref=e4] -> "https://example.com/a?b: c":',
        '      - img "logo"',
        '  - button "Go" [ref=e6]',
        "  - generic [ref=e7] [cursor=pointer]: Show more",  # the pointer is what makes this one actionable
        "  - paragraph: hello",  # two nameless wrappers of one child each, left out
    ]
    assert refs == 4 and find_refs(text) == ["e3", "e4", "e6", "e7"]


def test_parse_line_reads_the_target_and_keeps_the_tail():
    line = parse_line('    - link "Next" [ref=e3] -> /ok2')
    assert (line.role, line.name, line.ref, line.url) == ("link", "Next", "e3", "/ok2")
    quoted = parse_line('- link [ref=e4] -> "https://example.com/a?b: c":')
    assert quoted.url == "https://example.com/a?b: c" and quoted.raw[quoted.attrs_span[1]:] == ":"
    with_text = parse_line('- link "x" [ref=e5] -> https://example.com/x: more words')
    assert with_text.url == "https://example.com/x" and with_text.raw[with_text.attrs_span[1]:] == ": more words"
    hinted = parse_line("- link [ref=e6] -> /vote (hint: upvote)")
    assert hinted.url == "/vote" and hinted.raw[hinted.attrs_span[1]:] == " (hint: upvote)"
    assert parse_line('- button "Go" [ref=e7]').url is None


NEW = """\
- main:
  - article "Post by Ada":
    - link "Ada" [ref=e3] -> /u/ada
    - paragraph: The engine weaves algebraic patterns.
    - link "permalink" [ref=e4] -> /p/1
"""
OLD = """\
- main:
  - article "Post by Ada":
    - link "Ada" [ref=e3] [cursor=pointer]:
      - /url: /u/ada
    - paragraph: The engine weaves algebraic patterns.
    - link "permalink" [ref=e4] [cursor=pointer]:
      - /url: /p/1
"""


def test_every_outline_parser_reads_a_links_target_in_both_forms():
    for text in (NEW, OLD):
        assert [(n.ref, n.url) for n in outline_nodes(text)] == [("e3", "/u/ada"), ("e4", "/p/1")]
        assert [e.href for e in parse_page(text).elements if e.role == "link"] == ["/u/ada", "/p/1"]
        root, _ = discover.parse_outline(text)
        assert [n.url for n in root.walk() if n.role == "link"] == ["/u/ada", "/p/1"]
        tree = flowtest.parse_outline(text)
        assert [el.attrs.get("href") for el in _walk(tree) if el.role == "link"] == ["/u/ada", "/p/1"]


def _walk(el):
    yield el
    for child in el.children:
        yield from _walk(child)
