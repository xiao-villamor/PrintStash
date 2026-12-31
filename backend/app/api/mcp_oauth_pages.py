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
    CAMERA_SCOPE,
    CONSENT_PATH,
    CONSENT_TTL,
    DASHBOARDS_SCOPE,
    EDIT_SCOPE,
    MONITOR_SCOPES,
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
    "oauth.account": "Signed in as {account}. Access is limited to what your account can do.",
    "oauth.library": "Library",
    "oauth.read": "View and download files",
    "oauth.upload": "Upload models and G-code",
    "oauth.edit": "Edit and organize models",
    "oauth.printers": "Printers",
    "oauth.printersRead": "View status, jobs and costs",
    "oauth.printersQueue": "Manage the queue and start prints",
    "oauth.printersControl": "Pause, resume or cancel prints",
    "oauth.dashboards": "Home and Statistics",
    "oauth.dashboardsEdit": "View and edit your dashboards",
    "oauth.dashboardsHome": "View your Home layout and suggest another",
    "oauth.administration": "Administration",
    "oauth.admin": "Manage settings and remote libraries",
    "oauth.adminStatistics": "View all print statistics",
    "oauth.adminWithheld": "Administrator access was also requested, but your account cannot grant it.",
    "oauth.unexpected": "Only allow this if you started it from {client}.",
    "oauth.camera": "View private camera snapshots",
    "oauth.readOnly": "Allow read-only access",
    "oauth.monitorAccess": "Includes library downloads and requested printer status. Excludes cameras and all changes.",
    "oauth.libraryAccess": "Includes library downloads. Excludes cameras and all changes.",
    "oauth.allow": "Allow access",
    "oauth.deny": "Deny",
    "oauth.terms": "Access lasts {days} days. You will return to {address}.",
    "oauth.expiredTitle": "This authorization request has expired",
    "oauth.expired": "Requests are valid for {minutes} minutes and can only be used once. Start again from your assistant.",
    "oauth.signInTitle": "Your session ended",
    "oauth.signInHelp": "Sign in again to answer this request.",
    "oauth.signIn": "Sign in",
    "oauth.originTitle": "This request was blocked",
    "oauth.origin": "It was sent from another address. Open PrintStash at {address} and start again from your assistant.",
}

_GROUPS = (
    (
        "oauth.library",
        (
            (READ_SCOPE, "oauth.read"),
            (UPLOAD_SCOPE, "oauth.upload"),
            (EDIT_SCOPE, "oauth.edit"),
        ),
    ),
    (
        "oauth.printers",
        (
            (PRINTER_READ_SCOPE, "oauth.printersRead"),
            (CAMERA_SCOPE, "oauth.camera"),
            # A queued job can start on its own, so the queue also starts prints.
            (PRINTER_QUEUE_SCOPE, "oauth.printersQueue"),
            (PRINTER_CONTROL_SCOPE, "oauth.printersControl"),
        ),
    ),
    (
        "oauth.dashboards",
        (
            (DASHBOARDS_SCOPE, "oauth.dashboardsEdit"),
            (DASHBOARDS_SCOPE, "oauth.dashboardsHome"),
        ),
    ),
    (
        "oauth.administration",
        (
            (ADMIN_SCOPE, "oauth.admin"),
            (ADMIN_SCOPE, "oauth.adminStatistics"),
        ),
    ),
)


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
            _message("li", key) for scope, key in permissions if scope in requested
        )
        if items:
            groups += f"<section>{_message('h2', heading)}<ul>{items}</ul></section>"
    note = _message("p", "oauth.adminWithheld", css="quiet") if withheld else ""
    target = urlsplit(str(grant.params.redirect_uri))
    path = f"{CONSENT_PATH}/{nonce}"
    limited = ""
    if requested - MONITOR_SCOPES:
        description = (
            "oauth.monitorAccess"
            if PRINTER_READ_SCOPE in requested
            else "oauth.libraryAccess"
        )
        limited = (
            f'<form class="limited" method="post" action="{path}?decision=read_only">'
            + _message("button", "oauth.readOnly", css="outline")
            + _message("p", description, css="quiet")
            + "</form>"
        )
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
{limited}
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
