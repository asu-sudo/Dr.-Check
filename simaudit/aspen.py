"""Read an Aspen Plus Stream Summary (exported to Excel or CSV) into a Flowsheet.

How to export in Aspen Plus:  Results Summary > Streams > select all streams >
"Send to Excel" (or copy the table into Excel), then save as .xlsx.

A Stream Summary looks like this (rows = properties, columns = streams):

                      Units      FEED      S1       S2 ...
    From                                    B0       B1
    To                            B0        B1       B2
    Temperature       C          25        36.3     88
    Pressure          bar        1.5       1.4      1.4
    Molar Vapor Fraction         0         0        0.3
    Molar Enthalpy    kcal/mol   -64.0     ...
    Enthalpy Flow     Gcal/hr    ...
    Mole Flows        kmol/hr    100       120      120
      ETHANOL         kmol/hr    30        ...
      WATER           kmol/hr    70        ...
    Mole Fractions
      ETHANOL                    0.3       ...

Row names, units and which rows are present vary between Aspen versions and
user settings, so the reader matches rows by keyword and converts units.

The stream summary has no property method and no block types. They come from
the optional input file (.inp: File > Export > Input file), or from the user.
"""
from __future__ import annotations

import io
import re

import pandas as pd

from .parser import Flowsheet, Stream, Unit

# ----------------------------------------------------------------- unit conversion to SI-like base
T_TO_K = {"c": lambda v: v + 273.15, "k": lambda v: v, "f": lambda v: (v - 32) * 5 / 9 + 273.15,
          "r": lambda v: v * 5 / 9}
P_TO_PA = {"pa": 1, "n/sqm": 1, "kpa": 1e3, "mpa": 1e6, "bar": 1e5, "bara": 1e5, "atm": 101325,
           "psia": 6894.757, "psi": 6894.757, "mmhg": 133.322, "torr": 133.322, "kg/sqcm": 98066.5}
P_GAUGE = {"psig": (6894.757, 101325), "barg": (1e5, 101325), "kpag": (1e3, 101325)}
MASS_TO_KGS = {"kg/hr": 1 / 3600, "kg/h": 1 / 3600, "kg/sec": 1, "kg/s": 1, "kg/min": 1 / 60,
               "kg/day": 1 / 86400, "gm/sec": 1e-3, "g/s": 1e-3, "lb/hr": 0.45359237 / 3600,
               "tonne/hr": 1000 / 3600, "tons/hr": 907.185 / 3600, "tonne/day": 1000 / 86400}
MOLE_TO_MOLS = {"kmol/hr": 1000 / 3600, "kmol/h": 1000 / 3600, "kmol/sec": 1000, "kmol/s": 1000,
                "mol/sec": 1, "mol/s": 1, "mol/hr": 1 / 3600, "kmol/min": 1000 / 60,
                "lbmol/hr": 453.59237 / 3600, "kmol/day": 1000 / 86400}
MASS_H_TO_KJKG = {"kj/kg": 1, "j/kg": 1e-3, "mj/kg": 1e3, "kcal/kg": 4.1868, "cal/gm": 4.1868,
                  "cal/g": 4.1868, "btu/lb": 2.326}
MOLAR_H_TO_KJKMOL = {"kj/kmol": 1, "j/kmol": 1e-3, "kj/mol": 1e3, "j/mol": 1, "kcal/mol": 4186.8,
                     "cal/mol": 4.1868, "kcal/kmol": 4.1868, "btu/lbmol": 2.326}
HFLOW_TO_KW = {"kw": 1, "w": 1e-3, "watt": 1e-3, "mw": 1e3, "gcal/hr": 1e9 * 4.1868 / 3600 / 1e3,
               "mmkcal/hr": 1e9 * 4.1868 / 3600 / 1e3, "kcal/hr": 4.1868 / 3600, "cal/sec": 4.1868e-3,
               "kj/hr": 1 / 3600, "mj/hr": 1e3 / 3600, "gj/hr": 1e6 / 3600, "j/sec": 1e-3,
               "btu/hr": 2.9307107e-4, "mmbtu/hr": 293.07107}

# ----------------------------------------------------------------- Aspen block type -> internal kind
ASPEN_KIND = {
    "MIXER": "Mixer", "FSPLIT": "Splitter", "SSPLIT": "Splitter", "SEP": "ComponentSeparator",
    "SEP2": "ComponentSeparator", "HEATER": "Heater", "FLASH2": "Vessel", "FLASH3": "Vessel",
    "DECANTER": "Vessel", "PUMP": "Pump", "COMPR": "Compressor", "MCOMPR": "Compressor",
    "VALVE": "Valve", "HEATX": "HeatExchanger", "MHEATX": "HeatExchanger",
    "RSTOIC": "Reactor_Conversion", "RYIELD": "Reactor_Conversion", "REQUIL": "Reactor_Equilibrium",
    "RGIBBS": "Reactor_Gibbs", "RCSTR": "Reactor_CSTR", "RPLUG": "Reactor_PFR", "RBATCH": "Reactor_CSTR",
    "RADFRAC": "Column", "DSTWU": "Column", "DISTL": "Column", "EXTRACT": "Column",
    "ABSBR": "Column", "MULTIFRAC": "Column", "PETROFRAC": "Column", "SCFRAC": "Column",
}
KIND_CHOICES = ["Unknown", "Mixer", "Splitter", "ComponentSeparator", "Heater", "Cooler", "HeatExchanger",
                "Vessel", "Pump", "Compressor", "Valve", "Column", "Reactor_Conversion",
                "Reactor_Equilibrium", "Reactor_Gibbs", "Reactor_CSTR", "Reactor_PFR"]
PROPERTY_METHODS = ["Unknown", "NRTL", "NRTL-RK", "UNIQUAC", "UNIQ-RK", "WILSON", "UNIFAC", "PENG-ROB",
                    "PR-BM", "RK-SOAVE", "SRK", "IDEAL", "ELECNRTL", "ENRTL-RK", "STEAM-TA", "IAPWS-95"]

# ----------------------------------------------------------------- row recognition
SECTION_ROWS = {"mole flows": "n", "mole flow": "n", "mole fractions": "x", "mole frac": "x",
                "mass flows": "m", "mass flow": "m", "mass fractions": "w", "mass frac": "w"}
OTHER_PROPERTY_WORDS = [
    "temperature", "pressure", "vapor fraction", "vapor frac", "liquid fraction", "liquid frac",
    "solid fraction", "solid frac", "enthalpy", "entropy", "density", "volume", "average mw",
    "molecular weight", "phase", "substream", "description", "stream class", "relative error",
    "cost flow", "total flow", "from", "to", "viscosity", "heat capacity", "cp", "conductivity",
    "surface tension", "units", "stream name", "mixed", "ph", "*** ", "component", "flash",
]


def _num(v) -> float | None:
    if v is None or (isinstance(v, float) and v != v):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().replace(",", "")
    if t == "" or t.lower() in ("missing", "n/a", "na", "-", "<0.001"):
        return 0.0 if t == "<0.001" else None
    try:
        return float(t)
    except ValueError:
        return None


def _txt(v) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return ""
    return str(v).strip()


def _is_property(label: str) -> bool:
    l = label.lower()
    if l in SECTION_ROWS:
        return True
    return any(l == w or l.startswith(w + " ") or l.startswith(w) and w in ("*** ",)
               or (len(w) > 3 and w in l) for w in OTHER_PROPERTY_WORDS)


def _split_units(label: str) -> tuple[str, str]:
    """'Temperature C' or 'Temperature [C]' -> ('Temperature', 'C')."""
    m = re.match(r"^(.*?)[\s]*[\[(]([^\])]+)[\])]\s*$", label)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    parts = label.rsplit(" ", 1)
    if len(parts) == 2 and ("/" in parts[1] or parts[1].lower() in T_TO_K or parts[1].lower() in P_TO_PA
                            or parts[1].lower() in HFLOW_TO_KW):
        return parts[0].strip(), parts[1].strip()
    return label, ""


def read_table(data: bytes, filename: str) -> pd.DataFrame:
    """Return the sheet that holds the stream summary as a header-less DataFrame."""
    name = filename.lower()
    if name.endswith(".csv"):
        return pd.read_csv(io.BytesIO(data), header=None, dtype=object, skip_blank_lines=False)
    sheets = pd.read_excel(io.BytesIO(data), header=None, sheet_name=None, dtype=object)
    for df in sheets.values():
        col0 = df.iloc[:, :3].astype(str).apply(lambda c: c.str.strip().str.lower())
        if col0.apply(lambda c: c.str.startswith("temperature")).any().any():
            return df
    raise ValueError("No sheet with a 'Temperature' row was found. Is this an Aspen Plus stream summary?")


def parse_inp(text: str) -> dict:
    """Read property method, components and block types from an Aspen Plus .inp file."""
    out = {"property_method": None, "block_types": {}, "components": []}
    in_comp = False
    for raw in text.splitlines():
        line = raw.split(";")[0].rstrip()
        s = line.strip()
        if not s:
            continue
        up = s.upper()
        if re.match(r"^PROPERTIES\s+\S+", up) and not raw.startswith(" "):
            out["property_method"] = up.split()[1]
        m = re.match(r"^BLOCK\s+(\S+)\s+([A-Z0-9-]+)\s*$", up)
        if m and not raw.startswith(" "):
            out["block_types"][m.group(1)] = m.group(2)
        if up.startswith("COMPONENTS") and not raw.startswith(" "):
            in_comp = True
            continue
        if in_comp:
            if raw.startswith((" ", "\t")):
                out["components"].append(s.split()[0].upper())
            else:
                in_comp = False
    return out


def _infer_kind(block: str, n_in: int, n_out: int) -> str:
    b = block.upper()
    for key, kind in [("MIX", "Mixer"), ("SPLIT", "Splitter"), ("PUMP", "Pump"), ("COMP", "Compressor"),
                      ("VALV", "Valve"), ("FLASH", "Vessel"), ("FLSH", "Vessel"), ("HEATX", "HeatExchanger"),
                      ("HX", "HeatExchanger"), ("COOL", "Cooler"), ("COND", "Cooler"), ("HEAT", "Heater"),
                      ("REAC", "Reactor_Conversion"), ("RSTOIC", "Reactor_Conversion"),
                      ("RGIBBS", "Reactor_Gibbs"), ("RCSTR", "Reactor_CSTR"), ("CSTR", "Reactor_CSTR"),
                      ("RPLUG", "Reactor_PFR"), ("PFR", "Reactor_PFR"), ("COL", "Column"),
                      ("RADFRAC", "Column"), ("DIST", "Column"), ("ABS", "Column"), ("STRIP", "Column")]:
        if key in b:
            return kind
    if n_in > 1 and n_out == 1:
        return "Mixer"
    return "Unknown"


def load_aspen(data: bytes, filename: str, inp_text: str | None = None,
               property_method: str | None = None, block_kinds: dict[str, str] | None = None,
               name: str | None = None) -> Flowsheet:
    df = read_table(data, filename)
    rows = [[c for c in r] for r in df.itertuples(index=False)]

    # 1. locate the Temperature row, the label column and the units column
    t_row = lab_col = None
    for i, r in enumerate(rows):
        for j, c in enumerate(r[:3]):
            if _txt(c).lower().startswith("temperature"):
                t_row, lab_col = i, j
                break
        if t_row is not None:
            break
    if t_row is None:
        raise ValueError("No 'Temperature' row found.")
    nxt = _txt(rows[t_row][lab_col + 1]) if len(rows[t_row]) > lab_col + 1 else ""
    has_unit_col = _num(nxt) is None and nxt != ""
    first_data = lab_col + (2 if has_unit_col else 1)

    # 2. stream names: the nearest row above that has text in the data columns
    names_row = None
    n_numeric = len([c for c in rows[t_row][first_data:] if _num(c) is not None])
    name_labels = ("", "stream name", "streams", "stream", "name", "units", "stream id")
    for i in range(t_row - 1, -1, -1):
        cells = [_txt(c) for c in rows[i][first_data:]]
        lab = _txt(rows[i][lab_col]).lower()
        if lab not in name_labels:
            continue  # From, To, Phase, Description, Substream ... are not the names row
        if sum(1 for c in cells if c) >= max(1, n_numeric // 2):
            names_row = i
            break
    if names_row is None:
        raise ValueError("Could not find the row of stream names above 'Temperature'.")
    cols = [(j, _txt(rows[names_row][j])) for j in range(first_data, len(rows[names_row]))
            if _txt(rows[names_row][j])]

    # 3. walk the rows
    raw = {sname: {"x": {}, "w": {}, "n": {}, "m": {}} for _, sname in cols}
    frm, to = {}, {}
    section, section_units = None, ""
    for r in rows[names_row + 1:]:
        label_full = _txt(r[lab_col]) if len(r) > lab_col else ""
        if not label_full:
            continue
        units = _txt(r[lab_col + 1]) if has_unit_col and len(r) > lab_col + 1 else ""
        label, u2 = _split_units(label_full)
        units = units or u2
        l = label.lower()
        vals = {sname: (r[j] if j < len(r) else None) for j, sname in cols}

        if l == "from":
            frm = {k: _txt(v) for k, v in vals.items()}
            continue
        if l == "to":
            to = {k: _txt(v) for k, v in vals.items()}
            continue
        sec = next((code for key, code in SECTION_ROWS.items() if l == key or l.startswith(key + " ")), None)
        if sec:
            section, section_units = sec, units
            for k, v in vals.items():
                if _num(v) is not None:
                    raw[k][f"{sec}_total"] = (_num(v), units)
            continue
        if not _is_property(label) and section:
            comp = label_full.strip().upper()
            for k, v in vals.items():
                raw[k][section][comp] = (_num(v) or 0.0, units or section_units)
            continue
        section = None
        key = None
        if l.startswith("temperature"):
            key = "T"
        elif l.startswith("pressure"):
            key = "P"
        elif "vapor fraction" in l or "vapor frac" in l:
            key = "VF" if "mass" not in l else None
        elif l.startswith("molar enthalpy") or l == "enthalpy" and "mol" in units.lower():
            key = "h_molar"
        elif l.startswith("mass enthalpy"):
            key = "h_mass"
        elif l.startswith("enthalpy flow") or l == "enthalpy" and units.lower() in HFLOW_TO_KW:
            key = "H_flow"
        elif l.startswith("total flow"):
            ul = units.lower()
            key = "n_total" if "mol" in ul else "m_total" if ul in MASS_TO_KGS else None
        if key:
            for k, v in vals.items():
                if _num(v) is not None:
                    raw[k][key] = (_num(v), units)

    # 4. build streams in SI units
    def conv(entry, table, what):
        v, u = entry
        ul = u.lower().replace(" ", "")
        if what == "P" and ul in P_GAUGE:
            f, off = P_GAUGE[ul]
            return v * f + off
        if ul not in table:
            raise ValueError(f"Unsupported unit '{u}' for {what}. Please export in SI or MET units.")
        t = table[ul]
        return t(v) if callable(t) else v * t

    streams: dict[str, Stream] = {}
    for _, sname in cols:
        d = raw[sname]
        s = Stream(id=sname, tag=sname, calculated=True)
        if "T" in d:
            s.T = conv(d["T"], T_TO_K, "temperature")
        if "P" in d:
            s.P = conv(d["P"], P_TO_PA, "P")
        if "VF" in d:
            s.vapor_fraction = d["VF"][0]
        # component molar flows
        if d["n"]:
            s.comp_molar_flows = {c: conv(e, MOLE_TO_MOLS, "mole flow") for c, e in d["n"].items()}
        if "n_total" in d:
            s.molar_flow = conv(d["n_total"], MOLE_TO_MOLS, "mole flow")
        elif s.comp_molar_flows:
            s.molar_flow = sum(s.comp_molar_flows.values())
        if d["x"]:
            s.mole_fractions = {c: e[0] for c, e in d["x"].items()}
        elif s.comp_molar_flows and s.molar_flow:
            s.mole_fractions = {c: n / s.molar_flow for c, n in s.comp_molar_flows.items()}
        if not s.comp_molar_flows and s.mole_fractions and s.molar_flow:
            s.comp_molar_flows = {c: x * s.molar_flow for c, x in s.mole_fractions.items()}
        if "m_total" in d:
            s.mass_flow = conv(d["m_total"], MASS_TO_KGS, "mass flow")
        elif d["m"]:
            s.mass_flow = sum(conv(e, MASS_TO_KGS, "mass flow") for e in d["m"].values())
        # enthalpy: prefer the total enthalpy flow, then mass enthalpy, then molar enthalpy
        if "H_flow" in d and s.mass_flow:
            s.h = conv(d["H_flow"], HFLOW_TO_KW, "enthalpy flow") / s.mass_flow
        elif "h_mass" in d:
            s.h = conv(d["h_mass"], MASS_H_TO_KJKG, "mass enthalpy")
        elif "h_molar" in d and s.molar_flow and s.mass_flow:
            s.h = conv(d["h_molar"], MOLAR_H_TO_KJKMOL, "molar enthalpy") * (s.molar_flow / 1000) / s.mass_flow
        streams[sname] = s

    # 5. blocks from the From / To rows
    inp = parse_inp(inp_text) if inp_text else {"property_method": None, "block_types": {}, "components": []}
    units: dict[str, Unit] = {}
    for sname in streams:
        for blk, side in ((frm.get(sname, ""), "out"), (to.get(sname, ""), "in")):
            if not blk:
                continue
            u = units.setdefault(blk, Unit(id=blk, tag=blk, kind="Unknown"))
            (u.outlets if side == "out" else u.inlets).append(sname)
    for blk, u in units.items():
        atype = inp["block_types"].get(blk.upper(), "")
        u.source_type = atype
        if block_kinds and block_kinds.get(blk) and block_kinds[blk] != "Unknown":
            u.kind = block_kinds[blk]
        elif atype:
            u.kind = ASPEN_KIND.get(atype, "Unknown")
        else:
            u.kind = _infer_kind(blk, len(u.inlets), len(u.outlets))
        # Aspen HEATER blocks heat or cool: decide from the temperature change
        if u.kind == "Heater" and len(u.inlets) == 1 and len(u.outlets) == 1:
            ti, tout = streams[u.inlets[0]].T, streams[u.outlets[0]].T
            if ti is not None and tout is not None and tout < ti:
                u.kind = "Cooler"

    pm = property_method if property_method and property_method != "Unknown" else inp["property_method"]
    compounds = sorted({c for s in streams.values() for c in s.mole_fractions} |
                       {c for s in streams.values() for c in s.comp_molar_flows})
    return Flowsheet(name=name or filename.rsplit(".", 1)[0], property_packages=[pm or "Unknown"],
                     compounds=compounds, streams=streams, energy_streams={}, units=units,
                     simulator="Aspen Plus", duties_known=False,
                     enthalpy_basis="Aspen Plus elements reference (includes heat of formation)")


def block_table(fs: Flowsheet) -> pd.DataFrame:
    """Blocks with their detected type, for the user to confirm or correct."""
    return pd.DataFrame([{"Block": u.tag, "Aspen type": u.source_type or "-", "Type used": u.kind,
                          "Inlets": ", ".join(u.inlets), "Outlets": ", ".join(u.outlets)}
                         for u in fs.units.values()])
