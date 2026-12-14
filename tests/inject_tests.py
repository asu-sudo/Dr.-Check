"""Defect-injection test: plant marked-up numbers in correct flowsheets and see whether
Dr. Check's rule-based checks catch them. Clean copies measure false alarms.

Run from the repository folder:  python tests/inject_tests.py
"""
import io, random, sys, re, zipfile, glob, json
from collections import Counter, defaultdict
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from openpyxl import load_workbook
from simaudit.aspen import load_aspen
from simaudit.parser import load_dwsim
from simaudit.audit import audit

ASPEN = str(ROOT / 'samples/aspen/Ethanol-water flash (synthetic, clean)')
INP = open(ASPEN + '.inp').read()
BASE = open(ASPEN + '.xlsx', 'rb').read()

def flagged(findings):
    return [f for f in findings if f.severity in ('critical', 'warning')]

def aspen_case(edit, inp=INP):
    wb = load_workbook(io.BytesIO(BASE)); ws = wb.active
    names = [c.value for c in ws[1]][2:]
    col = {n: 3 + i for i, n in enumerate(names)}
    rows = {}
    for r in range(1, ws.max_row + 1):
        rows.setdefault(ws.cell(r, 1).value, []).append(r)
    edit(ws, col, rows)
    out = io.BytesIO(); wb.save(out)
    fs = load_aspen(out.getvalue(), 'case.xlsx', inp)
    return audit(fs)

INTERNAL = ['S1', 'S2', 'LIQ', 'BOTTOMS', 'RECYCLE', 'VAP']

def scale_flow(ws, col, rows, s, k):
    for r in range(1, ws.max_row + 1):
        if ws.cell(r, 2).value in ('kmol/hr', 'kg/hr'):
            ws.cell(r, col[s]).value *= k

DEFECTS = {
    'Flow of one stream marked up 1-20%': lambda rng: (lambda ws, col, rows: scale_flow(ws, col, rows, rng.choice(INTERNAL), 1 + rng.uniform(0.01, 0.20))),
    'Flow of one stream marked up 0.2-1% (subtle)': lambda rng: (lambda ws, col, rows: scale_flow(ws, col, rows, rng.choice(INTERNAL), 1 + rng.uniform(0.002, 0.01))),
    'Mole fraction edited (+0.02 to +0.30)': lambda rng: (lambda ws, col, rows, s=rng.choice(INTERNAL + ['FEED', 'PRODUCT']), d=rng.uniform(0.02, 0.30):
        ws.cell(rows['ETHANOL'][1], col[s]).__setattr__('value', ws.cell(rows['ETHANOL'][1], col[s]).value + d)),
    'Product purity raised, flows adjusted to balance': lambda rng: (lambda ws, col, rows, d=rng.uniform(0.02, 0.15): [
        ws.cell(rows['ETHANOL'][1], col['VAP']).__setattr__('value', ws.cell(rows['ETHANOL'][1], col['VAP']).value + d),
        ws.cell(rows['WATER'][1], col['VAP']).__setattr__('value', ws.cell(rows['WATER'][1], col['VAP']).value - d)]),
    'Enthalpy of a mixer/splitter stream edited 2-20%': lambda rng: (lambda ws, col, rows, s=rng.choice(['S1', 'RECYCLE', 'BOTTOMS']), k=1 + rng.choice([-1, 1]) * rng.uniform(0.02, 0.20):
        ws.cell(rows['Enthalpy Flow'][0], col[s]).__setattr__('value', ws.cell(rows['Enthalpy Flow'][0], col[s]).value * k)),
    'Pump outlet pressure set below inlet': lambda rng: (lambda ws, col, rows, p=rng.uniform(0.5, 1.3):
        ws.cell(rows['Pressure'][0], col['PRODUCT']).__setattr__('value', p)),
    'Heater outlet temperature edited below inlet': lambda rng: (lambda ws, col, rows, t=rng.uniform(15, 34):
        ws.cell(rows['Temperature'][0], col['S2']).__setattr__('value', t)),
}

def run_aspen(n=40, seed=1):
    res = {}
    for name, make in DEFECTS.items():
        rng = random.Random(seed); hits = 0
        for _ in range(n):
            if flagged(aspen_case(make(rng))):
                hits += 1
        res[name] = (hits, n)
    # wrong property methods
    hits = 0; methods = ['IDEAL', 'PENG-ROB', 'RK-SOAVE', 'SRK']
    for m in methods:
        if any(f.check == 'thermo_suitability' and f.severity in ('critical', 'warning') for f in aspen_case(lambda *a: None, INP.replace('PROPERTIES NRTL', f'PROPERTIES {m}'))):
            hits += 1
    res['Unsuitable property method (IDEAL, PR, RK-Soave, SRK)'] = (hits, len(methods))
    # clean copies with tiny rounding noise (as in real exports): false alarms
    rng = random.Random(seed); fa = 0; n_clean = 40
    for _ in range(n_clean):
        def noise(ws, col, rows):
            for r in range(5, ws.max_row + 1):
                for c in range(3, ws.max_column + 1):
                    v = ws.cell(r, c).value
                    if isinstance(v, float):
                        ws.cell(r, c).value = float(f"{v:.5g}")   # rounded to 5 significant figures
        if flagged(aspen_case(noise)):
            fa += 1
    res['Clean copies, values rounded to 5 significant figures (false alarms)'] = (fa, n_clean)
    return res

def dwsim_case(path, edit):
    with zipfile.ZipFile(path) as z:
        name = [n for n in z.namelist() if n.endswith('.xml')][0]; xml = z.read(name).decode('utf-8')
    xml = edit(xml)
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr(name, xml)
    tmp = str(ROOT / 'tests' / '_case.dwxmz'); open(tmp, 'wb').write(out.getvalue())
    return audit(load_dwsim(tmp))

def run_dwsim(n=30, seed=2):
    """Mark up the TOTAL mass flow (Mixture phase) of one stream in a real DWSIM file."""
    import xml.etree.ElementTree as ET
    results = {}
    for label, pattern in [('THF / EtOAc / water', 'THF*'), ('H2 from biogas', 'H2*')]:
        path = glob.glob(str(ROOT / 'samples' / f'{pattern}.dwxmz'))[0]
        with zipfile.ZipFile(path) as z:
            name = [x for x in z.namelist() if x.endswith('.xml')][0]; raw = z.read(name)
        base_flags = {(f.check, f.target) for f in flagged(audit(load_dwsim(path)))}
        root = ET.fromstring(raw)
        targets = []
        for obj in root.find('SimulationObjects'):
            if (obj.findtext('Type') or '').endswith('MaterialStream'):
                for ph in obj.find('Phases'):
                    if ph.findtext('ComponentName') == 'Mixture':
                        for blk in ph.findall('Properties'):
                            el = blk.find('massflow')
                            if el is not None and el.text and float(el.text) > 0:
                                targets.append(el)
        rng = random.Random(seed); hits = 0
        for _ in range(n):
            el = rng.choice(targets); old = el.text
            el.text = repr(float(old) * (1 + rng.uniform(0.01, 0.20)))
            out = io.BytesIO()
            with zipfile.ZipFile(out, 'w') as z:
                z.writestr(name, ET.tostring(root))
            open(str(ROOT / 'tests' / '_case.dwxmz'), 'wb').write(out.getvalue())
            new = {(f.check, f.target) for f in flagged(audit(load_dwsim(str(ROOT / 'tests' / '_case.dwxmz'))))}
            hits += bool(new - base_flags)
            el.text = old
        results[f'DWSIM {label}: one stream total mass flow marked up 1-20%'] = (hits, n)
    return results

if __name__ == '__main__':
    out = run_aspen(); out.update(run_dwsim())
    for k, v in out.items():
        print(f"{k:70} {v if isinstance(v, int) else f'{v[0]}/{v[1]}'}")
    json.dump(out, open(ROOT / 'tests' / 'inject_results.json', 'w'), indent=1)
