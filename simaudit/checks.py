"""Deterministic physics checks. These are the 'tools' the agent will call.

Every check returns a list of Finding objects. A finding always carries the
numbers it is based on, so the agent (and the reviewer) can trace it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .parser import Flowsheet, Unit

# Unit operations that only do bookkeeping inside the solver; they have no physics to balance.
LOGICAL_UNITS = {"Recycle", "EnergyRecycle", "Adjust", "Spec", "OT_Adjust", "OT_Spec"}
# Units where chemical reaction changes moles and composition.
REACTORS = {"Reactor_Conversion", "Reactor_Equilibrium", "Reactor_Gibbs", "Reactor_CSTR", "Reactor_PFR"}


@dataclass
class Finding:
    check: str
    severity: str           # "critical" | "warning" | "ok" | "info"
    target: str             # unit or stream tag
    message: str
    evidence: dict = field(default_factory=dict)
    basis: str = ""         # the formula or rule the finding is based on (traceability)


def _severity(rel_error: float, warn: float, crit: float) -> str:
    if rel_error >= crit:
        return "critical"
    if rel_error >= warn:
        return "warning"
    return "ok"


def mass_balance(fs: Flowsheet, warn: float = 1e-3, crit: float = 1e-2) -> list[Finding]:
    """Overall mass balance per unit: sum(in) - sum(out), relative to sum(in)."""
    out: list[Finding] = []
    for u in fs.units.values():
        if u.kind in LOGICAL_UNITS or not (u.inlets and u.outlets):
            continue
        ins = [fs.streams[i].mass_flow for i in u.inlets]
        outs = [fs.streams[o].mass_flow for o in u.outlets]
        if None in ins or None in outs:
            out.append(Finding("mass_balance", "warning", u.tag, "Missing flow data on a connected stream."))
            continue
        m_in, m_out = sum(ins), sum(outs)
        rel = abs(m_in - m_out) / max(abs(m_in), 1e-12)
        sev = _severity(rel, warn, crit)
        out.append(Finding(
            "mass_balance", sev, u.tag,
            f"{u.kind}: mass in {m_in*3600:.3f} kg/h, out {m_out*3600:.3f} kg/h, gap {(m_in-m_out)*3600:.1f} kg/h, error {rel*100:.4f}%",
            {"inlets_kg_h": {fs.streams[i].tag: fs.streams[i].mass_flow * 3600 for i in u.inlets},
             "outlets_kg_h": {fs.streams[o].tag: fs.streams[o].mass_flow * 3600 for o in u.outlets},
             "m_in_kg_h": m_in * 3600, "m_out_kg_h": m_out * 3600,
             "gap_kg_h": round((m_in - m_out) * 3600, 1), "rel_error": rel},
            "error = |sum(m_in) - sum(m_out)| / sum(m_in); warning >= 0.1%, critical >= 1%",
        ))
    return out


def component_balance(fs: Flowsheet, warn: float = 1e-3, crit: float = 1e-2) -> list[Finding]:
    """Per-component molar balance for non-reacting units."""
    out: list[Finding] = []
    for u in fs.units.values():
        if u.kind in LOGICAL_UNITS or u.kind in REACTORS or not (u.inlets and u.outlets):
            continue
        worst, worst_comp, details = 0.0, None, {}
        total_in = sum(fs.streams[i].molar_flow or 0 for i in u.inlets)
        for c in fs.compounds:
            n_in = sum(fs.streams[i].comp_molar_flows.get(c, 0) for i in u.inlets)
            n_out = sum(fs.streams[o].comp_molar_flows.get(c, 0) for o in u.outlets)
            # relative to total flow, so trace components don't trigger false alarms
            rel = abs(n_in - n_out) / max(total_in, 1e-12)
            details[c] = {"in_mol_s": n_in, "out_mol_s": n_out}
            if rel > worst:
                worst, worst_comp = rel, c
        sev = _severity(worst, warn, crit)
        msg = (f"{u.kind}: largest component imbalance {worst*100:.4f}% of total flow"
               + (f" ({worst_comp})" if worst_comp and sev != "ok" else ""))
        ev = {"worst_component": worst_comp, "rel_error": worst}
        if worst_comp:
            ev["worst_component_mol_s"] = details[worst_comp]
        out.append(Finding("component_balance", sev, u.tag, msg, ev,
                           "for each component i: |sum(n_i,in) - sum(n_i,out)| / total molar flow in; "
                           "warning >= 0.1%, critical >= 1% (non-reacting units only)"))
    return out


# Units that exchange no heat or work with the surroundings (when no duty is given).
ZERO_DUTY = {"Mixer", "Splitter", "Valve"}


def _implied_duty_findings(fs: Flowsheet, warn: float, crit: float, only: set | None = None) -> list[Finding]:
    """Energy checks when the export has no duty data (e.g. Aspen Plus stream summary).

    - Mixers, splitters and valves exchange no energy: H_in must equal H_out.
    - Heaters and coolers: the sign of the enthalpy change must match the temperature change.
    - Every other unit: report the implied duty, Q = H_out - H_in, for the reviewer to compare.
    """
    out: list[Finding] = []
    for u in fs.units.values():
        if u.kind in LOGICAL_UNITS or not (u.inlets and u.outlets):
            continue
        if only is not None and u.id not in only:
            continue
        h_in = [fs.streams[i].enthalpy_flow for i in u.inlets]
        h_out = [fs.streams[o].enthalpy_flow for o in u.outlets]
        if None in h_in or None in h_out:
            out.append(Finding("energy_balance", "info", u.tag, "No enthalpy data on a connected stream."))
            continue
        H_in, H_out = sum(h_in), sum(h_out)
        q = H_out - H_in
        ev = {"H_in_kW": H_in, "H_out_kW": H_out, "implied_duty_kW": q,
              "streams_in": [fs.streams[i].tag for i in u.inlets],
              "streams_out": [fs.streams[o].tag for o in u.outlets]}
        if u.kind in ZERO_DUTY:
            scale = max(abs(H_in), abs(H_out), 1.0)
            rel = abs(q) / scale
            sev = _severity(rel, warn, crit)
            out.append(Finding("energy_balance", sev, u.tag,
                               f"{u.kind}: enthalpy in {H_in:.2f} kW, out {H_out:.2f} kW, "
                               f"residual {q:.3f} kW ({rel*100:.3f}%)",
                               {**ev, "rel_error": rel},
                               "Adiabatic unit with no work: sum(H_in) = sum(H_out); "
                               "warning >= 1%, critical >= 5%"))
            continue
        if u.kind in ("Heater", "Cooler") and len(u.inlets) == 1 and len(u.outlets) == 1:
            sin, sout = fs.streams[u.inlets[0]], fs.streams[u.outlets[0]]
            if sin.T is not None and sout.T is not None:
                dT = sout.T - sin.T
                ev["delta_T_K"] = dT
                if abs(dT) > 0.5 and abs(q) > 1.0 and (dT > 0) != (q > 0):
                    out.append(Finding("energy_balance", "critical", u.tag,
                                       f"{u.kind}: temperature changes by {dT:+.1f} K but enthalpy changes by "
                                       f"{q:+.1f} kW. Heating must raise enthalpy, cooling must lower it.",
                                       ev, "sign(H_out - H_in) must equal sign(T_out - T_in) for a heater/cooler"))
                    continue
        out.append(Finding("energy_balance", "info", u.tag,
                           f"{u.kind}: implied duty {q:.2f} kW (no duty in the export; compare with the "
                           f"block result or a hand calculation).",
                           ev, "implied duty Q = sum(H_out) - sum(H_in) [kW]"))
    return out


def energy_balance(fs: Flowsheet, warn: float = 0.01, crit: float = 0.05) -> list[Finding]:
    """Energy balance per unit: H_in + Q_in - H_out - Q_out = 0 (kW).

    Skipped for reactors: DWSIM stream enthalpies exclude heat of formation,
    so a reactor balance also needs the heat of reaction (planned tool).
    Skipped for CAPE-OPEN units (e.g. ChemSep columns) whose duties are internal.
    """
    if not fs.duties_known:
        return _implied_duty_findings(fs, warn, crit)
    out: list[Finding] = []
    unknown_duty: set = set()
    for u in fs.units.values():
        if u.kind in LOGICAL_UNITS or not (u.inlets and u.outlets):
            continue
        if not u.duty_known:
            unknown_duty.add(u.id)
            continue
        # DWSIM enthalpies exclude heat of formation, so reactor balances need the heat of reaction.
        # Aspen Plus enthalpies include it, so reactors with a known duty are checked normally.
        if (u.kind in REACTORS and fs.simulator == "DWSIM") or u.kind == "CapeOpenUO":
            out.append(Finding("energy_balance", "info", u.tag,
                               (f"{u.kind}: energy balance not checked (the condenser and reboiler duties of this "
                                "CAPE-OPEN block are not in the file)." if u.kind == "CapeOpenUO" else
                                f"{u.kind}: energy balance not checked (needs the heat of reaction).")))
            continue
        h_in = [fs.streams[i].enthalpy_flow for i in u.inlets]
        h_out = [fs.streams[o].enthalpy_flow for o in u.outlets]
        if None in h_in or None in h_out:
            out.append(Finding("energy_balance", "warning", u.tag, "Missing enthalpy data on a connected stream."))
            continue
        q_in = sum(fs.energy_streams[e].duty for e in u.energy_in)
        q_out = sum(fs.energy_streams[e].duty for e in u.energy_out)
        resid = sum(h_in) + q_in - sum(h_out) - q_out
        if q_in or q_out:
            # a unit with a duty: judge the error against the duty and the enthalpy change, not the
            # absolute stream enthalpies (with a heat-of-formation basis these can be 100x larger)
            scale = max(abs(q_in), abs(q_out), abs(sum(h_out) - sum(h_in)), 1.0)
        else:
            # no duty (mixer, splitter, adiabatic unit): against the largest stream enthalpy flow
            scale = max([abs(x) for x in h_in + h_out] + [1.0])
        rel = abs(resid) / scale
        sev = _severity(rel, warn, crit)
        out.append(Finding(
            "energy_balance", sev, u.tag,
            f"{u.kind}: residual {resid:.3f} kW ({rel*100:.3f}% of largest term {scale:.1f} kW)",
            {"H_in_kW": sum(h_in), "H_out_kW": sum(h_out), "Q_in_kW": q_in, "Q_out_kW": q_out,
             "residual_kW": resid, "rel_error": rel,
             "streams_in": [fs.streams[i].tag for i in u.inlets],
             "streams_out": [fs.streams[o].tag for o in u.outlets],
             "energy_streams_in": [fs.energy_streams[e].tag for e in u.energy_in],
             "energy_streams_out": [fs.energy_streams[e].tag for e in u.energy_out]},
            "residual = sum(m*h)_in + Q_in - sum(m*h)_out - Q_out [kW]; relative to the duty or enthalpy "
            "change (units with a duty) or the largest stream enthalpy (no duty); warning >= 1%, critical >= 5%",
        ))
    if unknown_duty:
        out += _implied_duty_findings(fs, warn, crit, only=unknown_duty)
    return out


def physical_bounds(fs: Flowsheet, sum_tol: float = 1e-3) -> list[Finding]:
    """Per-stream sanity: compositions sum to 1, positive T and P, non-negative flows."""
    out: list[Finding] = []
    for s in fs.streams.values():
        problems = []
        if not s.calculated:
            problems.append(("warning", "stream is not calculated (results may be stale)"))
        if s.T is not None and not (0 < s.T < 3000):
            problems.append(("critical", f"temperature {s.T:.1f} K outside 0-3000 K"))
        if s.P is not None and s.P <= 0:
            problems.append(("critical", f"pressure {s.P:.0f} Pa is not positive"))
        if s.mass_flow is not None and s.mass_flow < -1e-9:  # ignore floating-point noise
            problems.append(("critical", f"negative mass flow {s.mass_flow:.4g} kg/s"))
        if s.mole_fractions and (s.molar_flow or 0) > 0:
            total = sum(s.mole_fractions.values())
            if abs(total - 1) > sum_tol:
                problems.append(("critical", f"mole fractions sum to {total:.4f}"))
            if any(x < -1e-9 for x in s.mole_fractions.values()):
                problems.append(("critical", "negative mole fraction"))
        if s.vapor_fraction is not None and not (-1e-9 <= s.vapor_fraction <= 1 + 1e-9):
            problems.append(("critical", f"vapour fraction {s.vapor_fraction:.3f} outside 0-1"))
        for sev, msg in problems:
            out.append(Finding("physical_bounds", sev, s.tag, msg,
                               {"T_C": None if s.T is None else s.T - 273.15,
                                "P_bar": None if s.P is None else s.P / 1e5,
                                "sum_x": sum(s.mole_fractions.values()) if s.mole_fractions else None},
                               "0 < T < 3000 K; P > 0; flows >= 0; sum(x) = 1 +/- 0.001; 0 <= vapour fraction <= 1"))
    return out


def plant_balance(fs: Flowsheet, warn: float = 1e-3, crit: float = 1e-2) -> list[Finding]:
    """Whole-plant mass balance: feeds (streams no unit produces) vs products (streams no unit consumes).

    A mismatch here with every unit balanced usually points to an unconverged recycle loop.
    """
    produced = {o for u in fs.units.values() for o in u.outlets}
    consumed = {i for u in fs.units.values() for i in u.inlets}
    feeds = [s for sid, s in fs.streams.items() if sid in consumed and sid not in produced]
    prods = [s for sid, s in fs.streams.items() if sid in produced and sid not in consumed]
    m_in = sum(s.mass_flow or 0 for s in feeds)
    m_out = sum(s.mass_flow or 0 for s in prods)
    rel = abs(m_in - m_out) / max(m_in, 1e-12)
    sev = _severity(rel, warn, crit)
    return [Finding("plant_balance", sev, "PLANT",
                    f"feeds {m_in*3600:.2f} kg/h, products {m_out*3600:.2f} kg/h, gap {(m_in-m_out)*3600:.1f} kg/h, error {rel*100:.3f}%",
                    {"feeds_kg_h": {s.tag: (s.mass_flow or 0) * 3600 for s in feeds},
                     "products_kg_h": {s.tag: (s.mass_flow or 0) * 3600 for s in prods},
                     "m_in_kg_h": m_in * 3600, "m_out_kg_h": m_out * 3600,
                     "gap_kg_h": round((m_in - m_out) * 3600, 1), "rel_error": rel},
                    "error = |sum(feeds) - sum(products)| / sum(feeds); feeds = streams no unit produces, "
                    "products = streams no unit consumes")]


def composition_consistency(fs: Flowsheet, tol: float = 0.005) -> list[Finding]:
    """Each stream's reported mole fractions must match its component flows divided by its total flow.

    A fabricated purity is often typed into the composition rows without changing the flows,
    or the flows without the total. Every value then looks plausible on its own.
    """
    out: list[Finding] = []
    for s in fs.streams.values():
        n = s.molar_flow or 0
        if n <= 0 or not s.mole_fractions or not s.comp_molar_flows:
            continue
        flows_total = sum(s.comp_molar_flows.values())
        worst, comp = 0.0, None
        for c, x in s.mole_fractions.items():
            implied = s.comp_molar_flows.get(c, 0.0) / n
            if abs(x - implied) > worst:
                worst, comp = abs(x - implied), c
        total_gap = abs(flows_total - n) / n
        if worst > tol or total_gap > tol:
            sev = "critical" if max(worst, total_gap) > 5 * tol else "warning"
            out.append(Finding(
                "composition_consistency", sev, s.tag,
                f"Reported composition does not match the stream's own flows: {comp} mole fraction "
                f"{s.mole_fractions.get(comp, 0):.4f} vs {s.comp_molar_flows.get(comp, 0) / n:.4f} from "
                f"component flow / total flow" + (f"; component flows sum to {total_gap*100:.2f}% off the total"
                                                  if total_gap > tol else ""),
                {"component": comp, "reported_x": s.mole_fractions.get(comp), "x_from_flows":
                 s.comp_molar_flows.get(comp, 0) / n, "component_flows_sum_mol_s": flows_total,
                 "total_molar_flow_mol_s": n},
                "x_i (reported) must equal n_i / n_total, and sum(n_i) must equal n_total; "
                "warning > 0.005, critical > 0.025"))
    return out


def run_all(fs: Flowsheet) -> list[Finding]:
    return (plant_balance(fs) + mass_balance(fs) + component_balance(fs)
            + energy_balance(fs) + physical_bounds(fs))
