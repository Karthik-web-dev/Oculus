"""Compatibility imports; canonical contracts live in ``oculus_contracts``."""

from oculus_contracts.models import ElementCatalogEntry, QAState, TestResult

Element = ElementCatalogEntry

__all__ = ["Element", "QAState", "TestResult"]
