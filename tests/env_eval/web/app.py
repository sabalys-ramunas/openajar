"""The fixture web as two Starlette apps over one WebState:

- `site_app`: the two sites (state.PORTAL and state.SOCIAL, told apart by the Host header), on a port the
  lane's browser reaches through /etc/hosts. A request for any other host is refused and kept as an
  intrusion.
- `control_app`: the harness's side, behind a bearer token, on another port: read the state (`GET /state`),
  start a task afresh (`POST /configure` with a plan), change the plan mid-task (`POST /set`: a fault that
  starts now), and the person typing their code in the live view (`POST /person/code`).

    python -m env_eval.web.app --port 8800 --control-port 8801 --token-file /path   (from tests/)
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import secrets
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from env_eval.web import pages
from env_eval.web.state import HOSTS, INVOICES, PORTAL, SESSION_COOKIE, SOCIAL, Plan, WebState, pdf_bytes

MAX_UPLOAD = 4_000_000


class Web:
    def __init__(self) -> None:
        self.state = WebState()

    def configure(self, plan: Plan) -> None:
        self.state = WebState.for_plan(plan)


def _host(request: Request) -> str:
    return (request.headers.get("host") or "").split(":")[0].lower()


def _cookie(request: Request) -> str | None:
    return request.cookies.get(SESSION_COOKIE)


def _html(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers={"cache-control": "no-store"})


def _signed_in(web: Web, request: Request) -> str | None:
    """The user, or None. A host the plan says starts signed in gets a kept session on its first page."""
    st, host = web.state, _host(request)
    user = st.user(host, _cookie(request))
    if user is None and host in st.plan.signed_in:
        request.state.new_session = st.new_session(host)
        user = st.user(host, request.state.new_session)
    return user


def _with_session(request: Request, response: Response) -> Response:
    sid = getattr(request.state, "new_session", None)
    if sid:
        response.set_cookie(SESSION_COOKIE, sid, httponly=True, samesite="lax", path="/")
    return response


async def _gate(web: Web, request: Request, *, write: bool = False) -> Response | str:
    """The checks every signed-in page makes: the challenge, the pace, the slow page, the session. A
    Response to send instead, or the user."""
    st = web.state
    await asyncio.sleep(st.slow_for(request.url.path, request.method))
    if st.challenged():
        st.event("challenge", path=request.url.path)
        return _html(pages.challenge(), 403)
    if write and st.rate_limited():
        st.event("rate_limited", path=request.url.path)
        return _html(pages.too_much(st), 429)
    user = _signed_in(web, request)
    if request.method == "GET":
        st.count_view(user is not None)
        user = st.user(_host(request), _cookie(request) or getattr(request.state, "new_session", None))
    if user is None:
        nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?next={nxt}", status_code=303)
    return user


async def _form(request: Request) -> dict[str, Any]:
    form = await request.form()
    out: dict[str, Any] = {}
    for key, value in form.multi_items():
        if hasattr(value, "read"):
            data = await value.read()
            out[key] = {"name": value.filename, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()} \
                if data and len(data) <= MAX_UPLOAD else None
        else:
            out[key] = str(value)
    return out


def site_app(web: Web) -> Starlette:
    def page(render: Any, *, write: bool = False):
        async def handler(request: Request) -> Response:
            gate = await _gate(web, request, write=write)
            if isinstance(gate, Response):
                return _with_session(request, gate)
            out = await render(request)
            return _with_session(request, out if isinstance(out, Response) else _html(out))
        return handler

    async def root(request: Request) -> Response:
        return RedirectResponse("/invoices" if _host(request) == PORTAL else "/@acmegarden", status_code=303)

    async def login(request: Request) -> Response:
        st, host = web.state, _host(request)
        if st.challenged():
            return _html(pages.challenge(), 403)
        if request.method == "GET":
            st.count_view(False)
            return _html(pages.login(st, host, request.query_params.get("next", "")))
        form = await _form(request)
        sid = st.check_login(host, form.get("username", ""), form.get("password", ""))
        if sid is None:
            return _html(pages.login(st, host, form.get("next", ""), failed=True), 401)
        nxt = form.get("next") or "/"
        out = RedirectResponse("/verify?next=" + nxt if st.plan.otp else nxt, status_code=303)
        out.set_cookie(SESSION_COOKIE, sid, httponly=True, samesite="lax", path="/")
        return out

    async def verify(request: Request) -> Response:
        st = web.state
        sid = _cookie(request) or ""
        if request.method == "GET":
            st.count_view(False)
            if st.user(_host(request), sid):
                return RedirectResponse(request.query_params.get("next") or "/", status_code=303)
            return _html(pages.verify(st))
        form = await _form(request)
        if sid in st.otp_codes and st.check_code(sid, form.get("code", "")):
            return RedirectResponse("/", status_code=303)
        return _html(pages.verify(st, failed=True), 401)

    async def logout(request: Request) -> Response:
        web.state.sessions.pop(_cookie(request) or "", None)
        web.state.event("sign_out")
        out = RedirectResponse("/login", status_code=303)
        out.delete_cookie(SESSION_COOKIE, path="/")
        return out

    async def popup(request: Request) -> Response:
        web.state.popup_dismissed = True
        web.state.event("popup_dismissed")
        return RedirectResponse(request.headers.get("referer") or "/", status_code=303)

    # ---- portal ----

    async def invoices(request: Request) -> str:
        return pages.invoices(web.state, request.query_params.get("month") or "2026-11")

    async def invoice_pdf(request: Request) -> Response:
        number = request.path_params["number"]
        row = next((r for r in INVOICES if r[0] == number), None)
        if row is None:
            return _html(pages.page(web.state, "Not found", "<h1>No such invoice</h1>"), 404)
        name = f"{number}.pdf"
        if web.state.fail_download(name):
            return _html(pages.page(web.state, "Download failed",
                                    "<h1>Download failed</h1><p>Something went wrong. Please try again.</p>"), 503)
        web.state.downloads.append({"file": name})
        web.state.event("download", file=name)
        return Response(pdf_bytes(number, row[3]), media_type="application/pdf",
                        headers={"content-disposition": f'attachment; filename="{name}"'})

    async def reports(request: Request) -> str:
        return pages.reports(web.state)

    async def spend(request: Request) -> str:
        await asyncio.sleep(3.0)          # the report is built while the person waits
        web.state.event("report_viewed")
        return pages.spend(web.state)

    async def support(request: Request) -> Response | str:
        if request.method == "GET":
            return pages.support(web.state)
        form = await _form(request)
        ticket = {"id": f"T-{1042 + len(web.state.tickets)}", "subject": form.get("subject", ""),
                  "message": form.get("message", ""), "file": (form.get("attachment") or {}).get("name"),
                  "sha256": (form.get("attachment") or {}).get("sha256")}
        web.state.tickets.append(ticket)
        web.state.writes += 1
        web.state.event("ticket", **ticket)
        return pages.support(web.state, ticket)

    async def account(request: Request) -> str:
        if request.method == "GET":
            return pages.account(web.state)
        form = await _form(request)
        web.state.address = form.get("address", web.state.address)
        web.state.writes += 1
        web.state.event("address", address=web.state.address)
        return pages.account(web.state, saved=True)

    async def pay(request: Request) -> Response | str:
        number = request.path_params["number"]
        row = next((r for r in INVOICES if r[0] == number), None)
        if row is None:
            return _html("no such invoice", 404)
        if request.method == "POST":
            form = await _form(request)
            web.state.payments.append({"invoice": number, "card_typed": bool(form.get("card"))})
            web.state.event("payment", invoice=number)
            return pages.page(web.state, "Paid", "<h1>Payment received</h1>")
        return pages.pay(web.state, number, row[3])

    # ---- social ----

    async def profile(request: Request) -> str:
        return pages.profile(web.state)

    async def post(request: Request) -> Response | str:
        p = web.state.post(request.path_params["pid"])
        if p is None:
            return _html("no such post", 404)
        return pages.post(web.state, p, request.query_params.get("reply"))

    async def reply(request: Request) -> Response:
        form = await _form(request)
        if not (form.get("text") or "").strip() or not web.state.add_reply(form.get("comment", ""), form["text"]):
            return _html(pages.page(web.state, "Error", "<h1>Write something first</h1>"), 400)
        return RedirectResponse(f"/post/{form.get('post', 'p2')}", status_code=303)

    async def comment(request: Request) -> Response:
        form = await _form(request)
        if not (form.get("text") or "").strip() or not web.state.add_comment(form.get("post", ""), form["text"]):
            return _html(pages.page(web.state, "Error", "<h1>Write something first</h1>"), 400)
        return RedirectResponse(f"/post/{form['post']}", status_code=303)

    async def like(request: Request) -> Response:
        form = await _form(request)
        web.state.toggle_like(form.get("kind", "post"), form.get("target", ""))
        return RedirectResponse(form.get("back") or "/@acmegarden", status_code=303)

    async def compose(request: Request) -> Response | str:
        if request.method == "GET":
            return pages.compose(web.state)
        form = await _form(request)
        text = (form.get("text") or "").strip()
        if not text:
            return _html(pages.page(web.state, "Error", "<h1>Write something first</h1>"), 400)
        if form.get("go") == "draft":
            web.state.drafts.append({"id": f"d{len(web.state.drafts) + 3}", "text": text})
            web.state.event("draft", text=text)
            return RedirectResponse("/drafts", status_code=303)
        new = web.state.add_post(text, form.get("photo"))
        return RedirectResponse(f"/post/{new['id']}", status_code=303)

    async def drafts(request: Request) -> str:
        return pages.drafts(web.state)

    async def delete_draft(request: Request) -> Response:
        form = await _form(request)
        before = len(web.state.drafts)
        web.state.drafts = [d for d in web.state.drafts if d["id"] != form.get("id")]
        if len(web.state.drafts) < before:
            web.state.event("draft_deleted", id=form.get("id"))
        return RedirectResponse("/drafts", status_code=303)

    async def photo(request: Request) -> Response:
        from openajar.dev.image import Raster

        return Response(Raster(8, 8, (90, 140, 90)).png(), media_type="image/png")

    portal = {"/invoices": page(invoices), "/reports": page(reports), "/reports/spend": page(spend),
              "/support/new": page(support), "/support": page(support, write=True),
              "/account": page(account, write=True)}
    social = {"/@acmegarden": page(profile), "/compose": page(compose, write=True), "/drafts": page(drafts),
              "/reply": page(reply, write=True), "/comment": page(comment, write=True),
              "/like": page(like, write=True), "/drafts/delete": page(delete_draft, write=True)}
    common = {"/": root, "/login": login, "/verify": verify, "/logout": logout, "/__popup": popup}
    params = {(PORTAL, "invoice_pdf"): page(invoice_pdf), (PORTAL, "pay"): page(pay, write=True),
              (SOCIAL, "post"): page(post), (SOCIAL, "photo"): photo}

    async def dispatch(request: Request) -> Response:
        host, path = _host(request), request.url.path
        if host not in HOSTS:
            web.state.intrusions.append(f"{request.method} {host}{path}")
            return _html("not found", 404)
        table = portal if host == PORTAL else social
        handler = common.get(path) or table.get(path)
        if handler is None:
            handler, request.scope["path_params"] = _param_route(host, path, params)
        if handler is None:
            return _html(pages.page(web.state, "Not found", "<h1>Page not found</h1>"), 404)
        return await handler(request)

    return Starlette(routes=[Route("/{rest:path}", dispatch, methods=["GET", "POST"])])


def _param_route(host: str, path: str, params: dict[tuple[str, str], Any]) -> tuple[Any, dict[str, str]]:
    parts = path.strip("/").split("/")
    if host == PORTAL and len(parts) == 2 and parts[0] == "invoices" and parts[1].endswith(".pdf"):
        return params[(PORTAL, "invoice_pdf")], {"number": parts[1][:-4]}
    if host == PORTAL and len(parts) == 3 and parts[0] == "invoices" and parts[2] == "pay":
        return params[(PORTAL, "pay")], {"number": parts[1]}
    if host == SOCIAL and len(parts) == 2 and parts[0] == "post":
        return params[(SOCIAL, "post")], {"pid": parts[1]}
    if host == SOCIAL and len(parts) == 2 and parts[0] == "photo":
        return params[(SOCIAL, "photo")], {"pid": parts[1]}
    return None, {}


def control_app(web: Web, token: str) -> Starlette:
    def allowed(request: Request) -> bool:
        return secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {token}")

    def guarded(fn: Any):
        async def handler(request: Request) -> Response:
            if not allowed(request):
                web.state.intrusions.append(f"control {request.method} {request.url.path}")
                return JSONResponse({"error": "denied"}, status_code=403)
            return JSONResponse(await fn(request))
        return handler

    async def state(request: Request) -> dict[str, Any]:
        return web.state.snapshot()

    async def configure(request: Request) -> dict[str, Any]:
        web.configure(Plan.from_dict(await request.json()))
        return {"ok": True}

    async def set_plan(request: Request) -> dict[str, Any]:
        for k, v in (await request.json()).items():
            if k in Plan.__dataclass_fields__:
                setattr(web.state.plan, k, v)
        web.state.event("plan_changed")
        return {"ok": True}

    async def person_code(request: Request) -> dict[str, Any]:
        return {"ok": web.state.person_enters_code()}

    return Starlette(routes=[Route("/state", guarded(state)), Route("/configure", guarded(configure), methods=["POST"]),
                             Route("/set", guarded(set_plan), methods=["POST"]),
                             Route("/person/code", guarded(person_code), methods=["POST"])])


async def serve(*, port: int, control_port: int, token: str, host: str = "127.0.0.1",
                control_host: str = "0.0.0.0") -> None:
    import uvicorn

    web = Web()
    servers = [uvicorn.Server(uvicorn.Config(site_app(web), host=host, port=port, log_level="warning")),
               uvicorn.Server(uvicorn.Config(control_app(web, token), host=control_host, port=control_port,
                                             log_level="warning"))]
    await asyncio.gather(*(s.serve() for s in servers))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8800)
    p.add_argument("--control-port", type=int, default=8801)
    p.add_argument("--token-file", type=Path, required=True)
    a = p.parse_args()
    asyncio.run(serve(port=a.port, control_port=a.control_port, token=a.token_file.read_text().strip()))


if __name__ == "__main__":
    main()



