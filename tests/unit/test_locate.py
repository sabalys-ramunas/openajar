"""openajar.node.locate: the pure matching, explaining and ranking over an outline. Each stage of
Locator's docstring has its explanation; candidates come in a fixed order on fixed outlines; the
topmost dialog is found (or not); a field's value never makes it into a line."""

from __future__ import annotations

import pytest

from openajar.core.locator import Locator
from openajar.node.locate import (
    Facts,
    Outline,
    blocking,
    candidates,
    explain,
    facts_from_outline,
)

# A page as Playwright's AI snapshot reads it: a ref on every node, boxes left out.
PAGE = """\
- banner [ref=e1]:
  - link "Home" [ref=e2] [cursor=pointer]:
    - /url: /
- main [ref=e3]:
  - heading "Company page" [level=1] [ref=e4]
  - region "Create post" [ref=e5]:
    - textbox "Write something" [ref=e6]: my draft caption
    - button "Post as Acme Bakery" [ref=e7]
    - button "Publish" [ref=e8]
    - button "Cancel" [ref=e9]
  - article "Post by Ana" [ref=e10]:
    - button "Like" [ref=e11]
    - article "Comment by Bo" [ref=e12]:
      - button "Like" [ref=e13]
  - article "Post by Cy" [ref=e14]:
    - button "Like" [ref=e15]
  - textbox "Password" [ref=e16]: hunter2
- dialog "Cookies" [ref=e17]:
  - paragraph [ref=e18]: We use cookies.
  - button "Accept all" [ref=e19]
  - button "Close" [ref=e20]
"""


def L(**kw: object) -> Locator:
    return Locator.model_validate(kw)


CREATE = {"role": "region", "name": "Create post"}


@pytest.mark.parametrize(("loc", "status", "words"), [
    (L(role="button", name="Publish", within=CREATE), "found", ['found: button "Publish" [ref=e8]']),
    (L(role="button", name="Post", within={"role": "region", "name": "Composer"}), "anchor_not_found",
     ['the anchor region "Composer" stops it', 'none named "Composer": "Create post"']),
    (L(role="button", name="Like", within={"role": "article"}), "anchor_ambiguous",
     ["the anchor article matches 3 elements, so it is ambiguous"]),
    (L(role="link", name="Post", within=CREATE), "no_role", ['no link within region "Create post"']),
    (L(role="button", name="Post", within=CREATE), "no_name",
     ['3 buttons within region "Create post", none named "Post"', '"Post as Acme Bakery", "Publish", "Cancel"']),
    (L(role="heading", name="Company page", level=2), "no_attr", ['1 heading named "Company page"', "none with level 2"]),
    (L(role="button", name="Like"), "ambiguous", ["3 elements match", "ambiguous"]),
    (L(role="button", name="Like", nth=7), "nth_out_of_range", ["3 elements match", "no #7"]),
    (L(role="button", name="Like", within={"role": "article", "name": "Post by Ana"}), "found",
     ['found: button "Like" [ref=e11] within article "Post by Ana"']),
    (L(role="paragraph", within={"role": "article", "name": "Post by Ana"}), "no_role", ["no paragraph"]),
    (L(role="button", name="Like", within={"role": "article", "name": "Post by Ana"}, own=False), "ambiguous",
     ["2 elements match"]),
    (L(css=".publish"), "unknown", ["only the page itself can check"]),
])
def test_each_stage_has_its_explanation(loc: Locator, status: str, words: list[str]) -> None:
    expl = explain(loc, PAGE)
    assert expl.status == status, expl.text
    for word in words:
        assert word in expl.text
    assert expl.found is (status == "found")


def test_an_anchor_many_match_is_said_to_be_ambiguous_and_a_unique_locator_is_offered() -> None:
    """The scope is the one element `within` resolves to, in a run as here: an anchor of 21 headings stays
    ambiguous even when one of them holds the target. The explanation says so and offers what resolves."""
    page = "- main [ref=m]:\n" + "".join(f'  - heading "Book {i}" [level=3] [ref=h{i}]:\n    - link "Book {i}" [ref=l{i}]\n'
                                           for i in range(21))
    loc = L(role="link", name="Book 7", within={"role": "heading"})
    expl = explain(loc, page)
    assert expl.status == "anchor_ambiguous" and not expl.found
    assert "the anchor heading matches 21 elements, so it is ambiguous" in expl.text
    assert expl.offer is not None and expl.offer.within is None  # the link alone is unique on the page
    assert explain(expl.offer, page).status == "found" and expl.as_dict()["offer"] == {"role": "link", "name": "Book 7"}
    assert 'use link "Book 7"' in expl.text


def test_the_offer_names_the_holding_anchor_when_the_target_alone_repeats() -> None:
    page = ("- main [ref=m]:\n" + "".join(f'  - heading "Shelf {i}" [ref=h{i}]:\n    - link "{"Buy" if i == 4 else "Read"}" '
                                          f"[ref=l{i}]\n" for i in range(6))
            + '  - link "Buy" [ref=x]\n')
    expl = explain(L(role="link", name="Buy", within={"role": "heading"}), page)
    assert expl.offer == L(role="link", name="Buy", within={"role": "heading", "name": "Shelf 4"})
    unnamed = page.replace('heading "Shelf 4"', "heading")
    by_place = explain(L(role="link", name="Buy", within={"role": "heading"}), unnamed).offer
    assert by_place is not None and by_place.within is not None and by_place.within.nth is not None
    assert explain(by_place, unnamed).status == "found"  # the place is the last resort, and it resolves


def test_when_no_single_anchor_holds_it_the_offer_is_the_target_alone_or_by_its_place() -> None:
    """books.toscrape.com, live: no heading holds a link of exactly that name (the image's link outside it does),
    so the offer is the target with no anchor, by its place when it repeats."""
    expl = explain(L(role="button", name="Like", within={"role": "article"}), PAGE)  # three articles hold one each
    assert expl.status == "anchor_ambiguous" and expl.offer == L(role="button", name="Like", nth=0)
    assert "use button \"Like\" #0, which finds one element with no anchor" in expl.text
    page = ("- main [ref=m]:\n" + "".join(f'  - heading "Book {i}" [ref=h{i}]:\n    - link "Book {i}..." [ref=l{i}]\n'
                                          for i in range(3)) + '  - link "Book 1" [ref=img]\n')
    alone = explain(L(role="link", name="Book 1", within={"role": "heading"}), page)
    assert alone.offer == L(role="link", name="Book 1") and explain(alone.offer, page).status == "found"


def test_own_leaves_out_matches_in_a_nested_element_of_the_anchors_kind() -> None:
    loc = L(role="button", name="Like", within={"role": "article", "name": "Post by Ana"})
    only_nested = PAGE.replace('    - button "Like" [ref=e11]\n', "")
    expl = explain(loc, only_nested)
    assert expl.status == "nested_only" and "own: false" in expl.text


def test_an_ambiguous_locator_says_what_tells_its_matches_apart() -> None:
    loc = L(role="button", name="Like", within={"role": "main"}, own=False)
    facts = Facts(count=4, found=False, anchor=Facts(count=1, found=True),
                  samples=({"data-testid": "like-1"}, {"data-testid": "like-2"}, {"data-testid": "like-3"}))
    expl = explain(loc, PAGE, facts)
    assert expl.status == "ambiguous" and expl.refs == ("e11", "e13", "e15")
    assert 'attr data-testid="like-1" for the first' in expl.apart[1]
    assert expl.apart[-1].startswith("nth: 0 to")
    posts = explain(L(role="button", name="Like", within={"role": "article", "name": "Post by Ana"}, own=False), PAGE)
    assert posts.apart[0].startswith('within article "Comment by Bo"') or posts.apart[0].startswith("nth")


def test_the_driver_facts_decide_over_the_outline() -> None:
    """A page whose outline missed an element (hidden, cut) still answers with the driver's counts."""
    loc = L(role="button", name="Publish", within=CREATE)
    assert not explain(loc, PAGE, Facts(count=0, anchor=Facts(count=1, found=True), role_count=3,
                                        named_count=0)).found
    css = explain(L(css=".publish"), PAGE, Facts(count=1, found=True))
    assert css.status == "found" and css.count == 1


def test_facts_from_the_outline() -> None:
    outline = Outline.parse(PAGE)
    assert facts_from_outline(outline, L(role="button", name="Publish")) == Facts(count=1, found=True)
    facts = facts_from_outline(outline, L(role="button", name="Post", within=CREATE))
    assert (facts.count, facts.role_count, facts.named_count, facts.nested_count) == (0, 3, 0, 0)
    assert facts_from_outline(outline, L(role="button", attr={"name": "id", "equals": "x"})).known is False


def test_candidates_rank_by_role_name_anchor_and_nearness() -> None:
    loc = L(role="button", name="Post", within=CREATE)
    got = candidates(loc, PAGE)
    assert [c.ref for c in got[:3]] == ["e7", "e8", "e9"]
    assert got[0].text == 'button "Post as Acme Bakery" within region "Create post"'
    assert got[0].why == 'same role, name contains "Post", same anchor'
    assert got[1].why == "same role, same anchor"
    assert len(got) <= 8 and all(c.ref for c in got)
    assert candidates(loc, PAGE) == got  # the same outline, the same order


def test_candidates_without_an_anchor_still_rank_by_name() -> None:
    got = candidates(L(role="button", name="Accept"), PAGE)
    assert got[0].ref == "e19" and got[0].why.startswith('same role, name contains "Accept"')
    assert candidates(L(role="link", name="Start"), PAGE)[0].ref == "e2"  # same role, nothing better
    assert candidates(L(css=".x"), PAGE) == []


def test_candidates_are_at_most_eight() -> None:
    many = "\n".join(f'- button "Save {i}" [ref=e{i}]' for i in range(1, 40))
    assert len(candidates(L(role="button", name="Save"), many)) == 8


def test_blocking_finds_the_topmost_dialog_and_what_closes_it() -> None:
    found = blocking(PAGE)
    assert found is not None and found.text == 'dialog "Cookies"' and found.ref == "e17"
    assert found.close is not None and found.close.ref == "e20"  # Close beats Accept all
    assert found.as_dict() == {"text": 'dialog "Cookies"', "ref": "e17", "close": {
        "ref": "e20", "text": 'button "Close" within dialog "Cookies"', "why": "closes it, by its name"}}


def test_blocking_skips_the_dialogs_a_flow_expects_and_finds_none_on_a_plain_page() -> None:
    assert blocking(PAGE, skip=["Cookies"]) is None
    assert blocking('- main\n  - button "Go" [ref=e1]') is None
    two = PAGE + '- alertdialog "Session expired" [ref=e30]:\n  - button "Sign in" [ref=e31]\n'
    top = blocking(two)
    assert top is not None and top.text == 'alertdialog "Session expired"' and top.close is None


def test_a_fields_value_never_reaches_a_line() -> None:
    outline = Outline.parse(PAGE)
    lines = [outline.line(i) for i in range(len(outline.nodes))]
    assert not any("hunter2" in line or "my draft caption" in line for line in lines)
    assert "We use cookies." in "\n".join(lines)  # page text is kept


def test_a_control_without_a_ref_says_so() -> None:
    outline = Outline.parse('- region "Security" [ref=e1]:\n  - button "Show password"')
    assert outline.line(1) == ('button "Show password" (no ref: it has no visible box, so nothing can act on it) '
                               'within region "Security"')


def test_dev_outline_lines_parse() -> None:
    """The dev node's outline (attributes after the ref, text lines in quotes) reads the same."""
    dev = '- dialog "Create new post"\n  - text: "Hello"\n  - button "Share" [ref=e3] pressed=false'
    outline = Outline.parse(dev)
    assert [n.role for n in outline.nodes] == ["dialog", None, "button"]
    assert outline.line(2) == 'button "Share" [ref=e3] within dialog "Create new post"'
    assert outline.line(1) == 'text "Hello"'


def test_a_renamed_name_that_keeps_its_stem_ranks_above_a_neighbour_with_none():
    """Live finding (books.toscrape.com): `link "Poems"` for the renamed `link "Poetry"` ranked the category
    "Books" first, because "Poems" and "Poetry" scored as unrelated names. A shared stem counts now."""
    from openajar.core.locator import Locator
    from openajar.node.locate import candidates

    outline = ('- complementary [ref=e1]:\n  - list [ref=e2]:\n    - listitem [ref=e3]:\n'
               '      - link "Books" [ref=e4]\n    - listitem [ref=e5]:\n      - link "Travel" [ref=e6]\n'
               '    - listitem [ref=e7]:\n      - link "Poetry" [ref=e8]')
    top = candidates(Locator(role="link", name="Poems", within=Locator(role="complementary")), outline)[0]
    assert top.ref == "e8" and "starts like" in top.why


# ---------------------------------------------------------------- candidates for a css locator, and nearness

# www.saucedemo.com after a run put the backpack in the cart: its button is Remove now, its id remove-...
SHOP = """\
- main [ref=e1]:
  - generic [ref=e9]:
    - link "Sauce Labs Backpack" [ref=e2]
    - text: carry.allTheThings() with the sleek, streamlined Sly Pack
    - button "Remove" [ref=e3]
  - generic [ref=e10]:
    - link "Sauce Labs Bike Light" [ref=e4]
    - button "Add to cart" [ref=e5]
  - generic [ref=e11]:
    - link "Sauce Labs Bolt T-Shirt" [ref=e6]
    - button "Add to cart" [ref=e7]
  - textbox "Promo code" [ref=e8]
"""


def test_a_css_locator_gets_candidates_by_the_kind_of_element_and_what_its_css_names() -> None:
    """Live finding (sauce/cart on rescue/join): a step found by CSS alone had no candidate in its brief, so
    the rescuer had nothing to try. With no role and no name, what the CSS names and what the step acts on
    still rank the page's elements, with no model."""
    loc = L(css="#add-to-cart-sauce-labs-backpack")
    found = candidates(loc, SHOP, action="click")
    # the button in the item its css names, and that item's own link, whose name is what the css names
    assert {found[0].ref, found[1].ref} == {"e2", "e3"}, [c.as_dict() for c in found]
    assert 'beside "Sauce Labs Backpack", which its css names' in next(c.why for c in found if c.ref == "e3")
    assert {"e5", "e7"} <= {c.ref for c in found}  # named like its css: add to cart, on other items
    assert "e8" not in [c.ref for c in candidates(loc, SHOP, action="click")]  # a click is not meant for a box
    assert [c.ref for c in candidates(L(css="#promo"), SHOP, action="type")] == ["e8"]
    assert candidates(loc, SHOP) == candidates(loc, SHOP)  # pure and stable


# practicesoftwaretesting.com: the search button renamed from "Find" to "Search", no word shared
SEARCH = """\
- banner [ref=e1]:
  - button "Sign in" [ref=e2]
  - button "Language" [ref=e3]
- main [ref=e4]:
  - textbox "Search" [ref=e5]
  - button "X" [ref=e6]
  - button "Search" [ref=e7]
  - button "Filters" [ref=e8]
"""


def test_of_equal_candidates_the_one_beside_the_last_steps_element_comes_first() -> None:
    loc = L(role="button", name="Find")
    plain = [c.ref for c in candidates(loc, SEARCH)]
    assert plain[0] == "e2"  # page order alone: the first button of the page
    near = candidates(loc, SEARCH, near=Outline.parse(SEARCH).by_ref("e5").index)  # the box it typed into
    assert near[0].ref == "e7" and "next to the last step's element" in near[0].why  # not the box's own X
