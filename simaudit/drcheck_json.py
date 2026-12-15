"""Read a .drcheck.json file made by the Dr. Check exporter (exporter/drcheck_export.ps1).

The exporter walks Aspen Plus's own results tree, so each stream and block holds a dict of
{"path below Output": {"v": value, "u": unit}}. Aspen's variable names differ a little between
versions and settings, so values are matched by keyword with several candidates, and every
match is recorded in `mapping_report` for the reviewer to see.
"""
from __future__ import annotations

import json
import re

from .aspen import (ASPEN_KIND, HFLOW_TO_KW, MASS_H_TO_KJKG, MASS_TO_KGS, MOLAR_H_TO_KJKMOL, MOLE_TO_MOLS,
                    P_GAUGE, P_TO_PA, T_TO_K)
from .parser import EnergyStream, Flowsheet, Stream, Unit

# candidate Aspen variable names (first path segment, or the segment after STR_MAIN)
T_KEYS = ["TEMP_OUT", "TEMP"]
P_KEYS = ["PRES_OUT", "PRES"]
VF_KEYS = ["VFRAC_OUT", "VFRAC", "MVFRAC"]
MASS_KEYS = ["MASSFLMX", "MASSFLOW_TOT", "MASSFLMX_GAS", "MASSFLMX_LIQ"]
MOLE_KEYS = ["MOLEFLMX", "TOT_FLOW", "MOLEFLOW_TOT"]
COMP_MOLE_KEYS = ["MOLEFLOW"]
COMP_X_KEYS = ["MOLEFRAC"]
HFLOW_KEYS = ["HMX_FLOW", "HFLMX", "HFLOW"]
HMASS_KEYS = ["HMX_MASS", "HMXMASS"]
HMOLAR_KEYS = ["HMX"]
# block duty/work variables: (name, sign) where sign=+1 means positive value = energy INTO the unit
DUTY_KEYS = [("QNET", 1), ("QCALC", 1), ("DUTY", 1), ("HDUTY", 1), ("REB_DUTY", 1), ("COND_DUTY", 1),
             ("WNET", 1), ("BRAKE_POWER", 1), ("ELEC_POWER", 1), ("NET_WORK", 1), ("W", 1)]


def _segments(path: str) -> list[str]:
    segs = [s for s in re.split(r"[\\/]", path) if s]
    if segs and segs[0].upper() == "STR_MAIN":
        segs = segs[1:]
    return segs


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def _find_scalar(out: dict, keys: list[str]) -> tuple[float, str, str] | None:
    """A total value: KEY, KEY\\MIXED or KEY\\TOTAL (not per-component)."""
    for key in keys:
        for path, leaf in out.items():
            segs = [s.upper() for s in _segments(path)]
            if not segs or segs[0] != key:
                continue
            if len(segs) == 1 or (len(segs) == 2 and segs[1] in ("MIXED", "TOTAL")):
                v = _num(leaf.get("v"))
                if v is not None:
                    return v, leaf.get("u") or "", path
    return None


def _find_components(out: dict, keys: list[str]) -> tuple[dict, str, str] | None:
    """Per-component values: KEY\\MIXED\\COMP or KEY\\COMP."""
    for key in keys:
        vals, unit, first = {}, "", None
        for path, leaf in out.items():
            segs = [s.upper() for s in _segments(path)]
            if len(segs) < 2 or segs[0] != key:
                continue
            comp = segs[2] if len(segs) >= 3 and segs[1] == "MIXED" else segs[1] if segs[1] != "MIXED" else None
            v = _num(leaf.get("v"))
            if comp and v is not None:
                vals[comp] = v
                unit = unit or (leaf.get("u") or "")
                first = first or path
        if vals:
            return vals, unit, first
    return None


def _conv(value: float, unit: str, table: dict, what: str) -> float:
    u = (unit or "").lower().replace(" ", "")
    if what == "pressure" and u in P_GAUGE:
        f, off = P_GAUGE[u]
        return value * f + off
    if u not in table:
        raise ValueError(f"unit '{unit}' for {what}")
    t = table[u]
    return t(value) if callable(t) else value * t


def _find_text(d: dict, keys: list[str]) -> str | None:
    for path, leaf in d.items():
        last = _segments(path)[-1].upper() if _segments(path) else ""
        if last in keys and isinstance(leaf.get("v"), str) and leaf["v"].strip():
            return leaf["v"].strip()
    return None


def load_drcheck_json(data: bytes, name: str | None = None) -> tuple[Flowsheet, dict]:
    raw = json.loads(data.decode("utf-8-sig"))
    if raw.get("tool") != "drcheck_export":
        raise ValueError("This is not a file made by the Dr. Check exporter.")
    report = {"streams_read": 0, "streams_skipped": [], "units_problems": [], "matched": {},
              "blocks_without_duty": [], "unknown_block_types": []}
    streams: dict[str, Stream] = {}
    raw_streams = raw.get("streams", {}) or {}
    report["streams_in_file"] = len(raw_streams)
    report["streams_with_values"] = sum(1 for sd in raw_streams.values() if (sd or {}).get("output"))
    sample = next(((n, sd["output"]) for n, sd in raw_streams.items() if (sd or {}).get("output")), None)
    report["sample_stream"] = sample[0] if sample else None
    report["sample_paths"] = ({k: v for k, v in list(sample[1].items())[:25]} if sample else {})
    for sname, sd in raw_streams.items():
        out = sd.get("output", {}) or {}
        s = Stream(id=sname, tag=sname, calculated=bool(out))
        try:
            m = _find_scalar(out, MASS_KEYS)
            if m is None:   # heat or work streams, or an unsolved stream
                report["streams_skipped"].append(sname)
                continue
            s.mass_flow = _conv(m[0], m[1], MASS_TO_KGS, "mass flow")
            report["matched"].setdefault("mass flow", m[2])
            t = _find_scalar(out, T_KEYS)
            if t:
                s.T = _conv(t[0], t[1], T_TO_K, "temperature"); report["matched"].setdefault("temperature", t[2])
            p = _find_scalar(out, P_KEYS)
            if p:
                s.P = _conv(p[0], p[1], P_TO_PA, "pressure"); report["matched"].setdefault("pressure", p[2])
            vf = _find_scalar(out, VF_KEYS)
            if vf:
                s.vapor_fraction = vf[0]; report["matched"].setdefault("vapour fraction", vf[2])
            n = _find_scalar(out, MOLE_KEYS)
            cm = _find_components(out, COMP_MOLE_KEYS)
            if cm:
                s.comp_molar_flows = {c: _conv(v, cm[1], MOLE_TO_MOLS, "component mole flow") for c, v in cm[0].items()}
                report["matched"].setdefault("component mole flows", cm[2])
            if n:
                s.molar_flow = _conv(n[0], n[1], MOLE_TO_MOLS, "mole flow"); report["matched"].setdefault("mole flow", n[2])
            elif s.comp_molar_flows:
                s.molar_flow = sum(s.comp_molar_flows.values())
            cx = _find_components(out, COMP_X_KEYS)
            if cx:
                s.mole_fractions = cx[0]; report["matched"].setdefault("mole fractions", cx[2])
            elif s.comp_molar_flows and s.molar_flow:
                s.mole_fractions = {c: v / s.molar_flow for c, v in s.comp_molar_flows.items()}
            hf = _find_scalar(out, HFLOW_KEYS)
            hm = _find_scalar(out, HMASS_KEYS)
            hn = _find_scalar(out, HMOLAR_KEYS)
            if hf and s.mass_flow:
                s.h = _conv(hf[0], hf[1], HFLOW_TO_KW, "enthalpy flow") / s.mass_flow
                report["matched"].setdefault("enthalpy", hf[2])
            elif hm:
                s.h = _conv(hm[0], hm[1], MASS_H_TO_KJKG, "mass enthalpy"); report["matched"].setdefault("enthalpy", hm[2])
            elif hn and s.molar_flow and s.mass_flow:
                s.h = (_conv(hn[0], hn[1], MOLAR_H_TO_KJKMOL, "molar enthalpy") * (s.molar_flow / 1000)
                       / s.mass_flow)
                report["matched"].setdefault("enthalpy", hn[2])
        except ValueError as exc:
            report["units_problems"].append(f"{sname}: {exc}")
            continue
        streams[sname] = s
        report["streams_read"] += 1

    units: dict[str, Unit] = {}
    energy: dict[str, EnergyStream] = {}
    for bname, bd in raw.get("blocks", {}).items():
        btype = str(bd.get("type") or "").strip().upper()
        kind = ASPEN_KIND.get(btype, "Unknown")
        if kind == "Unknown":
            report["unknown_block_types"].append(f"{bname} ({btype or 'no type'})")
        u = Unit(id=bname, tag=bname, kind=kind, source_type=btype)
        for port, snames in (bd.get("ports") or {}).items():
            pu = port.upper()
            for sn in snames or []:
                if sn not in streams:
                    continue
                if "(OUT)" in pu or pu.endswith("OUT"):
                    u.outlets.append(sn)
                elif "(IN)" in pu or pu.endswith("IN"):
                    u.inlets.append(sn)
        if kind == "Heater" and len(u.inlets) == 1 and len(u.outlets) == 1:
            ti, to = streams[u.inlets[0]].T, streams[u.outlets[0]].T
            if ti is not None and to is not None and to < ti:
                u.kind = "Cooler"
        # duties and work: sum every recognised duty variable (each counted once)
        out = bd.get("output", {}) or {}
        found = False
        for key, sign in ([] if kind in ("Mixer", "Splitter", "Valve") else DUTY_KEYS):   # adiabatic by design
            hit = _find_scalar(out, [key])
            if not hit:
                continue
            if not (hit[1] or "").strip() and abs(hit[0]) < 1e-12:
                q = 0.0                       # a zero duty needs no unit
            else:
              try:
                q = sign * _conv(hit[0], hit[1], HFLOW_TO_KW, f"{bname} {key}")
              except ValueError as exc:
                report["units_problems"].append(str(exc))
                continue
            eid = f"{bname}:{key}"
            energy[eid] = EnergyStream(eid, f"{bname} {key}", abs(q))
            (u.energy_in if q >= 0 else u.energy_out).append(eid)
            found = True
            if key in ("QNET", "QCALC", "DUTY", "HDUTY", "WNET", "NET_WORK"):
                break   # these are already net totals
        u.duty_known = found or kind in ("Mixer", "Splitter", "Valve")
        if not found and kind not in ("Mixer", "Splitter", "Valve"):
            report["blocks_without_duty"].append(bname)
        units[bname] = u

    pm = _find_text(next(iter(raw.get("properties", {}).values()), {}) or {},
                     ["GBASEOPSET", "OPSETNAME", "BASE_METHOD", "OPSET"])
    if pm is None:
        for d in raw.get("properties", {}).values():
            pm = _find_text(d or {}, ["GBASEOPSET", "OPSETNAME", "BASE_METHOD", "OPSET"])
            if pm:
                break
    # Aspen's run-status node also holds the user name and computer name, so it is not shown.
    report["status_text"] = ""
    compounds = sorted({c for s in streams.values() for c in s.mole_fractions} |
                       {c for s in streams.values() for c in s.comp_molar_flows})
    fs = Flowsheet(name=name or raw.get("file", "Aspen Plus file").rsplit(".", 1)[0],
                   property_packages=[pm.upper() if pm else "Unknown"], compounds=compounds, streams=streams,
                   energy_streams=energy, units=units, simulator="Aspen Plus", duties_known=True,
                   enthalpy_basis="Aspen Plus elements reference (includes heat of formation)")
    return fs, report
