"""The live suite's sites and flows, as data.

Rules (tests/live/README.md): only public pages read only, or sites published for practising
automation with the demo logins they print on their own pages. Nothing is posted, bought or sent to
a real person. A handful of pages per site per run, with a pause between page loads.

Each site says what it gives and which of the plan's scenarios
(docs/design/rescue.md, section 9) it serves. Each flow is recorded through the node's recorder
(`how="record"`: the agent finds each element with browser_find, acts on it with browser_act, and
flow_record_stop writes the steps) or written by hand (`how="yaml"`). Drift is made the three ways
the plan names: a copy saved with yesterday's name for one step (`Drift.stale`), the same flow with
its popup handler taken out (`Drift.popup`), and pages that really change between loads (`varies`).

Sites that were checked and dropped stay in DROPPED with the reason, so a later run does not add
them back by accident.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Kind = Literal["practice", "reading", "public", "consent", "dev"]
Fix = Literal["relocate", "dismiss"]


@dataclass(frozen=True)
class Site:
    id: str
    kind: Kind
    base: str
    domains: tuple[str, ...]
    gives: str
    scenarios: tuple[int, ...]  # docs/design/rescue.md section 9
    delay_s: float = 3.0         # the pause after every page load on this site (its own pace)

    @property
    def lane(self) -> str:
        return f"live/{self.id}"


@dataclass(frozen=True)
class Act:
    """One action an agent records: find the element by role and name, then act on it by ref. A name
    with `|` takes the first element named any of them (labels that change on every load)."""
    role: str
    name: str
    action: str = "click"
    text: str | None = None


@dataclass(frozen=True)
class Drift:
    """How the flow is broken on purpose. `stale`: step `step`'s locator gets yesterday's `name`.
    `popup`: the flow's popup handler (its first branch step) is taken out, so the popup the page
    really shows stands in the way. `fix` is the kind of fix the scripted rescuer should send, and
    `ops` the patch operations the repair must hold."""
    kind: Literal["stale", "popup"]
    fix: Fix
    ops: tuple[str, ...]
    step: int = 1
    name: str | None = None
    of: str | None = None   # recorded flows: the step is the first whose locator has this name (the recorder
                            # may add steps of its own, so an index is not known before it records)


@dataclass(frozen=True)
class LiveFlow:
    site: str
    name: str
    title: str
    how: Literal["record", "yaml"]
    start: str
    record: tuple[Act, ...] = ()             # how == "record"
    steps: tuple[dict[str, Any], ...] = ()   # how == "yaml": the steps after the first navigate to `start`
    readbacks: tuple[dict[str, Any], ...] = ()  # added after the recorded steps (the recorder writes none)
    params: dict[str, str] = field(default_factory=dict)  # demo values the site prints, given at run time
    secret_params: tuple[str, ...] = ()      # params that must never show in a brief or a recording
    drift: Drift | None = None
    varies: str | None = None   # the page changes between loads: a plain run may fail, and that is the result
    known: str | None = None    # a finding: why today's engine is expected to fail this flow (xfail)
    repair_known: str | None = None  # a finding: why its repair's offline case is expected to fail (xfail)

    @property
    def id(self) -> str:
        return f"live.{self.site}.{self.name}"

    @property
    def lane(self) -> str:
        return f"live/{self.site}"


def loc(role: str, name: str | None = None, **more: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"role": role}
    if name is not None:
        out["name"] = name
    out.update(more)
    return out


def click(locator: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"type": "click", "locator": locator, **more}


def readback(locator: dict[str, Any] | None = None, **condition: Any) -> dict[str, Any]:
    step: dict[str, Any] = {"type": "readback", "condition": condition or {"kind": "exists"}}
    if locator is not None:
        step["locator"] = locator
    return step


def url_is(contains: str) -> dict[str, Any]:
    return {"type": "readback", "condition": {"kind": "url", "contains": contains}}


def if_there(locator: dict[str, Any], *then: dict[str, Any]) -> dict[str, Any]:
    """A branch that handles a popup that shows sometimes: today's way, with no model."""
    return {"type": "branch", "if": {"locator": locator, "condition": {"kind": "exists"}}, "then": list(then)}


STALE = ("add_alternate",)      # what a relocate with keep_old becomes
POPUP = ("add_interruption",)   # what a dismiss becomes

SITES: tuple[Site, ...] = (
    Site("books", "reading", "https://books.toscrape.com/", ("books.toscrape.com",),
         "a catalogue of 1,000 books with categories, paging and product pages",
         (3, 6)),
    Site("quotes", "reading", "https://quotes.toscrape.com/", ("quotes.toscrape.com",),
         "quotes with tags, paging, a login that takes any name, a delayed JavaScript variant",
         (3, 11)),
    Site("internet", "practice", "https://the-internet.herokuapp.com/", ("the-internet.herokuapp.com",),
         "an entry ad that shows once per session, buttons whose labels change on every load, "
         "a delayed element, a login with the demo account the page prints",
         (1, 2, 3, 11)),
    Site("playground", "practice", "http://uitestingplayground.com/", ("uitestingplayground.com",),
         "dynamic ids, a client side delay, a button covered by another layer, a button that renames itself",
         (3,)),
    Site("demoqa", "practice", "https://demoqa.com/", ("demoqa.com",),
         "a form that answers on the page, modal dialogs, ads that can cover controls",
         (1, 3)),
    Site("sauce", "practice", "https://www.saucedemo.com/", ("www.saucedemo.com", "saucedemo.com"),
         "a whole shop with a login: the page prints standard_user and secret_sauce",
         (3, 11)),
    Site("pst", "practice", "https://practicesoftwaretesting.com/",
         ("practicesoftwaretesting.com", "api.practicesoftwaretesting.com"),
         "an Angular tool shop: search, category filters, product pages",
         (3,)),
    Site("wiki", "public", "https://en.wikipedia.org/", ("en.wikipedia.org",),
         "a long real article and the site search", (3,)),
    Site("hn", "public", "https://news.ycombinator.com/", ("news.ycombinator.com",),
         "a table layout from 2007 with links and no landmarks",
         (3,), delay_s=30.0),
    Site("mdn", "public", "https://developer.mozilla.org/", ("developer.mozilla.org",),
         "a long reference page, a search dialog built from web components",
         (3,)),
    Site("consentmanager", "consent", "https://www.consentmanager.net/", ("www.consentmanager.net", "consentmanager.net"),
         "a real consent dialog (the vendor's own, aria-modal, Reject all) on every new visit",
         (1, 2)),
    Site("onetrust", "consent", "https://www.onetrust.com/", ("www.onetrust.com", "onetrust.com"),
         "a real consent dialog (the vendor's own) with Accept only necessary",
         (1, 2)),
    # news sites the owner sends a browser to, as a person would go (added 2026-11-29); one page load or two per run
    Site("bbc", "public", "https://www.bbc.com/", ("www.bbc.com", "bbc.com"),
         "a long front page of 1,300 outline lines and a cookie prompt at its foot (Yes, I agree; a settings link)",
         (3,), delay_s=5.0),
    Site("lrt", "public", "https://www.lrt.lt/", ("www.lrt.lt", "lrt.lt"),
         "Lithuania's public broadcaster: a front page in Lithuanian, section names with diacritics (Kultūra)",
         (3,), delay_s=5.0),
    Site("spiegel", "consent", "https://www.spiegel.de/", ("www.spiegel.de", "spiegel.de"),
         "a pay-or-consent wall in a frame over the page: Consent and continue, or Subscribe now, nothing else",
         (1, 2), delay_s=5.0),
    Site("lemonde", "public", "https://www.lemonde.fr/", ("www.lemonde.fr", "lemonde.fr"),
         "a front page in French with its sections (International, Planète, Politique)",
         (3,), delay_s=5.0),
    Site("cookieyes", "consent", "https://www.cookieyes.com/", ("www.cookieyes.com", "cookieyes.com"),
         "the consent vendor's own banner, a region with Customise, Reject All and Accept All, over its marketing page",
         (1, 3), delay_s=5.0),
)

# Checked and left out for what the page does (a 403, a page that never loads, a prompt that covers nothing).
DROPPED: dict[str, str] = {
    "www.theguardian.com": "answers 403 to a plain request",
    "www.cookiebot.com": "answers 403 to a plain request",
    "www.usercentrics.com": "answers 403 to a plain request",
    "www.osano.com": "its banner is an animation in the page, not a real consent dialog",
    "www.uitestingplayground.com": "https does not answer; the plain http host is used",
    # checked 2026-11-28 (rescue/round2)
    "www.didomi.io": "its pages never reached DOMContentLoaded in Camoufox within 45 s in two runs, though a plain "
                     "request answers at once; consentmanager.net serves the same scenario",
    "termly.io": "its consent prompt is a region at the foot of the page that covers nothing, so a flow never breaks",
}

FLOWS: tuple[LiveFlow, ...] = (
    # ---- books.toscrape.com
    # the recorder writes a link that only went somewhere as a visit (flows/universal), so a renamed link is a
    # hand-written click here (2026-11-29); the recorded rows are the ones whose element does something on the page
    LiveFlow("books", "poetry", "Open the Poetry category", "yaml", "https://books.toscrape.com/",
             steps=(click(loc("link", "Poetry")), readback(loc("heading", "Poetry"))),
             drift=Drift("stale", "relocate", STALE, step=1, name="Poems")),
    LiveFlow("books", "next-page", "Go to the second page of the catalogue", "yaml", "https://books.toscrape.com/",
             steps=(click(loc("link", "next")), url_is("page-2.html")),
             drift=Drift("stale", "relocate", STALE, step=1, name="Next page")),
    LiveFlow("books", "product", "Open a book's page", "yaml", "https://books.toscrape.com/",
             steps=(click(loc("link", "A Light in the Attic", nth=0)),
                    readback(loc("heading", "A Light in the Attic", level=1))),
             drift=Drift("stale", "relocate", STALE, step=1, name="A Light In The Attic")),
    # ---- quotes.toscrape.com
    LiveFlow("quotes", "tag", "Open the quotes tagged love", "yaml", "https://quotes.toscrape.com/",
             steps=(click(loc("link", "love", nth=0)), url_is("/tag/love")),
             drift=Drift("stale", "relocate", STALE, step=1, name="Love")),
    LiveFlow("quotes", "login", "Log in with any name and password (the site takes any)", "yaml",
             "https://quotes.toscrape.com/login",
             # the password box has no accessible name, and the username box is named "Username Password", so a
             # literal typed into it reads as a password in a flow file (flowfiles.secret_problems): the user name
             # is a param shown in the clear, as a login flow takes it, and the password a hidden one
             steps=({"type": "type", "locator": loc("textbox", "Username Password"), "param": "username"},
                    {"type": "type", "locator": {"css": "#password"}, "param": "password"},
                    click(loc("button", "Login")), readback(loc("link", "Logout"))),
             params={"username": "live-suite", "password": "any-password"}, secret_params=("password",),
             drift=Drift("stale", "relocate", STALE, step=3, name="Sign in")),
    LiveFlow("quotes", "delayed", "Wait for the delayed quotes", "yaml", "https://quotes.toscrape.com/js-delayed/",
             steps=({"type": "wait_for", "locator": loc("link", "change"), "timeout_ms": 20000},
                    readback(loc("link", "Next", match="contains"))),
             drift=Drift("stale", "relocate", STALE, step=1, name="changes")),
    # ---- the-internet.herokuapp.com
    LiveFlow("internet", "login", "Log in with the demo account the page prints", "yaml",
             "https://the-internet.herokuapp.com/login",
             steps=({"type": "type", "locator": loc("textbox", "Username"), "text": "tomsmith"},
                    {"type": "type", "locator": loc("textbox", "Password"), "param": "password"},
                    click(loc("button", "Login", match="contains")), url_is("/secure")),
             params={"password": "SuperSecretPassword!"}, secret_params=("password",),
             drift=Drift("stale", "relocate", STALE, step=3, name="Sign in")),
    LiveFlow("internet", "entry-ad", "Close the entry ad when it shows, then use the page", "yaml",
             "https://the-internet.herokuapp.com/entry_ad",
             steps=({"type": "pause", "min_ms": 1500, "max_ms": 2000},
                    if_there({"css": ".modal-footer p"}, click({"css": ".modal-footer p"})),
                    click(loc("link", "click here")), readback(loc("heading", "Entry Ad"))),
             drift=Drift("popup", "dismiss", POPUP)),
    LiveFlow("internet", "dynamic", "Start the loader and wait for its text", "yaml",
             "https://the-internet.herokuapp.com/dynamic_loading/2",
             steps=(click(loc("button", "Start")),
                    {"type": "wait_for", "locator": loc("heading", "Hello World!"), "timeout_ms": 20000},
                    readback(loc("heading", "Hello World!"))),
             drift=Drift("stale", "relocate", STALE, step=1, name="Begin")),
    LiveFlow("internet", "challenging", "Press the first of three buttons whose labels change on every load",
             "record", "https://the-internet.herokuapp.com/challenging_dom",
             record=(Act("link", "foo|bar|baz|qux"),), readbacks=(readback(loc("heading", "Challenging DOM")),),
             varies="the three buttons get new labels (foo, bar, baz, qux) on every load",
             drift=Drift("stale", "relocate", STALE, name="quux", of="foo|bar|baz|qux")),
    LiveFlow("internet", "add-remove", "Add an element and see its Delete button", "yaml",
             "https://the-internet.herokuapp.com/add_remove_elements/",
             steps=(click(loc("button", "Add Element")), readback(loc("button", "Delete"))),
             drift=Drift("stale", "relocate", STALE, step=1, name="Add")),
    # ---- uitestingplayground.com
    LiveFlow("playground", "dynamic-id", "Press the button whose id changes on every load", "record",
             "http://uitestingplayground.com/dynamicid",
             record=(Act("button", "Button with Dynamic ID"),), readbacks=(readback(loc("heading", "Dynamic ID")),),
             drift=Drift("stale", "relocate", STALE, name="Button with Static ID", of="Button with Dynamic ID")),
    LiveFlow("playground", "client-delay", "Wait for data a script computes for 15 seconds", "yaml",
             "http://uitestingplayground.com/clientdelay",
             steps=(click(loc("button", "Button Triggering Client Side Logic")),
                    {"type": "wait_for", "locator": {"css": ".bg-success"}, "timeout_ms": 30000},
                    readback({"css": ".bg-success"}, kind="text", contains="Data calculated")),
             drift=Drift("stale", "relocate", STALE, step=1, name="Button Triggering Server Side Logic")),
    LiveFlow("playground", "text-input", "Rename a button by typing its new name", "yaml",
             "http://uitestingplayground.com/textinput",
             steps=({"type": "type", "locator": loc("textbox", "Set New Button Name"), "text": "Live suite"},
                    click(loc("button", "Button That Should Change it's Name on Button Click")),
                    readback(loc("button", "Live suite"))),
             drift=Drift("stale", "relocate", STALE, step=2, name="Button That Changes Its Name")),
    # ---- demoqa.com
    LiveFlow("demoqa", "text-box", "Fill the practice form; it answers on the page", "yaml",
             "https://demoqa.com/text-box",
             steps=({"type": "type", "locator": loc("textbox", "Full Name"), "text": "Live Suite"},
                    {"type": "type", "locator": loc("textbox", "name@example.com"), "text": "live@example.com"},
                    click(loc("button", "Submit")),
                    readback({"css": "#output #name"}, kind="text", contains="Live Suite")),
             drift=Drift("stale", "relocate", STALE, step=3, name="Send")),
    LiveFlow("demoqa", "modal", "Open the small modal and close it", "yaml", "https://demoqa.com/modal-dialogs",
             steps=(click(loc("button", "Small modal")), readback(loc("dialog")),
                    click({"css": "#closeSmallModal"}), readback(loc("dialog"), kind="absent")),
             drift=Drift("stale", "relocate", STALE, step=1, name="Small dialog")),
    # ---- saucedemo.com
    # The recorder drops what is typed into a password field and saves nothing (by design: logins come
    # from the vault), so the login flows are written by hand with the password as a hidden param.
    LiveFlow("sauce", "login", "Log in with the demo account the page prints", "yaml", "https://www.saucedemo.com/",
             steps=({"type": "type", "locator": loc("textbox", "Username"), "text": "standard_user"},
                    {"type": "type", "locator": loc("textbox", "Password"), "param": "password"},
                    click(loc("button", "Login")), url_is("/inventory.html")),
             params={"password": "secret_sauce"}, secret_params=("password",),
             drift=Drift("stale", "relocate", STALE, step=3, name="Log in")),
    LiveFlow("sauce", "cart", "Log in and put the backpack in the cart (nothing is bought)", "yaml",
             "https://www.saucedemo.com/",
             steps=({"type": "type", "locator": loc("textbox", "Username"), "text": "standard_user"},
                    {"type": "type", "locator": loc("textbox", "Password"), "param": "password"},
                    click(loc("button", "Login")), url_is("/inventory.html"),
                    # the lane keeps the site's cart between runs, so an earlier run's backpack is taken out first
                    # (on rescue/join its Add button read Remove, and the step after the rescued one broke)
                    if_there({"css": "#remove-sauce-labs-backpack"}, click({"css": "#remove-sauce-labs-backpack"})),
                    click({"css": "#add-to-cart-sauce-labs-backpack"}),
                    readback({"css": ".shopping_cart_badge"}, kind="text", equals="1")),
             params={"password": "secret_sauce"}, secret_params=("password",),
             drift=Drift("stale", "relocate", STALE, step=3, name="Sign in")),
    # ---- practicesoftwaretesting.com (read only: no login, no checkout)
    LiveFlow("pst", "search", "Search the shop", "yaml", "https://practicesoftwaretesting.com/",
             steps=({"type": "wait_for", "locator": loc("textbox", "Search"), "timeout_ms": 20000},
                    {"type": "type", "locator": loc("textbox", "Search"), "text": "pliers"},
                    click(loc("button", "Search")),
                    readback(loc("heading", "Searched for: pliers", match="contains"))),
             drift=Drift("stale", "relocate", STALE, step=3, name="Find")),
    LiveFlow("pst", "category", "Filter the shop by a category", "record", "https://practicesoftwaretesting.com/",
             record=(Act("checkbox", "Hand Tools"),), readbacks=(readback(loc("checkbox", "Hand Tools"),
                                                                          kind="attribute", name="checked", equals="true"),),
             drift=Drift("stale", "relocate", STALE, name="Hand tools", of="Hand Tools")),
    # ---- en.wikipedia.org
    LiveFlow("wiki", "search", "Search Wikipedia", "yaml", "https://en.wikipedia.org/wiki/Web_browser",
             steps=({"type": "type", "locator": loc("searchbox", "Search Wikipedia"), "text": "Firefox"},
                    # once it holds text the searchbox is a combobox "Search Wikipedia" [expanded]: press Enter where
                    # the typing left the focus
                    {"type": "press", "key": "Enter"},
                    readback(loc("heading", "Firefox", level=1))),
             drift=Drift("stale", "relocate", STALE, step=1, name="Search")),
    # ---- news.ycombinator.com
    LiveFlow("hn", "new", "Open the newest stories", "yaml", "https://news.ycombinator.com/",
             steps=(click(loc("link", "new", nth=0)), url_is("newest")),
             drift=Drift("stale", "relocate", STALE, step=1, name="newest")),
    # ---- developer.mozilla.org
    LiveFlow("mdn", "search", "Open the site search", "yaml",
             "https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/dialog",
             steps=(click(loc("button", "Search the site")), readback(loc("combobox", "Search", within=loc("dialog")))),
             drift=Drift("stale", "relocate", STALE, step=1, name="Search")),
    # ---- consent dialogs, the vendors' own
    LiveFlow("consentmanager", "consent", "Reject the consent dialog when it shows, then open a page", "yaml",
             "https://www.consentmanager.net/",
             steps=({"type": "pause", "min_ms": 2500, "max_ms": 3000},
                    if_there(loc("dialog", "Consent to Cookies", match="contains"),
                             click(loc("button", "Reject all",
                                       within=loc("dialog", "Consent to Cookies", match="contains")))),
                    click(loc("link", "See all solutions", nth=0)),
                    url_is("/features")),
             drift=Drift("popup", "dismiss", POPUP),
             repair_known="open (rescue/round2 at 36bef05): the repair's offline case fails at step 2, `link \"See all "
                          "solutions\" #0` 0 matches after the interruption presses the dialog's button: the "
                          "recording's page after the dismiss does not hold the page under the aria-modal dialog. "
                          "Keeping the page the run met after the fix, reading it again while the dialog shows, and "
                          "dropping the fix check's page when the run made the press did not settle it live"),
    LiveFlow("onetrust", "consent", "Accept only necessary cookies when asked, then open a page", "yaml",
             "https://www.onetrust.com/",
             steps=({"type": "pause", "min_ms": 2500, "max_ms": 3000},
                    if_there(loc("button", "Accept only necessary"), click(loc("button", "Accept only necessary"))),
                    click(loc("link", "Cookie Notice", match="contains", nth=0)),
                    url_is("cookie-policy")),
             drift=Drift("popup", "dismiss", POPUP)),
    # ---- news sites (2026-11-29): read only, one section opened per run, at the site's own pace
    LiveFlow("bbc", "news", "Open the News section from the front page", "yaml", "https://www.bbc.com/",
             steps=(click(loc("link", "News", nth=0)), url_is("/news")),
             drift=Drift("stale", "relocate", STALE, step=1, name="BBC News Today")),
    LiveFlow("lrt", "culture", "Open the culture news (Kultūra)", "yaml", "https://www.lrt.lt/",
             steps=(click(loc("link", "Kultūra", nth=0)), url_is("/naujienos/kultura")),
             drift=Drift("stale", "relocate", STALE, step=1, name="Kultura")),
    LiveFlow("lemonde", "international", "Open the International section", "yaml", "https://www.lemonde.fr/",
             steps=(click(loc("link", "International", nth=0)), url_is("/international")),
             drift=Drift("stale", "relocate", STALE, step=1, name="Rubrique International")),
    LiveFlow("spiegel", "consent", "Consent when asked (the owner's choice), then open the Ausland section", "yaml",
             "https://www.spiegel.de/",
             steps=({"type": "pause", "min_ms": 2500, "max_ms": 3000},
                    if_there(loc("button", "Consent and continue"), click(loc("button", "Consent and continue"))),
                    click(loc("link", "Ausland", nth=0)),
                    url_is("/ausland")),
             drift=Drift("popup", "dismiss", POPUP)),
    LiveFlow("cookieyes", "pricing", "Open the pricing page while the consent banner shows", "yaml",
             "https://www.cookieyes.com/",
             steps=({"type": "pause", "min_ms": 2500, "max_ms": 3000}, click(loc("link", "Pricing", nth=0)),
                    url_is("/pricing")),
             drift=Drift("stale", "relocate", STALE, step=2, name="Pricing plans")),
)

# The dev node's fake web (openajar dev up): the same harness, end to end, with no network and no browser.
DEV_SITE = Site("social", "dev", "https://social.example/", ("social.example",),
                "the dev node's fake social site", (3,), delay_s=0.0)
DEV_FLOWS: tuple[LiveFlow, ...] = (
    LiveFlow("social", "compose", "Open the composer", "yaml", "https://social.example/",
             steps=(click(loc("button", "New post"), timeout_ms=1500), readback(loc("dialog", "Create new post"))),
             drift=Drift("stale", "relocate", STALE, step=1, name="Create post")),
)


def site(site_id: str) -> Site:
    for s in (*SITES, DEV_SITE):
        if s.id == site_id:
            return s
    raise KeyError(site_id)


def flows_of(site_id: str, flows: tuple[LiveFlow, ...] = FLOWS) -> list[LiveFlow]:
    return [f for f in flows if f.site == site_id]
