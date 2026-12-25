"""HTTP delivery evidence for a printer start that may already have taken effect."""

import httpx

_PRE_SEND_ERRORS = (
    httpx.PoolTimeout,
    httpx.ConnectTimeout,
    httpx.ConnectError,
    httpx.ProxyError,
    httpx.UnsupportedProtocol,
    httpx.LocalProtocolError,
    httpx.InvalidURL,
)


def start_outcome_uncertain(
    result: httpx.Response | httpx.HTTPError | httpx.InvalidURL,
) -> bool:
    """Only a successful response or a client refusal settles the HTTP exchange.

    A redirect can follow a successful POST. Treat it and server failures as
    uncertain so a retry cannot repeat a command that reached the printer.
    """
    if isinstance(result, httpx.Response):
        return not (result.is_success or result.is_client_error)
    return not isinstance(result, _PRE_SEND_ERRORS)
