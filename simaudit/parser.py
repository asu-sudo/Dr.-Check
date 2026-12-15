"""Read a DWSIM .dwxmz file into plain Python objects.

DWSIM saves a flowsheet as a zip containing one XML file. Inside:
  SimulationObjects -> streams and unit operations, with calculated values
  GraphicObjects    -> user-visible names (tags) and the connections between objects
  PropertyPackages  -> the thermodynamic model(s) used

DWSIM stores values in SI-based units:
  temperature K, pressure Pa, mass flow kg/s, molar flow mol/s,
  specific enthalpy kJ/kg, energy stream flow kW.
"""
from __future__ import annotations

import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Stream:
    id: str
    tag: str
    calculated: bool
    T: float | None = None          # K
    P: float | None = None          # Pa
    mass_flow: float | None = None  # kg/s
    molar_flow: float | None = None # mol/s
    h: float | None = None          # kJ/kg
    vapor_fraction: float | None = None
    mole_fractions: dict[str, float] = field(default_factory=dict)
    comp_molar_flows: dict[str, float] = field(default_factory=dict)  # mol/s

    @property
    def enthalpy_flow(self) -> float | None:
        """Total enthalpy flow in kW (kg/s x kJ/kg)."""
        if self.mass_flow is None or self.h is None:
            return None
        return self.mass_flow * self.h


@dataclass
class EnergyStream:
    id: str
    tag: str
    duty: float  # kW


@dataclass
class Unit:
    id: str
    tag: str
    kind: str                        # e.g. Heater, Cooler, Reactor_Conversion
    inlets: list[str] = field(default_factory=list)       # material stream ids
    outlets: list[str] = field(default_factory=list)
    energy_in: list[str] = field(default_factory=list)    # energy stream ids
    energy_out: list[str] = field(default_factory=list)
    calculated: bool = True
    source_type: str = ""            # block type as named by the simulator, e.g. RADFRAC
    duty_known: bool = True          # False when this unit's heat/work duty is not in the export


@dataclass
class Flowsheet:
    name: str
    property_packages: list[str]
    compounds: list[str]
    streams: dict[str, Stream]
    energy_streams: dict[str, EnergyStream]
    units: dict[str, Unit]
    simulator: str = "DWSIM"
    duties_known: bool = True        # False when the export has no heat/work streams (Aspen stream summary)
    enthalpy_basis: str = "DWSIM ideal-gas reference (excludes heat of formation)"

    def stream_by_tag(self, tag: str) -> Stream:
        return next(s for s in self.streams.values() if s.tag == tag)


def _f(text: str | None) -> float | None:
    """Parse a DWSIM number; treat blanks and NaN as missing."""
    if text is None:
        return None
    try:
        v = float(text)
    except ValueError:
        return None
    return None if v != v else v  # NaN check


def _phase(stream_el: ET.Element, name: str) -> ET.Element | None:
    for ph in stream_el.find("Phases"):
        if ph.findtext("ComponentName") == name:
            return ph
    return None


def _props(phase_el: ET.Element) -> dict[str, float | None]:
    """A phase holds several <Properties> blocks; merge the non-empty ones."""
    out: dict[str, float | None] = {}
    for block in phase_el.findall("Properties"):
        for child in block:
            if child.tag != "Type":
                out[child.tag] = _f(child.text)
    return out


def _read_xml(path: Path) -> ET.Element:
    if path.suffix.lower() == ".xml":
        return ET.parse(path).getroot()
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.lower().endswith(".xml"))
        with z.open(name) as fh:
            return ET.parse(fh).getroot()


def load_dwsim(path: str | Path, name: str | None = None) -> Flowsheet:
    path = Path(path)
    root = _read_xml(path)

    # Object id -> user-visible tag, and connection info, from the graphics section.
    tags: dict[str, str] = {}
    graphics: dict[str, ET.Element] = {}
    for g in root.find("GraphicObjects"):
        oid = g.findtext("Name")
        tags[oid] = g.findtext("Tag") or oid
        graphics[oid] = g

    streams: dict[str, Stream] = {}
    energy: dict[str, EnergyStream] = {}
    units: dict[str, Unit] = {}

    for obj in root.find("SimulationObjects"):
        otype = obj.findtext("Type") or ""
        oid = obj.findtext("Name")
        tag = tags.get(oid, oid)
        calculated = (obj.findtext("Calculated") or "true").lower() == "true"

        if otype.endswith("MaterialStream"):
            s = Stream(id=oid, tag=tag, calculated=calculated)
            mix = _phase(obj, "Mixture")
            if mix is not None:
                p = _props(mix)
                s.T, s.P = p.get("temperature"), p.get("pressure")
                s.mass_flow, s.molar_flow = p.get("massflow"), p.get("molarflow")
                s.h = p.get("enthalpy")
                for comp in mix.find("Compounds"):
                    cname = comp.findtext("Name")
                    s.mole_fractions[cname] = _f(comp.findtext("MoleFraction")) or 0.0
                    s.comp_molar_flows[cname] = _f(comp.findtext("MolarFlow")) or 0.0
            vap = _phase(obj, "Vapor")
            if vap is not None:
                s.vapor_fraction = _props(vap).get("molarfraction")
            streams[oid] = s

        elif otype.endswith("EnergyStream"):
            energy[oid] = EnergyStream(oid, tag, _f(obj.findtext("EnergyFlow")) or 0.0)

        else:
            units[oid] = Unit(id=oid, tag=tag, kind=otype.split(".")[-1], calculated=calculated)

    # Wire up connections. Convention used here:
    #   energy stream on an input connector  -> energy INTO the unit (heater, pump)
    #   energy stream on the EnergyConnector -> energy OUT of the unit (cooler, condenser)
    for uid, u in units.items():
        g = graphics.get(uid)
        if g is None:
            continue
        for c in g.find("InputConnectors") if g.find("InputConnectors") is not None else []:
            src = c.attrib.get("AttachedFromObjID")
            if c.attrib.get("IsAttached") != "true" or not src:
                continue
            (u.energy_in if src in energy else u.inlets).append(src)
        for c in g.find("OutputConnectors") if g.find("OutputConnectors") is not None else []:
            dst = c.attrib.get("AttachedToObjID")
            if c.attrib.get("IsAttached") != "true" or not dst:
                continue
            (u.energy_out if dst in energy else u.outlets).append(dst)
        ec = g.find("EnergyConnector")
        if ec is not None:
            for c in ec:
                dst = c.attrib.get("AttachedToObjID")
                if c.attrib.get("IsAttached") == "true" and dst:
                    u.energy_out.append(dst)

    pps = [pp.findtext("Tag") or pp.findtext("Type") for pp in root.find("PropertyPackages")]
    compounds = sorted({c for s in streams.values() for c in s.mole_fractions})
    return Flowsheet(name or path.parent.name, pps, compounds, streams, energy, units)
