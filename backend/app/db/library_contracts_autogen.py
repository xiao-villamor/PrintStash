"""Autogenerate and render the versioned non-table library database contract."""

from alembic.autogenerate import comparators, renderers
from alembic.operations import ops
from sqlalchemy import inspect

from app.db import (
    library_authorization_v2,
    library_browse_v2,
    library_browse_v3,
    library_browse_v4,
    library_browse_v5,
    library_browse_v6,
)


class LibraryContractsOp(ops.MigrateOperation):
    def __init__(self, install: bool = True):
        self.install = install

    def to_diff_tuple(self):
        return ("library_contracts_v1", self.install)

    def reverse(self):
        return LibraryContractsOp(not self.install)


class LibraryAuthorizationOp(ops.MigrateOperation):
    def __init__(self, install: bool = True):
        self.install = install

    def to_diff_tuple(self):
        return ("library_authorization_v2", self.install)

    def reverse(self):
        return LibraryAuthorizationOp(not self.install)


class LibraryBrowseOp(ops.MigrateOperation):
    def __init__(self, install: bool = True):
        self.install = install

    def to_diff_tuple(self):
        return ("library_browse_v2", self.install)

    def reverse(self):
        return LibraryBrowseOp(not self.install)


class LibraryIndexProgressOp(ops.MigrateOperation):
    def __init__(self, install: bool = True):
        self.install = install

    def to_diff_tuple(self):
        return ("library_browse_v3", self.install)

    def reverse(self):
        return LibraryIndexProgressOp(not self.install)


class LibrarySourceMarkersOp(ops.MigrateOperation):
    def __init__(self, install: bool = True):
        self.install = install

    def to_diff_tuple(self):
        return ("library_browse_v4", self.install)

    def reverse(self):
        return LibrarySourceMarkersOp(not self.install)


class LibraryGeometryRevisionOp(ops.MigrateOperation):
    def __init__(self, install: bool = True):
        self.install = install

    def to_diff_tuple(self):
        return ("library_browse_v5", self.install)

    def reverse(self):
        return LibraryGeometryRevisionOp(not self.install)


class LibraryPrinterTelemetryOp(ops.MigrateOperation):
    def __init__(self, install: bool = True):
        self.install = install

    def to_diff_tuple(self):
        return ("library_browse_v6", self.install)

    def reverse(self):
        return LibraryPrinterTelemetryOp(not self.install)


@comparators.dispatch_for("schema")
def compare_library_contracts(context, upgrade_ops, schemas):
    if context.connection is None:
        raise ValueError("library_contract_autogenerate_connection_required")
    if "library_revision" not in inspect(context.connection).get_table_names():
        upgrade_ops.ops.append(LibraryContractsOp())
        upgrade_ops.ops.append(LibraryAuthorizationOp())
        upgrade_ops.ops.append(LibraryBrowseOp())
        upgrade_ops.ops.append(LibraryIndexProgressOp())
        upgrade_ops.ops.append(LibrarySourceMarkersOp())
        upgrade_ops.ops.append(LibraryGeometryRevisionOp())
        upgrade_ops.ops.append(LibraryPrinterTelemetryOp())
    else:
        if not library_authorization_v2.installed(context.connection):
            upgrade_ops.ops.append(LibraryAuthorizationOp())
        if not library_browse_v2.installed(context.connection):
            upgrade_ops.ops.append(LibraryBrowseOp())
        if not library_browse_v3.installed(context.connection):
            upgrade_ops.ops.append(LibraryIndexProgressOp())
        if not library_browse_v4.installed(context.connection):
            upgrade_ops.ops.append(LibrarySourceMarkersOp())
        if not library_browse_v5.installed(context.connection):
            upgrade_ops.ops.append(LibraryGeometryRevisionOp())
        if not library_browse_v6.installed(context.connection):
            upgrade_ops.ops.append(LibraryPrinterTelemetryOp())


@renderers.dispatch_for(LibraryContractsOp)
def render_library_contracts(context, operation):
    context.imports.add("from app.db import library_contracts_v1")
    command = "install" if operation.install else "uninstall"
    return f"library_contracts_v1.{command}(op.get_bind())"


@renderers.dispatch_for(LibraryAuthorizationOp)
def render_library_authorization(context, operation):
    context.imports.add("from app.db import library_authorization_v2")
    command = "install" if operation.install else "uninstall"
    return f"library_authorization_v2.{command}(op.get_bind())"


@renderers.dispatch_for(LibraryBrowseOp)
def render_library_browse(context, operation):
    context.imports.add("from app.db import library_browse_v2")
    command = "install" if operation.install else "uninstall"
    return f"library_browse_v2.{command}(op.get_bind())"


@renderers.dispatch_for(LibraryIndexProgressOp)
def render_library_index_progress(context, operation):
    context.imports.add("from app.db import library_browse_v3")
    command = "install" if operation.install else "uninstall"
    return f"library_browse_v3.{command}(op.get_bind())"


@renderers.dispatch_for(LibrarySourceMarkersOp)
def render_library_source_markers(context, operation):
    context.imports.add("from app.db import library_browse_v4")
    command = "install" if operation.install else "uninstall"
    return f"library_browse_v4.{command}(op.get_bind())"


@renderers.dispatch_for(LibraryGeometryRevisionOp)
def render_library_geometry_revision(context, operation):
    context.imports.add("from app.db import library_browse_v5")
    command = "install" if operation.install else "uninstall"
    return f"library_browse_v5.{command}(op.get_bind())"


@renderers.dispatch_for(LibraryPrinterTelemetryOp)
def render_library_printer_telemetry(context, operation):
    context.imports.add("from app.db import library_browse_v6")
    command = "install" if operation.install else "uninstall"
    return f"library_browse_v6.{command}(op.get_bind())"
