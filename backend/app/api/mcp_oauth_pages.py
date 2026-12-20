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
    SCOPES,
    UPLOAD_SCOPE,
    Consent,
)

# English of the `oauth.*` messages. tests/repo/test_oauth_consent_copy.py keeps
# it equal to frontend/src/locales/en.json.
COPY = {
    "oauth.title": "Connect {client} to PrintStash",
    "oauth.intro": "Allow access only if you started this connection from {client}.",
    "oauth.permissions": "What it can do",
    "oauth.read": "Read your library",
    "oauth.readHelp": "Search the library and download files you can read.",
    "oauth.upload": "Upload models",
    "oauth.uploadHelp": "Add models to collections you can edit.",
    "oauth.edit": "Edit models",
    "oauth.editHelp": "Edit, tag and move models in collections you can edit.",
    "oauth.printersRead": "View printers",
    "oauth.printersReadHelp": "Read printer status, print jobs and print cost comparisons for printers you can access.",
    "oauth.printersQueue": "Manage the print queue",
    "oauth.printersQueueHelp": "Queue, reorder, reassign, retry and remove print jobs on printers you can print to. A queued job may start automatically.",
    "oauth.printersControl": "Control active prints",
    "oauth.printersControlHelp": "Pause, resume or cancel active prints on printers you can control.",
    "oauth.admin": "Administer PrintStash",
    "oauth.adminHelp": "Manage settings and remote library connections and read vault-wide print statistics.",
    "oauth.affectsPrinters": "Affects printers",
    "oauth.administrator": "Administrator",
    "oauth.adminWithheld": "{client} also asked to administer PrintStash. Your account is not an administrator, so that access is not included.",
    "oauth.account": "Signed in as",
    "oauth.returnsTo": "Returns to",
    "oauth.duration": "Access lasts",
    "oauth.durationValue": "Up to {days} days, then it asks again",
    "oauth.allow": "Allow access",
    "oauth.deny": "Deny access",
    "oauth.expiredTitle": "Request expired",
    "oauth.expired": "This authorization request has expired. A request lasts {minutes} minutes and can be answered once. Start the connection again from your assistant.",
    "oauth.signInTitle": "Sign in again",
    "oauth.signInHelp": "Sign in again before approving access.",
    "oauth.signIn": "Sign in",
    "oauth.originTitle": "Approval blocked",
    "oauth.origin": "Invalid authorization origin. The approval did not come from {address}. Start the connection again from your assistant.",
}

# Message for each scope, and the consequence worth flagging beside it.
_PERMISSIONS = {
    READ_SCOPE: ("oauth.read", None),
    UPLOAD_SCOPE: ("oauth.upload", None),
    EDIT_SCOPE: ("oauth.edit", None),
    PRINTER_READ_SCOPE: ("oauth.printersRead", None),
    PRINTER_QUEUE_SCOPE: ("oauth.printersQueue", "oauth.affectsPrinters"),
    PRINTER_CONTROL_SCOPE: ("oauth.printersControl", "oauth.affectsPrinters"),
    ADMIN_SCOPE: ("oauth.admin", "oauth.administrator"),
}
# Administration reads last, after the everyday permissions.
_ORDER = sorted(SCOPES, key=lambda scope: scope == ADMIN_SCOPE)


def _message(tag: str, key: str, *, css: str = "", **values: str | int) -> str:
    text = html.escape(COPY[key].format(**values) if values else COPY[key])
    style = f' class="{css}"' if css else ""
    data = f' data-message-values="{html.escape(json.dumps(values))}"' if values else ""
    return f'<{tag}{style} data-message="{key}"{data}>{text}</{tag}>'


def _page(
    issuer: str, body: str, *, status_code: int = 200, form_action: str = "'none'"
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
<main>{body}</main>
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
    requested = grant.params.scopes or []
    client = grant.client_name
    permissions = ""
    for scope in _ORDER:
        if scope not in requested or (scope == ADMIN_SCOPE and not user.is_superuser):
            continue
        key, consequence = _PERMISSIONS[scope]
        flag = _message("span", consequence, css="chip") if consequence else ""
        permissions += (
            f'<li><div class="permission">{_message("strong", key)}{flag}</div>'
            f"{_message('p', f'{key}Help')}</li>"
        )
    withheld = (
        _message("p", "oauth.adminWithheld", css="note", client=client)
        if ADMIN_SCOPE in requested and not user.is_superuser
        else ""
    )
    target = urlsplit(str(grant.params.redirect_uri))
    path = f"{CONSENT_PATH}/{nonce}"
    return _page(
        issuer,
        f"""{_message("h1", "oauth.title", client=client)}
{_message("p", "oauth.intro", css="intro", client=client)}
{_message("h2", "oauth.permissions")}
<ul>{permissions}</ul>
{withheld}
<dl>
<div>{_message("dt", "oauth.account")}<dd>{html.escape(user.username)}</dd></div>
<div>{_message("dt", "oauth.returnsTo")}<dd>{html.escape(target.netloc)}</dd></div>
<div>{_message("dt", "oauth.duration")}{_message("dd", "oauth.durationValue", days=REFRESH_TTL // 86_400)}</div>
</dl>
<div class="actions">
<form method="post" action="{path}?decision=deny">{_message("button", "oauth.deny", css="outline")}</form>
<form method="post" action="{path}?decision=allow">{_message("button", "oauth.allow")}</form>
</div>""",
        # The approval redirects to the client, which browsers check here too.
        form_action=f"'self' {target.scheme}://{target.netloc}",
    )


def expired_page(issuer: str) -> HTMLResponse:
    return _page(
        issuer,
        _message("h1", "oauth.expiredTitle")
        + _message("p", "oauth.expired", css="intro", minutes=CONSENT_TTL // 60),
        status_code=400,
    )


def sign_in_page(issuer: str, location: str) -> HTMLResponse:
    link = f'<a class="button" href="{html.escape(location)}" data-message="oauth.signIn">{COPY["oauth.signIn"]}</a>'
    return _page(
        issuer,
        _message("h1", "oauth.signInTitle")
        + _message("p", "oauth.signInHelp", css="intro")
        + f'<div class="actions">{link}</div>',
        status_code=401,
    )


def invalid_origin_page(issuer: str) -> HTMLResponse:
    return _page(
        issuer,
        _message("h1", "oauth.originTitle")
        + _message("p", "oauth.origin", css="intro", address=issuer),
        status_code=403,
    )
