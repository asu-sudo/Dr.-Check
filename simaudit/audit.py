"""Run every tool and group findings by the review steps lecturers described."""
from __future__ import annotations

from .checks import (Finding, component_balance, composition_consistency, energy_balance, mass_balance,
                     physical_bounds, plant_balance)
from .parser import Flowsheet
from .rules import operating_conditions, structure, thermo_suitability

CATEGORIES = {
    "Flowsheet structure": ["structure"],
    "Inputs, assumptions and thermodynamic model": ["thermo_suitability", "assumptions"],
    "Physical consistency of results": ["plant_balance", "mass_balance", "component_balance",
                                        "energy_balance", "physical_bounds", "composition_consistency"],
    "Equipment and operating conditions": ["operating_conditions"],
}
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2, "ok": 3}


def audit(fs: Flowsheet) -> list[Finding]:
    findings = (structure(fs) + thermo_suitability(fs) + plant_balance(fs) + mass_balance(fs)
                + component_balance(fs) + energy_balance(fs) + physical_bounds(fs) + composition_consistency(fs)
                + operating_conditions(fs))
    return sorted(findings, key=lambda f: SEVERITY_ORDER[f.severity])


def category_of(f: Finding) -> str:
    return next((c for c, checks in CATEGORIES.items() if f.check in checks), "Other")
