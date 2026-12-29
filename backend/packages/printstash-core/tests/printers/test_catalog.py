"""The provider catalog, which is what the printer setup UI is built from.

Adding a printer in PrintStash means choosing a provider and filling in fields.
Both come from here: the catalog declares each provider's capabilities, its
config fields, and the setup options the UI offers. Nothing in the frontend
hard-codes a provider, which is the point — a provider added to the core package
appears in the UI without a frontend change, and one whose capabilities change
disables the right controls automatically.

That makes two invariants worth enforcing rather than documenting.

**Every provider is in the catalog exactly once.** A provider missing from it is
unconfigurable no matter how complete its client is; a duplicate would render
twice in the picker.

**Secret fields are declared as secrets.** Access codes, API keys, and passwords
are marked `value_kind == "secret"`, and that marking is what makes the UI mask
them, keeps them out of API responses, and routes them through encryption at
rest. A field that lost the marking would appear in plain text in the settings
form and in the printer read model — this test is the only thing standing between
a renamed field and that.

`catalog_document()` is the serialized form the frontend consumes, so its key
order and vocabulary are contract: `schemaVersion` exists so a stale frontend can
detect a catalog it does not understand.
"""

from __future__ import annotations

import json

import pytest

from printstash_core.printers.bambu import BambuClient
from printstash_core.printers.catalog import (
    PROVIDER_DEFINITIONS,
    SETUP_OPTIONS,
    catalog_document,
)
from printstash_core.printers.creality_lan import CrealityLanClient
from printstash_core.printers.duet import DuetClient
from printstash_core.printers.elegoo_centauri import ElegooCentauriClient
from printstash_core.printers.flashforge import FlashForgeClient
from printstash_core.printers.models import Capability, ProviderId
from printstash_core.printers.moonraker import MoonrakerClient
from printstash_core.printers.octoprint import OctoPrintClient
from printstash_core.printers.prusalink import PrusaLinkClient
from printstash_core.printers.raise3d import Raise3DClient
from printstash_core.printers.ultimaker import UltiMakerClient

SECRET_BEARING_PROVIDERS = [
    ProviderId.BAMBU_LAN,
    ProviderId.PRUSALINK,
    ProviderId.OCTOPRINT,
    ProviderId.ELEGOO_CENTAURI,
    ProviderId.FLASHFORGE,
    ProviderId.DUET,
    ProviderId.RAISE3D,
]


class TestProviderDefinitions:
    @pytest.mark.parametrize(
        ("provider_id", "secrets"),
        [(ProviderId.ULTIMAKER, set()), (ProviderId.RAISE3D, {"password"})],
    )
    def test_offers_native_http_monitors(
        self, provider_id: ProviderId, secrets: set[str]
    ) -> None:
        definition = PROVIDER_DEFINITIONS[provider_id]
        assert Capability.LIVE_STATUS in definition.capabilities.supported
        assert not definition.capabilities.accepted_print_formats
        assert {
            field.name
            for field in definition.config_fields
            if field.value_kind == "secret" and field.required
        } == secrets

    def test_offers_read_only_flashforge_monitoring(self) -> None:
        provider = PROVIDER_DEFINITIONS[ProviderId.FLASHFORGE]

        assert provider.capabilities.supported == {Capability.LIVE_STATUS}
        assert {
            field.name
            for field in provider.config_fields
            if field.value_kind == "secret"
        } == {"check_code"}

    def test_describes_every_provider(self) -> None:
        # A provider missing here is unconfigurable however complete its client
        # is: the setup form has nothing to render.
        assert set(PROVIDER_DEFINITIONS) == set(ProviderId)

    def test_describes_each_provider_only_once(self) -> None:
        assert len(PROVIDER_DEFINITIONS) == len(ProviderId)

    def test_declares_capabilities_only_from_the_shared_vocabulary(self) -> None:
        # The UI keys off these names; an invented one would silently render no
        # control at all.
        assert all(
            definition.capabilities.supported <= frozenset(Capability)
            for definition in PROVIDER_DEFINITIONS.values()
        )

    @pytest.mark.parametrize(
        ("provider_id", "client"),
        [
            (ProviderId.MOONRAKER, MoonrakerClient),
            (ProviderId.BAMBU_LAN, BambuClient),
            (ProviderId.PRUSALINK, PrusaLinkClient),
            (ProviderId.FLASHFORGE, FlashForgeClient),
            (ProviderId.CREALITY_LAN, CrealityLanClient),
            (ProviderId.DUET, DuetClient),
            (ProviderId.ULTIMAKER, UltiMakerClient),
            (ProviderId.RAISE3D, Raise3DClient),
            (ProviderId.OCTOPRINT, OctoPrintClient),
            (ProviderId.ELEGOO_CENTAURI, ElegooCentauriClient),
        ],
    )
    def test_matches_what_each_client_declares(
        self, provider_id: ProviderId, client: type
    ) -> None:
        # The application gates calls and schedules history reads by the
        # catalog; a client that can do more than its entry says is never
        # asked, and one that can do less is asked and fails.
        assert PROVIDER_DEFINITIONS[provider_id].capabilities == client.capabilities

    def test_declares_moonraker_as_fully_capable(self) -> None:
        # PrintStash is Moonraker-first, and Moonraker is the reference against
        # which every other provider's gaps are described.
        assert PROVIDER_DEFINITIONS[ProviderId.MOONRAKER].capabilities.supported == (
            frozenset(Capability)
        )

    @pytest.mark.parametrize("provider_id", SECRET_BEARING_PROVIDERS)
    def test_marks_a_credential_field_as_a_secret(
        self, provider_id: ProviderId
    ) -> None:
        # The marking is what masks the field in the UI, keeps it out of the
        # printer read model, and routes it through encryption at rest.
        assert any(
            field.value_kind == "secret"
            for field in PROVIDER_DEFINITIONS[provider_id].config_fields
        )


class TestSetupOptions:
    @pytest.mark.parametrize(
        "kind",
        [
            "creality_k2",
            "qidi",
            "anycubic_rinkhals",
            "sovol_sv08",
            "sovol_sv06_ace",
            "sovol_zero",
            "snapmaker_u1",
            "ratrig_ratos",
            "voron_moonraker",
        ],
    )
    def test_maps_supported_moonraker_variants(self, kind: str) -> None:
        (option,) = [entry for entry in SETUP_OPTIONS if entry.kind == kind]
        assert option.provider_id is ProviderId.MOONRAKER
        assert option.variant == kind

    def test_offers_a_setup_path_for_every_provider(self) -> None:
        assert {option.provider_id for option in SETUP_OPTIONS} == set(ProviderId)

    def test_lists_brands_alphabetically_after_the_generic_setup(self) -> None:
        generic, *named = [option.label for option in SETUP_OPTIONS]

        assert generic == "Moonraker / Klipper"
        assert named == sorted(named, key=str.casefold)

    def test_describes_providers_without_a_maturity_label(self) -> None:
        texts = [
            text
            for option in SETUP_OPTIONS
            for text in (option.label, option.description)
        ] + [
            note
            for definition in PROVIDER_DEFINITIONS.values()
            for note in definition.capabilities.support_notes
        ]

        assert [text for text in texts if "beta" in text.lower()] == []


class TestCatalogDocument:
    def test_declares_a_schema_version(self) -> None:
        # A stale frontend needs to be able to tell that it is looking at a
        # catalog it does not understand.
        assert catalog_document()["schemaVersion"] == 1

    def test_lists_providers_in_the_order_the_enum_declares(self) -> None:
        # Order is the order the picker renders in, so it is a decision rather
        # than an accident of dict construction.
        assert list(catalog_document()["providers"]) == [
            provider.value for provider in ProviderId
        ]

    def test_lists_every_capability_name(self) -> None:
        assert catalog_document()["capabilities"] == [
            capability.value for capability in Capability
        ]

    def test_lists_every_setup_option_by_kind(self) -> None:
        assert [option["value"] for option in catalog_document()["setupOptions"]] == [
            option.kind for option in SETUP_OPTIONS
        ]

    def test_serializes_as_json(self) -> None:
        # It is served to the browser, so anything unserializable here is a 500
        # on the printer setup page rather than a test failure.
        assert json.loads(json.dumps(catalog_document())) == catalog_document()
