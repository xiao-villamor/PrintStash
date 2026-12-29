"""Why a printer does not connect, as the closed set the interface explains."""

from __future__ import annotations

from enum import StrEnum

from printstash_core.printers import ProviderError


class ConnectionProblem(StrEnum):
    HOST_UNRESOLVED = "printer_host_unresolved"
    MDNS_HOST_UNRESOLVED = "printer_mdns_host_unresolved"
    UNREACHABLE = "printer_unreachable"
    PORT_CLOSED = "printer_port_closed"
    FILE_PORT_CLOSED = "printer_file_port_closed"
    CREDENTIALS_MISSING = "provider_credentials_missing"
    AUTHENTICATION_FAILED = "provider_authentication_failed"
    BAMBU_SERIAL_MISMATCH = "bambu_serial_mismatch"
    BAMBU_DEVELOPER_MODE_OFF = "bambu_developer_mode_off"
    TIMEOUT = "provider_timeout"
    TRANSPORT_ERROR = "provider_transport_error"
    INVALID_RESPONSE = "provider_invalid_response"
    ENDPOINT_NOT_SUPPORTED = "provider_endpoint_not_supported"
    STORAGE_UNAVAILABLE = "provider_storage_unavailable"
    OFFLINE = "printer_offline"
    OTHER = "other"


_KNOWN = frozenset(ConnectionProblem)


def problem_named(code: object) -> ConnectionProblem:
    return ConnectionProblem(code) if code in _KNOWN else ConnectionProblem.OTHER


def problem_of(error: BaseException) -> ConnectionProblem:
    """The reason alone. The text of an error may repeat an address or a code."""
    if isinstance(error, ProviderError):
        return problem_named(error.code)
    if isinstance(error, TimeoutError):
        return ConnectionProblem.TIMEOUT
    if isinstance(error, OSError):
        return ConnectionProblem.TRANSPORT_ERROR
    return ConnectionProblem.OTHER
