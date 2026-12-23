"""The live view's small pages (a link that does not work), and the link of a page the owner opens without one.

An agent's link ends within 30 minutes, often before the person it was given to opens it. The owner, signed
in to the panel in that browser, needs no link: whoever holds that session can make an owner link anyway
(the view-link route), so an expired link, or the page's address alone, opens the live view on a link of
their own. Anyone else gets the page that says so, with a button to sign in that comes back here. A link
that was revoked, tampered with or is for another lane never opens anything (docs/THREAT-MODEL.md,
"Viewer links").
"""

from __future__ import annotations

import html
from typing import Any
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import HTMLResponse

from openajar.node.viewer_tokens import TokenError, ViewLink

OWNER_NEEDS_NO_LINK = ("expired", "missing")
TITLES = {"expired": "Link expired", "wrong_lane": "Wrong lane"}
SIGN_IN_TEXT = "If this is your browser, sign in to openajar and the live view opens with no link."


def view_path(request: Request, lane_id: str) -> str:
    """The live view's address with no link in it: what a sign-in comes back to, so no token is in the
    sign-in page's address."""
    return f"{request.scope.get('root_path', '')}/view/{lane_id}"


def sign_in_path(request: Request, lane_id: str) -> str:
    """The panel's sign-in page, which comes back to this lane's live view."""
    return f"{request.scope.get('root_path', '')}/sign-in?next={quote(view_path(request, lane_id), safe='/')}"


def owner_link(viewer: Any, request: Request, error: TokenError) -> tuple[str, ViewLink] | None:
    """The lane and an owner link of its own, when the signed-in owner opened the page with an expired link or
    with none; None for anyone else and for any other bad link."""
    if error.code not in OWNER_NEEDS_NO_LINK or not viewer._person_here(request, origin=False):
        return None
    try:
        lane_id = viewer._lane_id(request.path_params)
    except ValueError:
        return None
    return lane_id, viewer._owner_link(lane_id)


def error_page(viewer: Any, request: Request, status: int, title: str, message: str, *,
               sign_in: str | None = None, assets: str = "/viewer-assets") -> HTMLResponse:
    base = request.scope.get("root_path", "")
    button = (f'<p class="error-more">{SIGN_IN_TEXT}</p><p class="saved-actions">'
              f'<a class="btn btn-primary" href="{html.escape(sign_in)}">Sign in to openajar</a></p>') if sign_in else ""
    body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer"><title>{html.escape(title)} · openajar</title>
<link rel="stylesheet" href="{base}{assets}/viewer.css"></head>
<body class="error-page"><main class="error-card" role="main">
<div class="error-mark" aria-hidden="true"></div>
<h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>{button}</main></body></html>"""
    return HTMLResponse(body, status_code=status, headers=viewer._security_headers(request))


def bad_link_page(viewer: Any, request: Request, error: TokenError) -> HTMLResponse:
    """The page of a link that opens nothing, with the way in for the owner where there is one."""
    sign_in = None
    if error.code in OWNER_NEEDS_NO_LINK:
        try:
            sign_in = sign_in_path(request, viewer._lane_id(request.path_params))
        except ValueError:
            sign_in = None
    return error_page(viewer, request, 403, TITLES.get(error.code, "Link not valid"), error.message, sign_in=sign_in)
