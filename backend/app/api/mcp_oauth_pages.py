"""The pages the MCP authorization server shows in a browser.

They are complete without JavaScript: the server writes them in English and the
approval is a plain form. ``/oauth-consent.js`` then swaps in the language the
person chose in PrintStash, using the ``oauth.*`` messages of the frontend
catalogs. Client names come from whoever registered the client, so every value
is escaped here and written as text there.
"""

from __future__ import annotations

import html
import json
from urllib.parse import urlsplit

from starlette.responses import HTMLResponse

from app.db.models import User
from app.modules.identity.mcp_oauth import (
    ADMIN_SCOPE,
    CONSENT_PATH,
    CONSENT_TTL,
    EDIT_SCOPE,
    PRINTER_CONTROL_SCOPE,
    PRINTER_QUEUE_SCOPE,
    PRINTER_READ_SCOPE,
    READ_SCOPE,
    REFRESH_TTL,
    UPLOAD_SCOPE,
    Consent,
)

# English of the `oauth.*` messages. tests/repo/test_oauth_consent_copy.py keeps
# it equal to frontend/src/locales/en.json.
COPY = {
    "oauth.title": "{client} wants access to PrintStash",
    "oauth.account": "You are signed in as {account}. It can only do what your account can do.",
    "oauth.library": "Your library",
    "oauth.read": "Search and download files",
    "oauth.upload": "Upload models",
    "oauth.edit": "Edit, tag and move models",
    "oauth.printers": "Your printers",
    "oauth.printersRead": "Check status, print jobs and costs",
    "oauth.printersQueue": "Add, reorder, reassign, retry and remove queued jobs",
    "oauth.printersQueueNote": "A queued job can start printing without asking you.",
    "oauth.printersControl": "Pause, resume and cancel prints",
    "oauth.administration": "Administration",
    "oauth.admin": "Change settings, manage remote libraries and read all print statistics",
    "oauth.adminWithheld": "It also asked for administrator access. Your account does not have that, so it will not get it.",
    "oauth.unexpected": "If you did not start this from {client}, deny it.",
    "oauth.allow": "Allow access",
    "oauth.deny": "Deny access",
    "oauth.terms": "You will return to {address}. Access ends after {days} days.",
    "oauth.expiredTitle": "This authorization request has expired",
    "oauth.expired": "Requests last {minutes} minutes and can be answered once. Start again from your assistant.",
    "oauth.signInTitle": "Your session ended",
    "oauth.signInHelp": "Sign in again to answer this request.",
    "oauth.signIn": "Sign in",
    "oauth.originTitle": "This answer was blocked",
    "oauth.origin": "It came from a different address. Open PrintStash at {address} and start again from your assistant.",
}

_GROUPS = (
    (
        "oauth.library",
        {
            READ_SCOPE: "oauth.read",
            UPLOAD_SCOPE: "oauth.upload",
            EDIT_SCOPE: "oauth.edit",
        },
    ),
    (
        "oauth.printers",
        {
            PRINTER_READ_SCOPE: "oauth.printersRead",
            PRINTER_QUEUE_SCOPE: "oauth.printersQueue",
            PRINTER_CONTROL_SCOPE: "oauth.printersControl",
        },
    ),
    ("oauth.administration", {ADMIN_SCOPE: "oauth.admin"}),
)
# What a permission's name does not say on its own.
_NOTES = {PRINTER_QUEUE_SCOPE: "oauth.printersQueueNote"}


def _message(tag: str, key: str, *, css: str = "", **values: str | int) -> str:
    text = html.escape(COPY[key].format(**values) if values else COPY[key])
    style = f' class="{css}"' if css else ""
    data = f' data-message-values="{html.escape(json.dumps(values))}"' if values else ""
    return f'<{tag}{style} data-message="{key}"{data}>{text}</{tag}>'


def _page(
    issuer: str,
    body: str,
    *,
    css: str = "message",
    status_code: int = 200,
    form_action: str = "'none'",
) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PrintStash</title>
<link rel="stylesheet" href="/oauth-consent.css">
<script src="/theme-bootstrap.js"></script>
</head>
<body>
<header><span class="brand-mark" aria-hidden="true"></span>PrintStash</header>
<main class="{css}">{body}</main>
<script src="/oauth-consent.js"></script>
</body>
</html>""",
        status_code=status_code,
        headers={
            "Cache-Control": "no-store",
            # Only these two scripts run here, not everything on the origin.
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; "
                f"script-src {issuer}/theme-bootstrap.js {issuer}/oauth-consent.js; "
                f"form-action {form_action}; frame-ancestors 'none'; base-uri 'none'"
            ),
            "Referrer-Policy": "same-origin",
        },
    )


def consent_page(issuer: str, nonce: str, grant: Consent, user: User) -> HTMLResponse:
    requested = set(grant.params.scopes or [])
    withheld = ADMIN_SCOPE in requested and not user.is_superuser
    if withheld:
        requested.remove(ADMIN_SCOPE)
    client = grant.client_name
    groups = ""
    for heading, permissions in _GROUPS:
        items = "".join(
            f"<li>{_message('span', key)}"
            f"{_message('small', _NOTES[scope]) if scope in _NOTES else ''}</li>"
            for scope, key in permissions.items()
            if scope in requested
        )
        if items:
            groups += f"<section>{_message('h2', heading)}<ul>{items}</ul></section>"
    note = _message("p", "oauth.adminWithheld", css="quiet") if withheld else ""
    target = urlsplit(str(grant.params.redirect_uri))
    path = f"{CONSENT_PATH}/{nonce}"
    return _page(
        issuer,
        f"""<div class="who">
{_message("h1", "oauth.title", client=client)}
{_message("p", "oauth.account", css="quiet", account=user.username)}
<svg viewBox="-366 -240 732 434" aria-hidden="true"><use href="/oauth-consent-art.svg#print"/></svg>
</div>
<div class="what">
{groups}{note}
<div class="answer">
{_message("p", "oauth.unexpected", client=client)}
<div class="actions">
<form method="post" action="{path}?decision=deny">{_message("button", "oauth.deny", css="outline")}</form>
<form method="post" action="{path}?decision=allow">{_message("button", "oauth.allow")}</form>
</div>
{_message("p", "oauth.terms", css="terms", address=target.netloc, days=REFRESH_TTL // 86_400)}
</div>
</div>""",
        css="split",
        # The approval redirects to the client, which browsers check here too.
        form_action=f"'self' {target.scheme}://{target.netloc}",
    )


def expired_page(issuer: str) -> HTMLResponse:
    return _page(
        issuer,
        _message("h1", "oauth.expiredTitle")
        + _message("p", "oauth.expired", css="quiet", minutes=CONSENT_TTL // 60),
        status_code=400,
    )


def sign_in_page(issuer: str, location: str) -> HTMLResponse:
    link = f'<a class="button" href="{html.escape(location)}" data-message="oauth.signIn">{COPY["oauth.signIn"]}</a>'
    return _page(
        issuer,
        _message("h1", "oauth.signInTitle")
        + _message("p", "oauth.signInHelp", css="quiet")
        + f'<div class="actions">{link}</div>',
        status_code=401,
    )


def invalid_origin_page(issuer: str) -> HTMLResponse:
    return _page(
        issuer,
        _message("h1", "oauth.originTitle")
        + _message("p", "oauth.origin", css="quiet", address=issuer),
        status_code=403,
    )
