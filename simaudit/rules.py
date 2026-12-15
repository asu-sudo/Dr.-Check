"""Engineering-judgment rules: property package suitability, operating conditions,
flowsheet structure, and assumptions that need justification.

These cover the review steps lecturers described: inputs and thermodynamic models,
equipment and operating conditions, and assumptions made without justification.
Each rule is simple and stated in `basis`, so a reviewer can verify it.
"""
from __future__ import annotations

from .checks import Finding, LOGICAL_UNITS
from .parser import Flowsheet

# --- component classes (matched on lower-case DWSIM compound names) ---
POLAR_KEYWORDS = ["water", "methanol", "ethanol", "propanol", "butanol", "glycol", "glycerol",
                  "acid", "acetone", "ketone", "acetate", "tetrahydrofuran", "sulfoxide",
                  "acetonitrile", "phenol", "amine", "aldehyde", "ammonia"]
AMINE_KEYWORDS = ["monoethanolamine", "diethanolamine", "methyldiethanolamine", "mdea", "mea", "carbamate"]
LIGHT_GASES = {"hydrogen", "nitrogen", "oxygen", "carbon monoxide", "carbon dioxide", "methane",
               "ethane", "propane", "argon", "helium", "hydrogen sulfide"}

CUBIC = ["peng-robinson", "pengrobinson", "peng-rob", "pr-bm", "pr-wshv", "srk", "soave", "rk-soave",
         "redlich", "lk-plock", "bwr"]
ACTIVITY = ["nrtl", "uniquac", "uniq", "unifac", "unif", "wilson", "van laar", "vanlaar"]
IDEAL = ["raoult", "ideal"]
ELECTROLYTE = ["electrolyte", "elec", "enrtl", "amine", "acid gas", "sour"]

# Aspen Plus component IDs / formulas -> common names used by the rules
ALIASES = {"H2O": "water", "WATER": "water", "CO2": "carbon dioxide", "CO": "carbon monoxide",
           "H2": "hydrogen", "N2": "nitrogen", "O2": "oxygen", "CH4": "methane", "C2H6": "ethane",
           "C3H8": "propane", "AR": "argon", "HE": "helium", "H2S": "hydrogen sulfide", "NH3": "ammonia",
           "MEOH": "methanol", "CH3OH": "methanol", "ETOH": "ethanol", "C2H5OH": "ethanol",
           "MEA": "monoethanolamine", "DEA": "diethanolamine", "MDEA": "methyldiethanolamine",
           "HAC": "acetic acid", "ACETIC": "acetic acid", "THF": "tetrahydrofuran", "ETAC": "ethyl acetate",
           "DMSO": "dimethyl sulfoxide", "TEG": "triethylene glycol", "MEG": "ethylene glycol"}


def canonical(name: str) -> str:
    return ALIASES.get(name.strip().upper(), name).lower()


def _family(pp: str) -> str:
    p = pp.lower()
    if any(k in p for k in ELECTROLYTE):
        return "electrolyte"
    if any(k in p for k in ACTIVITY):
        return "activity"
    if any(k in p for k in CUBIC):
        return "cubic"
    if any(k in p for k in IDEAL):
        return "ideal"
    return "other"


def thermo_suitability(fs: Flowsheet) -> list[Finding]:
    out: list[Finding] = []
    names = [canonical(c) for c in fs.compounds]
    polar = [c for c, n in zip(fs.compounds, names) if any(k in n for k in POLAR_KEYWORDS)]
    amines = [c for c, n in zip(fs.compounds, names) if any(k in n for k in AMINE_KEYWORDS)]
    gases = [c for c, n in zip(fs.compounds, names) if n in LIGHT_GASES]
    p_max_bar = max(((s.P or 0) for s in fs.streams.values()), default=0) / 1e5
    has_column = any(u.kind in ("CapeOpenUO", "DistillationColumn", "AbsorptionColumn", "Column") for u in fs.units.values())
    has_liquid_sep = has_column or any(u.kind == "Vessel" for u in fs.units.values())

    for pp in fs.property_packages:
        if pp == "Unknown":
            out.append(Finding("thermo_suitability", "warning", "Property method",
                               "The property method is not known. Upload the Aspen .inp file or choose the method "
                               "in the sidebar so its suitability can be checked.",
                               {"compounds": fs.compounds}, "Property method must be stated to be reviewed"))
            continue
        fam = _family(pp)
        ev = {"property_package": pp, "family": fam, "polar_or_associating": polar,
              "amines": amines, "light_gases": gases, "max_pressure_bar": round(p_max_bar, 2)}

        def add(rule, sev, msg, basis):
            out.append(Finding("thermo_suitability", sev, pp, msg, {**ev, "rule": rule}, basis))

        if amines and "carbon dioxide" in names and fam != "electrolyte":
            add("R1-amine-co2", "warning",
                f"{pp} is used for an amine-CO2-water system ({', '.join(amines)}). This chemistry is "
                "electrolytic; a non-electrolyte model cannot predict CO2 loading, so absorption must be "
                "imposed (e.g. through a conversion reactor) rather than predicted.",
                "Rule R1: amine + CO2 + water -> electrolyte NRTL / acid-gas (amine) package expected")
        elif fam == "ideal" and len(polar) >= 1 and len(fs.compounds) > 1:
            add("R2-ideal-polar", "critical",
                f"{pp} assumes ideal liquid behaviour, but polar components are present ({', '.join(polar)}).",
                "Rule R2: polar/associating liquids -> activity model (NRTL, UNIQUAC, Wilson) required")
        elif fam == "cubic" and len(polar) >= 2 and has_liquid_sep and len(gases) >= 2 and p_max_bar > 30:
            add("R3b-cubic-gas-loop", "info",
                f"{pp} with light gases ({', '.join(gases)}) at up to {p_max_bar:.0f} bar is the usual choice "
                f"for high-pressure gas loops such as ammonia synthesis. Polar liquids ({', '.join(polar)}) also "
                "condense, so check any water-rich liquid section (washing, absorption) with an activity model.",
                "Rule R3b: cubic EOS accepted for light-gas loops above 30 bar; polar liquid sections need a check")
        elif fam == "cubic" and len(polar) >= 2 and has_liquid_sep:
            add("R3-cubic-polar-liquids", "warning",
                f"{pp} (cubic equation of state) with several polar liquids ({', '.join(polar)}) and a liquid "
                "separation step. Vapour-liquid equilibrium and azeotropes may be poorly predicted.",
                "Rule R3: >= 2 polar components + liquid separation -> activity model or EOS with advanced mixing rules")
        elif fam == "cubic" and polar and has_liquid_sep:
            add("R4-cubic-water", "info",
                f"{pp} is suitable for the gas-phase components ({', '.join(gases) or 'none'}), but "
                f"{', '.join(polar)} also condenses in a separator. Check that liquid-phase solubility "
                "is not important for the design.",
                "Rule R4: cubic EOS fine for light gases; liquid water/polar knock-out deserves a stated justification")
        elif fam == "activity" and len(gases) >= 2 and p_max_bar > 10:
            add("R5-activity-highP", "warning",
                f"{pp} (activity model) with light gases ({', '.join(gases)}) at up to {p_max_bar:.0f} bar. "
                "Activity models need Henry's law or an EOS for supercritical gases at pressure.",
                "Rule R5: light gases above 10 bar -> EOS or Henry components expected")
        elif fam == "activity" and polar:
            add("R6-activity-polar", "ok",
                f"{pp} is an appropriate choice for the polar liquid mixture ({', '.join(polar)}).",
                "Rule R6: activity model for polar/associating liquids")
        elif fam == "cubic" and not polar:
            add("R7-cubic-gases", "ok",
                f"{pp} is an appropriate choice for a non-polar / light-gas system.",
                "Rule R7: cubic EOS for hydrocarbons and light gases")
        else:
            add("R0-unclassified", "info",
                f"No rule matched {pp} for these components; reviewer judgment needed.",
                "No matching rule")
    return out


def operating_conditions(fs: Flowsheet) -> list[Finding]:
    out: list[Finding] = []
    S = fs.streams
    for u in fs.units.values():
        if u.kind in LOGICAL_UNITS or not (u.inlets and u.outlets):
            continue
        sin, sout = S[u.inlets[0]], S[u.outlets[0]]
        if None in (sin.P, sout.P):
            continue
        ev = {"inlet": sin.tag, "outlet": sout.tag, "P_in_bar": sin.P / 1e5, "P_out_bar": sout.P / 1e5,
              "T_in_C": None if sin.T is None else sin.T - 273.15,
              "T_out_C": None if sout.T is None else sout.T - 273.15}
        if u.kind == "Compressor":
            ratio = sout.P / sin.P if sin.P else 0
            ev["pressure_ratio"] = ratio
            if ratio > 4:
                out.append(Finding("operating_conditions", "warning", u.tag,
                                   f"Single-stage compression ratio {ratio:.1f}. Typical practice is about 3-4 per "
                                   "stage with intercooling.",
                                   ev, "Compressor: P_out/P_in > 4 in one stage -> warning"))
            if sout.T is not None and sout.T - 273.15 > 200:
                out.append(Finding("operating_conditions", "warning", u.tag,
                                   f"Compressor discharge temperature {sout.T - 273.15:.0f} °C exceeds about "
                                   "150-200 °C, a common limit for seals and lubricants.",
                                   ev, "Compressor: T_out > 200 °C -> warning"))
        if u.kind == "Pump" and sout.P < sin.P:
            out.append(Finding("operating_conditions", "critical", u.tag,
                               "Pump outlet pressure is lower than inlet pressure.", ev, "Pump: P_out >= P_in"))
        if u.kind == "Valve" and sout.P > sin.P:
            out.append(Finding("operating_conditions", "critical", u.tag,
                               "Valve outlet pressure is higher than inlet pressure.", ev, "Valve: P_out <= P_in"))
        if u.kind in ("Heater", "Cooler", "HeatExchanger") and abs(sout.P - sin.P) < 1e-6:
            out.append(Finding("assumptions", "info", u.tag,
                               f"{u.kind} has zero pressure drop. Acceptable for screening, but the assumption "
                               "should be stated and justified in the report.",
                               ev, "Heat transfer equipment: delta P = 0 -> assumption to justify"))
    for s in S.values():
        if s.T is not None and s.T - 273.15 > 1100:
            out.append(Finding("operating_conditions", "warning", s.tag,
                               f"Stream temperature {s.T - 273.15:.0f} °C. Check whether this is a combustion "
                               "zone and that equipment materials can handle it.",
                               {"T_C": s.T - 273.15}, "Stream: T > 1100 °C -> justify / check materials"))
        if s.P is not None and s.P / 1e5 > 200:
            out.append(Finding("operating_conditions", "warning", s.tag,
                               f"Stream pressure {s.P / 1e5:.0f} bar is very high; justify.",
                               {"P_bar": s.P / 1e5}, "Stream: P > 200 bar -> justify"))
    return out


def structure(fs: Flowsheet) -> list[Finding]:
    out: list[Finding] = []
    connected = {sid for u in fs.units.values() for sid in u.inlets + u.outlets}
    for u in fs.units.values():
        if u.kind in LOGICAL_UNITS:
            continue
        if not u.calculated:
            out.append(Finding("structure", "critical", u.tag, f"{u.kind} is not calculated (solver did not finish).",
                               {"kind": u.kind}, "Every unit must be calculated"))
        if not u.inlets or not u.outlets:
            out.append(Finding("structure", "warning", u.tag, f"{u.kind} is missing an inlet or outlet stream.",
                               {"inlets": len(u.inlets), "outlets": len(u.outlets)},
                               "Every unit needs at least one inlet and one outlet"))
    for sid, s in fs.streams.items():
        if sid not in connected:
            out.append(Finding("structure", "info", s.tag, "Stream is not connected to any unit.",
                               {}, "Unconnected streams may be leftovers"))
    return out
