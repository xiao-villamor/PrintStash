"""Versioned entry points shared by admission and supervised media workers."""

import logging
from importlib import import_module
from types import ModuleType

# Standalone readers return data on stdout. Inherit the host's log handlers
# without installing the application handler when probing an optional module.
logger = logging.getLogger(__name__)
_UNLOADED = object()


class NativeEntry:
    """One versioned entry point of ``printstash_native``.

    ``abi_attribute`` names the module constant that states the contract this
    adapter speaks (``*_ABI`` in ``backend/rust/src/python.rs``).
    """

    def __init__(self, name: str, abi_attribute: str, abi: int) -> None:
        self.name = name
        self.abi_attribute = abi_attribute
        self.abi = abi
        self._module: ModuleType | None | object = _UNLOADED

    def module(self) -> ModuleType | None:
        """The native module when it speaks this entry's contract, else ``None``."""
        if self._module is _UNLOADED:
            self._module = self._load()
        return self._module  # type: ignore[return-value]

    def available(self) -> bool:
        return self.module() is not None

    def _load(self) -> ModuleType | None:
        try:
            module = import_module("printstash_native")
        except ImportError:
            logger.info("%s state=unavailable reason=missing", self.name)
            return None
        abi = getattr(module, self.abi_attribute, None)
        if abi != self.abi:
            logger.warning("%s state=unavailable reason=abi=%r", self.name, abi)
            return None
        return module
