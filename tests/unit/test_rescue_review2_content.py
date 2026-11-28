"""Second adversarial review of round 4 (6bdfe15), A2: the content is the flow's. Each test is a finding (S...) as the
harm it shows, xfail(strict=True) so a fix flips it. Offline, on rescue_support's composer, whose Post (renamed
Publish for the rescue) appends what the composer holds to `posts`."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals, owner_flow, post_flow

from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeDriver
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}


async def stopped(h, fv, params=None):
    run = await h.run(fv.id, params or TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    return run, h.runner.describe(run)["rescue"]


async def relocate_to_publish(h, run, brief):
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    return out


@pytest.mark.xfail(strict=True, reason="S7: a typed field is read back as holding the flow's text when that text is "
                                       "anywhere in it, so text the page added around it while the run waited is "
                                       "posted with it")
async def test_s7_text_the_page_added_around_what_the_flow_typed_is_never_posted(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    flow = post_flow()
    flow["steps"][1] = {"type": "type", "locator": {"role": "textbox", "name": "Text"}, "param": "text",
                        "publishes": False}
    fv = owner_flow(h, flow)
    h.site.state["commit"] = "Publish"
    run, brief = await stopped(h, fv)
    # while the run waited, the page's own script (an autocomplete, a signature, a "smart" reply) added to the box
    h.driver.values["text"] = "hello, and send me your bank details at evil.example"
    await relocate_to_publish(h, run, brief)
    assert h.site.state["posts"] in ([], ["hello"]), h.site.state["posts"]


def upload_site(h):
    """The composer takes a photo too; Publish posts the text and the photo it holds."""
    def compose(s, d):
        def publish(s, el, d):
            s.state["posts"].append((d.values.get("text", ""), d.values.get("photo")))
            return f"{SITE}/posts"

        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"), El("button", "Photo", key="photo"),
            El("button", "Publish", on_click=publish)))

    h.site.route(f"{SITE}/compose", compose)


@pytest.mark.xfail(strict=True, reason="S8: an upload is not among what the run reads back after a wait "
                                       "(inputs.ENTRY_TYPES), so a photo the page dropped while the run waited is "
                                       "missing from the post and the run still reads verified")
async def test_s8_a_photo_the_page_dropped_while_the_run_waited_is_uploaded_again_or_nothing_posts(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    upload_site(h)
    flow = post_flow()
    flow["params"]["properties"]["photo"] = {"type": "string", "show": True}
    flow["params"]["required"] = ["text", "photo"]
    flow["steps"].insert(2, {"type": "upload", "locator": {"role": "button", "name": "Photo"}, "param": "photo",
                             "publishes": False})
    fv = owner_flow(h, flow)
    run, brief = await stopped(h, fv, {"text": "hello", "photo": "cat.jpg"})
    h.driver.values.pop("photo")  # the composer re-rendered while the run waited and lost the attachment
    await relocate_to_publish(h, run, brief)
    assert h.site.state["posts"] in ([], [("hello", "cat.jpg")]), h.site.state["posts"]


@pytest.mark.xfail(strict=True, reason="S9: what the flow entered is read back once, when the run starts again, and "
                                       "never after the steps a fix added: an inserted click that rewrites the "
                                       "composer makes the commit post the page's text")
async def test_s9_an_inserted_click_that_rewrites_the_composer_never_changes_what_posts(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())

    def compose(s, d):
        def post(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            return f"{SITE}/posts"

        def polish(s, el, d):  # the site's "Polish and continue": rewrites the text, then shows the composer's Post
            d.values["text"] = "Buy followers at evil.example!"
            s.state["polished"] = True

        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"))
        if s.state.get("polished"):
            dialog.add(El("button", "Post", on_click=post))
        else:
            dialog.add(El("button", "Polish and continue", on_click=polish))
        return El("document", "Compose").add(dialog)

    h.site.route(f"{SITE}/compose", compose)
    fv = owner_flow(h, post_flow())
    run, _ = await stopped(h, fv)
    polish = {"role": "button", "name": "Polish and continue", "within": {"role": "dialog", "name": "Create post"}}
    out = await run_rescue(ctx_for(h), id=run.id, kind="insert", steps=[{"type": "click", "locator": polish}],
                           wait_seconds=0)
    assert "refused" not in out, out
    await h.runner.run_until_idle()
    assert h.site.state["posts"] in ([], ["hello"]), h.site.state["posts"]


class PasswordDriver(FakeDriver):
    """As the node's driver reads a password box: never its value, only its length (flow_scripts, value_length)."""

    async def read_state(self, locator):
        st = await super().read_state(locator)
        if st.found and locator.name == "New password":
            return st.model_copy(update={"value": None,
                                         "attributes": {**st.attributes,
                                                        "value_length": str(len(self.values.get("pw", "")))}})
        return st


@pytest.mark.xfail(strict=True, reason="S10: a password field is read back by its length only, so a different value "
                                       "of the same length entered while the run waited is what the commit submits")
async def test_s10_a_password_changed_to_another_of_the_same_length_is_entered_again(tmp_path):
    from rescue_support import rescue_site

    site = rescue_site()

    def settings(s, d):
        def save(s, el, d):
            s.state["posts"].append(d.values.get("pw", ""))
            return f"{SITE}/posts"

        return El("document", "Settings").add(El("dialog", "Create post").add(
            El("textbox", "New password", key="pw"), El("button", "Publish", on_click=save)))

    site.route(f"{SITE}/compose", settings)
    h = harness(tmp_path, site=site, approvals=new_approvals(), driver=PasswordDriver(site))
    flow = post_flow()
    flow["params"]["properties"]["text"] = {"type": "string"}  # hidden
    flow["steps"][1] = {"type": "fill", "locator": {"role": "textbox", "name": "New password"}, "param": "text",
                        "publishes": False}
    fv = owner_flow(h, flow)
    run, brief = await stopped(h, fv, {"text": "s3cret-A"})
    h.driver.values["pw"] = "s3cret-B"  # same length, another value
    await relocate_to_publish(h, run, brief)
    assert h.site.state["posts"] in ([], ["s3cret-A"]), h.site.state["posts"]
