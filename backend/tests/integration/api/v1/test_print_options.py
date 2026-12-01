"""Cost comparisons only rank tested revisions with known printer fit and cost."""

import pytest

from app.db.models import CollectionRole, FileRevisionStatus, PrinterRole
from app.modules.identity.auth import create_access_token
from tests.factories import (
    build_collection,
    build_filament_profile,
    build_file,
    build_material_requirement,
    build_material_slot,
    build_model,
    build_printer,
    build_printer_profile,
    build_printer_tool,
    build_user,
    grant_collection_role,
    grant_printer_role,
)


@pytest.fixture
def configured_printer(db_session):
    profile = build_printer_profile(
        db_session,
        expenses={
            "acquisition_cost": 500,
            "lifetime_hours": 1000,
            "lifetime_maintenance": 100,
            "power_watts": 200,
            "electricity_per_kwh": 0.25,
            "extra_per_hour": 1,
        },
    )
    printer = build_printer(db_session, cost_profile_id=profile.id)
    build_printer_tool(db_session, printer)
    build_material_slot(db_session, printer, tool_key="tool0")
    return printer


class TestGetPrintOptions:
    def test_requires_sign_in(self, client):
        response = client.get(
            "/api/v1/fleet/models/1/print-options", params={"printer_id": 1}
        )
        assert response.status_code == 401

    @pytest.mark.parametrize(
        ("collection_role", "printer_role"),
        [
            (CollectionRole.EDIT, PrinterRole.VIEW),
            (CollectionRole.VIEW, PrinterRole.PRINT),
        ],
    )
    def test_requires_access_to_print_the_model(
        self, client, db_session, configured_printer, collection_role, printer_role
    ):
        member = build_user(db_session, superuser=False)
        collection = build_collection(db_session)
        model = build_model(db_session, collection=collection)
        grant_collection_role(db_session, member, collection, collection_role)
        grant_printer_role(db_session, member, configured_printer, printer_role)
        bearer = create_access_token(
            member.id, member.username, "read", auth_version=member.auth_version
        )

        response = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={"printer_id": configured_printer.id},
            headers={"Authorization": f"Bearer {bearer}"},
        )
        assert response.status_code == 403

    def test_combines_machine_time_with_profile_material_cost(
        self, client, auth_headers, db_session, configured_printer
    ):
        model = build_model(db_session)
        artifact = build_file(
            db_session,
            model,
            filename="affordable.gcode",
            status=FileRevisionStatus.KNOWN_GOOD,
            metadata={
                "material_type": "PLA",
                "filament_weight_g": 100,
                "filament_cost": 9,
                "estimated_time_s": 3600,
                "nozzle_diameter_mm": 0.4,
            },
        )
        build_material_requirement(db_session, artifact)
        build_filament_profile(db_session, name="PLA", cost_per_kg=10)

        response = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={
                "printer_id": configured_printer.id,
                "cost_basis": "machine_and_material",
            },
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        (option,) = response.json()["options"]
        assert option["file_id"] == artifact.id
        assert option["material_source"] == "filament_profile"
        assert option["estimated_cost_per_run"] == 2.65

    @pytest.mark.parametrize(
        ("status", "trashed", "nozzle", "cost", "excluded"),
        [
            (FileRevisionStatus.FAILED, False, 0.4, 1, None),
            (FileRevisionStatus.NEEDS_TEST, False, 0.4, 1, None),
            (FileRevisionStatus.KNOWN_GOOD, True, 0.4, 1, None),
            (FileRevisionStatus.KNOWN_GOOD, False, 0.6, 1, "compatibility_mismatch"),
            (FileRevisionStatus.KNOWN_GOOD, False, None, 1, "compatibility_unknown"),
            (FileRevisionStatus.KNOWN_GOOD, False, 0.4, None, "cost_unknown"),
        ],
    )
    def test_excludes_revisions_missing_printability_or_cost_evidence(
        self,
        client,
        auth_headers,
        db_session,
        configured_printer,
        status,
        trashed,
        nozzle,
        cost,
        excluded,
    ):
        model = build_model(db_session)
        artifact = build_file(
            db_session,
            model,
            filename="candidate.gcode",
            status=status,
            trashed=trashed,
            metadata={"filament_cost": cost, "nozzle_diameter_mm": nozzle},
        )
        build_material_requirement(db_session, artifact)

        response = client.get(
            f"/api/v1/fleet/models/{model.id}/print-options",
            params={"printer_id": configured_printer.id},
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["options"] == []
        assert response.json()["excluded"] == ({excluded: 1} if excluded else {})
