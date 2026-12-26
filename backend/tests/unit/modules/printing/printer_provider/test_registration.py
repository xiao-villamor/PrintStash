"""How a provider class becomes one PrintStash can build.

`register` files a class under the provider it declares and hands that same class back,
so `MoonrakerProvider` stays usable by name with every method it adds. The registry built
at startup and `printer_config_from_model` both read what it filed. A class filed under
the wrong key, or replaced by a wrapper, would send one printer's commands through
another printer's protocol.
"""

from __future__ import annotations

import pytest
from printstash_core.printers import MoonrakerConfig, OctoPrintConfig

from app.db.models import PrinterProvider
from app.modules.printing import printer_provider
from app.modules.printing.bambu_adapter import BambuLanProvider
from app.modules.printing.printer_provider import (
    PROVIDERS,
    CrealityLanProvider,
    DuetProvider,
    ElegooCentauriProvider,
    FlashForgeProvider,
    MoonrakerProvider,
    OctoPrintProvider,
    ProviderError,
    PrusaLinkProvider,
    Raise3DProvider,
    UltiMakerProvider,
    build_provider_registry,
    get_provider_client,
    register,
)
from tests.factories import printer_config

ADAPTERS = {
    PrinterProvider.MOONRAKER: MoonrakerProvider,
    PrinterProvider.BAMBU_LAN: BambuLanProvider,
    PrinterProvider.PRUSALINK: PrusaLinkProvider,
    PrinterProvider.OCTOPRINT: OctoPrintProvider,
    PrinterProvider.ELEGOO_CENTAURI: ElegooCentauriProvider,
    PrinterProvider.CREALITY_LAN: CrealityLanProvider,
    PrinterProvider.DUET: DuetProvider,
    PrinterProvider.RAISE3D: Raise3DProvider,
    PrinterProvider.ULTIMAKER: UltiMakerProvider,
    PrinterProvider.FLASHFORGE: FlashForgeProvider,
}


@pytest.fixture
def registrations(monkeypatch: pytest.MonkeyPatch) -> dict[PrinterProvider, type]:
    """An empty registration table, so a test never edits the product's own."""
    table: dict[PrinterProvider, type] = {}
    monkeypatch.setattr(printer_provider, "PROVIDERS", table)
    return table


class TestRegister:
    @pytest.mark.parametrize("adapter", ADAPTERS.values(), ids=lambda a: a.__name__)
    def test_returns_the_class_it_was_given(self, registrations, adapter) -> None:
        assert register(adapter) is adapter

    @pytest.mark.parametrize(
        ("provider", "adapter"), ADAPTERS.items(), ids=[p.value for p in ADAPTERS]
    )
    def test_files_the_class_under_its_declared_provider(
        self, registrations, provider, adapter
    ) -> None:
        register(adapter)

        assert registrations == {provider: adapter}

    def test_a_later_class_replaces_an_earlier_one_for_the_same_provider(
        self, registrations
    ) -> None:
        class Replacement(MoonrakerProvider):
            pass

        register(MoonrakerProvider)
        register(Replacement)

        assert registrations == {PrinterProvider.MOONRAKER: Replacement}

    def test_a_provider_annotation_without_a_value_is_not_filed(
        self, registrations
    ) -> None:
        class Unassigned(printer_provider.DelegatingProvider):
            provider: PrinterProvider

        with pytest.raises(AttributeError):
            register(Unassigned)

        assert registrations == {}


class TestProviders:
    def test_every_provider_selects_its_own_adapter(self) -> None:
        assert PROVIDERS == ADAPTERS


class TestBuildProviderRegistry:
    def test_refuses_a_client_without_snapshot_support(self, registrations):
        class Incomplete(MoonrakerProvider):
            query_snapshot = None

        register(Incomplete)
        printer = printer_config("Ender", provider=PrinterProvider.MOONRAKER)
        config = MoonrakerProvider.config_from_model(printer)

        with pytest.raises(ProviderError) as failure:
            build_provider_registry().build(config.provider_id, config)

        assert failure.value.code == "invalid_provider_factory"

    def test_refuses_a_malformed_capability_declaration(self, registrations):
        class InvalidAdapter(MoonrakerProvider):
            capabilities = None

        register(InvalidAdapter)
        with pytest.raises(ProviderError) as failure:
            build_provider_registry()
        assert failure.value.code == "invalid_provider_factory"

    def test_offers_providers_in_registration_order(self) -> None:
        assert [provider.value for provider in build_provider_registry().providers] == [
            "moonraker",
            "bambu_lan",
            "prusalink",
            "octoprint",
            "elegoo_centauri",
            "creality_lan",
            "duet",
            "flashforge",
            "ultimaker",
            "raise3d",
        ]


class TestGetProviderClient:
    def test_refuses_a_configuration_for_another_provider(self, registrations):
        class WrongConfig(MoonrakerProvider):
            @staticmethod
            def config_from_model(printer):
                return OctoPrintConfig(base_url="http://other.invalid", api_key="key")

        register(WrongConfig)
        register(OctoPrintProvider)
        printer = printer_config("Ender", provider=PrinterProvider.MOONRAKER)
        with pytest.raises(ProviderError) as failure:
            get_provider_client(printer, registry=build_provider_registry())
        assert failure.value.code == "provider_config_mismatch"

    def test_keeps_the_config_reader_of_each_registry(self, registrations):
        class Replacement(MoonrakerProvider):
            @staticmethod
            def config_from_model(printer):
                return MoonrakerConfig(base_url="http://second.invalid")

        printer = printer_config(
            "Ender",
            provider=PrinterProvider.MOONRAKER,
            moonraker_url="http://first.invalid",
        )
        register(MoonrakerProvider)
        first = build_provider_registry()
        register(Replacement)
        second = build_provider_registry()

        original = get_provider_client(printer, registry=first)
        replacement = get_provider_client(printer, registry=second)
        assert type(original) is MoonrakerProvider
        assert original.client.base_url == "http://first.invalid"
        assert type(replacement) is Replacement
        assert replacement.client.base_url == "http://second.invalid"

    def test_refuses_a_client_without_application_status(self, registrations):
        class CoreOnly(MoonrakerProvider):
            query_status = None

        register(CoreOnly)
        printer = printer_config("Ender", provider=PrinterProvider.MOONRAKER)

        with pytest.raises(ProviderError) as failure:
            get_provider_client(printer, registry=build_provider_registry())

        assert failure.value.code == "invalid_provider_factory"

    def test_refuses_a_provider_nobody_registered(self, registrations) -> None:
        printer = printer_config("Ender", provider=PrinterProvider.MOONRAKER)

        with pytest.raises(ProviderError) as exc:
            get_provider_client(printer, registry=build_provider_registry())

        assert exc.value.code == "unknown_provider"
