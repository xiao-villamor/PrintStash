# Printer providers

Moonraker/Klipper-first; every other provider must make unsupported actions
explicit. Per-provider behavior/safety rules:
`docs/provider-support.md` (canonical — keep it updated with the code).

## Architecture

- Wire clients, immutable configurations, capability definitions and the factory
  registry live in `backend/packages/printstash-core/src/printstash_core/printers/`.
  Translate native flags and units to the shared snapshot here.
- The product adapters in `backend/app/modules/printing/printer_provider.py` and
  `bambu_adapter.py` own `config_from_model` (ORM row to typed config) and
  `from_config` (typed config to client). Register the adapter in `PROVIDERS`.
  The composition root builds an instance-owned registry from those registrations.
- `printer_hub.py` consumes normalized snapshots and broadcasts updates.
  `run_matching.py` decides which PrintJob a report is about and
  `run_reconciliation.py` applies that decision to history. A terminal snapshot without a filename may close only the
  same live row observed running on the current connection.
- Variants: printers sharing a protocol use a setup preset + variant, not a
  second implementation (Elegoo Neptune 4 → Moonraker provider,
  `provider_variant` drives model-name detection).

## Adding a provider — checklist

For a new wire protocol:

- [ ] Declare the enum member in `db/models/` `PrinterProvider` + credential
      columns → new Alembic migration (see
      [backend.md](backend.md); pattern: `e2b6c9a4f7d3_octoprint_provider.py`).
- [ ] Subclass `BaseProvider`: declare `provider`, honest
      `ProviderCapabilities`, implement ONLY supported methods. Never
      advertise a capability firmware can't safely honor (Centauri file-list
      probes crash the printer daemon — that's why upload/list stay off).
- [ ] Conformance: add a `FULL_CREDENTIALS` row in
      `tests/unit/modules/printing/printer_provider/test_provider_conformance.py` — the
      suite then auto-tests the contract (`test_every_provider_is_covered` fails
      until you do).
- [ ] Protocol-specific tests in a per-provider module against stood-in
      transports (`tests/unit/modules/printing/test_prusalink.py` style), plus the
      wire-level pack against its emulator
      (`tests/contract/modules/printing/test_prusalink.py`).
- [ ] Diagnostics work without leaking secrets:
      `GET /api/v1/printers/{id}/diagnostics`.
- [ ] Frontend: add-printer flow preset asking only the credentials this
      provider needs; UI disables unsupported actions from capability flags.
- [ ] Docs: section in `docs/provider-support.md` (behavior, safety rules,
      not-supported list, smoke test) + `docs/known-limitations.md` note;
      changelog entry.

## Safety rules (non-negotiable)

- Upload never auto-starts a print; start is an explicit user action
  (Bambu additionally requires the printer to be idle).
- A start never replaces a print that is running or paused. Every start asks
  `require_ready_to_start` in `app/modules/printing/dispatch_readiness.py`.
- Printer providers carry no maturity label. State concrete limits and which
  models are hardware-validated. Validation means someone ran the smoke test
  on real hardware and logged it in the Hardware Validation Log
  (`docs/provider-support.md`) — mocked-transport tests don't count as
  hardware validation, and the log is never pre-filled.
- Don't send vendor firmware updates or maintenance macros.
- Printer credentials/access codes never appear in fixtures, logs, audit
  diffs, or diagnostics responses.

## Moonraker specifics

Live status over WebSocket via `printer_hub`; print-history import is
model-scoped (matches history entries to the model's known G-code filenames,
skips already-imported). Neptune 4 family rides this provider via preset —
don't fork the Moonraker/Klipper protocol implementation.
