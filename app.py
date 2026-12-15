"""Dr. Check - AI simulation audit assistant (Streamlit interface).

Run:  streamlit run app.py
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

import pandas as pd
import streamlit as st

from simaudit.aspen import KIND_CHOICES, PROPERTY_METHODS, block_table, load_aspen, parse_inp
from simaudit.audit import CATEGORIES, audit, category_of
from simaudit.drcheck_json import load_drcheck_json
from simaudit.explain import EXPLAIN, GENERAL_REFLECTION
from simaudit.agent import chat_reply, load_config, run_agent
from simaudit.parser import Flowsheet, load_dwsim

MAX_AGENT_RUNS = 10  # per browser session, protects the API budget
MAX_CHAT_QUESTIONS = 20

SAMPLES = Path(__file__).parent / "samples"
SEV_ICON = {"critical": "🔴", "warning": "🟠", "info": "🔵", "ok": "🟢"}
SEV_COLOR = {"critical": "#f4c7c3", "warning": "#fde2b8", "info": "#d6e6f8", "ok": "#d4edda"}

ASSETS = Path(__file__).parent / "assets"
LOGO = ASSETS / "logo_wide.png"
ICON = ASSETS / "icon.png"
MASCOT = ASSETS / "mascot"
st.set_page_config(page_title="Dr. Check: simulation audit", page_icon=str(ICON) if ICON.exists() else "👁",
                   layout="wide")

st.markdown("""
<style>
/* Brand styling from the Dr. Check design file: heavy geometric caps, light-blue speech bubbles,
   letter-spaced grey captions, eye-blue accents. Montserrat is the closest free web font. */
@import url('https://fonts.googleapis.com/css2?family=Montserrat:wght@600;800;900&display=swap');
h1, h2, h3, .dc-bubble, .dc-step, .dc-brand { font-family:'Montserrat', 'Arial Black', sans-serif !important; }
h1, h2 { font-weight:900 !important; letter-spacing:0.01em; }
h3 { font-weight:800 !important; }
.dc-brand { font-weight:600; font-size:0.8rem; letter-spacing:0.16em; text-transform:uppercase; color:#B6B6B6; }
.dc-bubble { background:#D8EAF6; border-radius:40px; padding:22px 34px; display:inline-block; position:relative;
  font-weight:900; font-size:1.55rem; letter-spacing:0.03em; color:#000000; text-transform:uppercase; }
.dc-bubble:before { content:""; position:absolute; left:-18px; bottom:18px; border-width:12px 22px 12px 0;
  border-style:solid; border-color:transparent #D8EAF6 transparent transparent; }
.dc-bubble small { display:block; text-transform:none; font-family:'Source Sans Pro', sans-serif; font-weight:500;
  font-size:1.0rem; letter-spacing:0; color:#33465A; margin-top:6px; }
.dc-bubble.crit { background:#FBE3E1; } .dc-bubble.crit:before { border-right-color:#FBE3E1; }
.dc-bubble.warn { background:#FFF0D6; } .dc-bubble.warn:before { border-right-color:#FFF0D6; }
.dc-bubble.ok { background:#E3F7FA; } .dc-bubble.ok:before { border-right-color:#E3F7FA; }
.dc-step { font-size:2rem; font-weight:900; color:#1C7FA0; line-height:1; }
div[data-testid="stImage"] img { background:transparent; }
</style>
""", unsafe_allow_html=True)


def mascot(name: str):
    path = MASCOT / f"{name}.png"
    return str(path) if path.exists() else None


def bubble(text: str, sub: str = "", kind: str = "") -> None:
    sub_html = f"<small>{sub}</small>" if sub else ""
    st.markdown(f'<div class="dc-bubble {kind}">{text}{sub_html}</div>', unsafe_allow_html=True)


EXPORTER_DIR = Path(__file__).parent / "exporter"
CAN_RUN_ASPEN = os.name == "nt" and (EXPORTER_DIR / "drcheck_export.ps1").exists()


@st.cache_data(show_spinner=False)
def exporter_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(EXPORTER_DIR.glob("*")):
            if f.is_file():
                z.write(f, f.name)
    return buf.getvalue()


def convert_with_local_aspen(data: bytes, filename: str) -> bytes:
    """Only on a Windows computer with Aspen Plus: run the exporter on an uploaded .apw/.bkp file."""
    with tempfile.TemporaryDirectory() as tmp:
        sim = Path(tmp) / Path(filename).name
        sim.write_bytes(data)
        proc = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                               str(EXPORTER_DIR / "drcheck_export.ps1"), str(sim)],
                              capture_output=True, text=True, timeout=600)
        out = sim.with_suffix(".drcheck.json")
        if not out.exists():
            raise RuntimeError((proc.stdout + proc.stderr)[-1500:] or "The exporter produced no file.")
        return out.read_bytes()



# ---------------------------------------------------------------- loading
@st.cache_data(show_spinner=False)
def load_dwsim_bytes(data: bytes, name: str):
    with tempfile.NamedTemporaryFile(suffix=".dwxmz", delete=False) as tmp:
        tmp.write(data)
    return load_dwsim(tmp.name, name=name)


ASPEN_SAMPLES = SAMPLES / "aspen"

# ---------------------------------------------------------------- sidebar
with st.sidebar:
    if LOGO.exists():
        st.image(str(LOGO), use_container_width=True)
    else:
        st.title("Dr. Check")
    st.caption("AI assistant that catches process simulations that look right but aren't.")
    mode = st.radio("Mode", ["Lecturer review", "Student self-check"],
                    help="Lecturer mode shows full evidence and suggested actions. "
                         "Student mode gives hints and reflection questions instead of answers.")
    st.divider()
    simulator = st.radio("Simulator", ["Aspen Plus", "DWSIM"], horizontal=True)
    source = st.radio("Simulation file", ["Upload", "Sample case"], horizontal=True)
    file_bytes = file_name = inp_text = None
    pm_choice = "Unknown"
    if simulator == "Aspen Plus":
        if source == "Upload":
            aspen_types = ["xlsx", "xls", "csv", "json", "apw", "bkp"]
            up = st.file_uploader("Aspen Plus results", type=aspen_types,
                                  help="Best: the .drcheck.json file from the Dr. Check exporter (made from your "
                                       ".apw or .bkp). Also accepted: a Stream Summary exported to Excel.")
            inp = st.file_uploader("Input file (.inp, optional)", type=["inp"],
                                   help="File > Export > Input file. Gives the property method and block types.")
            if up:
                file_bytes, file_name = up.getvalue(), up.name
            if inp:
                inp_text = inp.getvalue().decode("utf-8", errors="replace")
        else:
            picks = sorted([p.name for p in ASPEN_SAMPLES.glob("*.xlsx")] + [p.name for p in ASPEN_SAMPLES.glob("*.drcheck.json")])
            pick = st.selectbox("Sample", picks)
            if pick:
                file_bytes, file_name = (ASPEN_SAMPLES / pick).read_bytes(), pick
                inp_path = ASPEN_SAMPLES / (pick.split(".")[0] + ".inp") if pick.endswith(".xlsx") else Path("-")
                if inp_path.exists():
                    inp_text = inp_path.read_text()
        detected = parse_inp(inp_text)["property_method"] if inp_text else None
        options = PROPERTY_METHODS if not detected or detected in PROPERTY_METHODS else PROPERTY_METHODS + [detected]
        with st.expander("Have an .apw or .bkp file?"):
            st.markdown("Opening an Aspen file needs Aspen Plus, so this happens on **your** computer:\n"
                        "1. Download the exporter and unzip it.\n"
                        "2. Drag your `.apw` or `.bkp` onto **Export for Dr. Check.bat**.\n"
                        "3. Upload the `.drcheck.json` file it creates here.")
            st.download_button("Download the Dr. Check exporter", exporter_zip(),
                               file_name="DrCheck_exporter.zip", mime="application/zip")
            if CAN_RUN_ASPEN:
                st.caption("Running on Windows: you can also upload the .apw or .bkp directly.")
        pm_choice = st.selectbox("Property method", options,
                                 index=options.index(detected) if detected else 0,
                                 help="Read from the .inp file when given; otherwise choose it here.")
    else:
        if source == "Upload":
            up = st.file_uploader("DWSIM file (.dwxmz)", type=["dwxmz"])
            if up:
                file_bytes, file_name = up.getvalue(), up.name
        else:
            picks = sorted(p.name for p in SAMPLES.glob("*.dwxmz"))
            pick = st.selectbox("Sample", picks)
            if pick:
                file_bytes, file_name = (SAMPLES / pick).read_bytes(), pick
    brief = st.text_area("Design brief (optional)",
                         placeholder="e.g. Separate THF, ethyl acetate and water; products >= 99 mol%; 1 atm",
                         help="Recorded in the report. The AI agent (step 3) will check results against it.")

DEMOS = {
    "mea": ("DWSIM", SAMPLES / "MEA CO2 capture (Poorab Dhapa, FOSSEE).dwxmz", None),
    "aspen": ("Aspen Plus", ASPEN_SAMPLES / "Ethanol-water flash (synthetic, injected errors).xlsx",
              ASPEN_SAMPLES / "Ethanol-water flash (synthetic, injected errors).inp"),
    "clean": ("DWSIM", SAMPLES / "THF-EtOAc-water extractive distillation (Himisha Tapadiya, FOSSEE).dwxmz", None),
}
demo = st.session_state.get("demo")
if not file_bytes and demo in DEMOS and DEMOS[demo][1].exists():
    simulator, demo_path, demo_inp = DEMOS[demo]
    file_bytes, file_name = demo_path.read_bytes(), demo_path.name
    inp_text = demo_inp.read_text() if demo_inp and demo_inp.exists() else None
    if simulator == "Aspen Plus":
        pm_choice = parse_inp(inp_text)["property_method"] if inp_text else "Unknown"
    with st.sidebar:
        st.info(f"Demo case: **{Path(file_name).stem}**")
        if st.button("Close demo"):
            st.session_state.pop("demo", None)
            st.rerun()

if not file_bytes:
    m, b = st.columns([1, 4], vertical_alignment="center")
    if mascot("front"):
        m.image(mascot("front"), width=170)
    with b:
        bubble("What should I check for you?",
               "Upload an exported Aspen Plus or DWSIM simulation in the sidebar, or try a demo case below.")
    st.write("")
    c1, c2, c3 = st.columns(3)
    for col, (n, title, text) in zip((c1, c2, c3), [
        ("1", "Upload", "An Aspen Plus file through the Dr. Check exporter, an Aspen Stream Summary (Excel), or a DWSIM .dwxmz file."),
        ("2", "Dr. Check checks", "Mass, component and energy balances, physical bounds, property method and "
                                  "operating conditions, in the four steps lecturers use."),
        ("3", "Traceable report", "Every finding shows its formula and numbers. The AI agent explains them for "
                                  "a lecturer or a student."),
    ]):
        with col.container(border=True):
            st.markdown(f'<div class="dc-step">{n}</div>', unsafe_allow_html=True)
            st.markdown(f"**{title}**")
            st.caption(text)
    st.subheader("Try a demo case")
    d1, d2, d3 = st.columns(3)
    if d1.button("🔴 Published flowsheet, hidden errors", use_container_width=True):
        st.session_state["demo"] = "mea"; st.rerun()
    if d2.button("🟠 Aspen Plus, planted errors", use_container_width=True):
        st.session_state["demo"] = "aspen"; st.rerun()
    if d3.button("🟢 Clean distillation case", use_container_width=True):
        st.session_state["demo"] = "clean"; st.rerun()
    st.caption("Demo flowsheets: FOSSEE DWSIM Flowsheeting Project (credited authors) and synthetic Aspen Plus "
               "files made by the team. Please upload only non-confidential files without names or student IDs.")
    st.stop()

display_name = Path(file_name).stem
if simulator == "Aspen Plus":
    ext = Path(file_name).suffix.lower()
    export_report = None
    try:
        if ext in (".apw", ".bkp"):
            if not CAN_RUN_ASPEN:
                if mascot("side"):
                    st.image(mascot("side"), width=100)
                bubble("I can't open .apw files here",
                       "Aspen files need Aspen Plus, which isn't on this server. Use the Dr. Check exporter "
                       "(sidebar: \"Have an .apw or .bkp file?\") and upload the .drcheck.json it makes.", "warn")
                st.stop()
            with st.spinner("Opening your file with Aspen Plus on this computer..."):
                file_bytes = convert_with_local_aspen(file_bytes, file_name)
            file_name, ext = Path(file_name).stem + ".drcheck.json", ".json"
        if ext == ".json":
            fs, export_report = load_drcheck_json(file_bytes, name=display_name.replace(".drcheck", ""))
            if not fs.streams:
                c1, c2 = st.columns([1, 5])
                with c1:
                    st.image(mascot("crying"), width=100)
                with c2:
                    bubble("I couldn't find any stream results in this file",
                           f"The exporter saved {export_report.get('streams_in_file', 0)} streams, "
                           f"{export_report.get('streams_with_values', 0)} of them with values, but none "
                           "matched the names Dr. Check looks for. Please send a screenshot of the box below "
                           "to the Dr. Check team.", "warn")
                with st.expander("What the exporter file contains", expanded=True):
                    for prob in export_report["units_problems"]:
                        st.warning(prob)
                    st.write(f"Example stream: **{export_report.get('sample_stream')}**")
                    st.json(export_report.get("sample_paths", {}), expanded=True)
                st.stop()
            if pm_choice and pm_choice != "Unknown":
                fs.property_packages = [pm_choice]
        else:
            fs = load_aspen(file_bytes, file_name, inp_text, pm_choice, name=display_name)
    except Exception as exc:  # show a readable message instead of a stack trace
        st.error(f"Could not read this file: {exc}")
        st.stop()
    unknown = any(u.kind == "Unknown" for u in fs.units.values())
    with st.expander("Blocks: check the detected types" + ("  ⚠️ some types unknown" if unknown else ""),
                     expanded=unknown):
        st.caption("The stream summary does not say what each block is. Types come from the .inp file, "
                   "the block name, or the connections. Correct any wrong type; the checks update.")
        edited = st.data_editor(
            block_table(fs), hide_index=True, use_container_width=True,
            disabled=["Block", "Aspen type", "Inlets", "Outlets"],
            column_config={"Type used": st.column_config.SelectboxColumn(options=KIND_CHOICES, required=True)})
    kinds = dict(zip(edited["Block"], edited["Type used"]))
    if export_report is None:
        fs = load_aspen(file_bytes, file_name, inp_text, pm_choice, block_kinds=kinds, name=display_name)
    else:
        for u in fs.units.values():
            if kinds.get(u.tag) and kinds[u.tag] != "Unknown":
                u.kind = kinds[u.tag]
        with st.expander("Exporter file: what Dr. Check read (beta)", expanded=bool(
                export_report["units_problems"] or export_report["unknown_block_types"])):
            st.write(f"Streams read: **{export_report['streams_read']}**"
                     + (f" · skipped (heat/work or unsolved): {', '.join(export_report['streams_skipped'])}"
                        if export_report["streams_skipped"] else ""))
            if export_report["blocks_without_duty"]:
                st.write("Blocks with no duty found (energy shown as implied duty): "
                         + ", ".join(export_report["blocks_without_duty"]))
            for prob in export_report["units_problems"] + [f"Unknown block type: {b}" for b in export_report["unknown_block_types"]]:
                st.warning(prob)
            if export_report.get("status_text"):
                st.caption(f"Aspen run status: {export_report['status_text']}")
            st.json(export_report["matched"], expanded=False)
else:
    fs = load_dwsim_bytes(file_bytes, display_name)

findings = audit(fs)
counts = Counter(f.severity for f in findings)
student = mode == "Student self-check"

# ---------------------------------------------------------------- header
st.header(fs.name)
st.caption(f"{fs.simulator} · enthalpy basis: {fs.enthalpy_basis}"
           + ("" if fs.duties_known else " · no duties in this export: adiabatic units are balanced, "
                                          "other units show their implied duty"))
mood = "angry" if counts["critical"] else "side" if counts["warning"] else "happy"
top, _seen = [], set()
for _f in findings:  # most serious first, one card per unit/stream
    if _f.severity in ("critical", "warning") and _f.target not in _seen:
        top.append(_f); _seen.add(_f.target)


def _where(f) -> str:
    return "the plant-wide mass balance" if f.target == "PLANT" else f.target
m_col, v_col = st.columns([1, 7], vertical_alignment="center")
if mascot(mood):
    m_col.image(mascot(mood), width=120)
with v_col:
    if counts["critical"]:
        bubble(f"I found {counts['critical']} critical issue{'s' if counts['critical'] != 1 else ''}!",
               f"Don't trust these results yet. Start with {_where(top[0])}." if top else "", "crit")
    elif counts["warning"]:
        bubble(f"{counts['warning']} thing{'s' if counts['warning'] != 1 else ''} need{'' if counts['warning'] != 1 else 's'} a closer look",
               "No physics errors, but some choices need a justification.", "warn")
    else:
        bubble("Looks fine to me!", "No critical issues or warnings from the automated checks.", "ok")

plant = next((f for f in findings if f.check == "plant_balance"), None)
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Critical", counts["critical"])
c2.metric("Warnings", counts["warning"])
c3.metric("Plant mass balance error", f"{plant.evidence['rel_error']*100:.2f}%" if plant else "n/a")
c4.metric("Property package", ", ".join(fs.property_packages))
c5.metric("Units / streams", f"{len(fs.units)} / {len(fs.streams)}")

if top:
    st.markdown("**Start here**")
    cols = st.columns(min(3, len(top)))
    for col, f in zip(cols, top[:3]):
        with col.container(border=True):
            st.markdown(f"{SEV_ICON[f.severity]} **{'Plant-wide balance' if f.target == 'PLANT' else f.target}** · {category_of(f)}")
            msg = f.message if len(f.message) <= 160 else f.message[:157] + "..."
            st.caption(msg)
    st.write("")

tab_find, tab_agent, tab_chat, tab_flow, tab_streams, tab_report = st.tabs(
    ["Findings", "👁 Dr. Check's review", "💬 Ask Dr. Check", "Flowsheet", "Streams", "Report"])


# ---------------------------------------------------------------- findings
def render_finding(f):
    e = EXPLAIN.get(f.check, {})
    with st.expander(f"{SEV_ICON[f.severity]} **{f.target}** - {f.message}",
                     expanded=f.severity == "critical"):
        if student:
            st.markdown(f"**Hint:** {e.get('hint', '')}")
            st.markdown(f"**Think about:** {e.get('reflect', '')}")
            st.caption(f"Why this matters: {e.get('why', '')}")
            if f.severity in ("critical", "warning"):
                st.text_area("Your explanation", key=f"ans-{f.check}-{f.target}-{f.message[:20]}",
                             placeholder="Write how you would fix or justify this...")
        else:
            st.markdown(f"**Why it matters:** {e.get('why', '')}")
            st.markdown(f"**Suggested action:** {e.get('action', '')}")
        st.markdown("**Basis (how this was checked):**")
        st.code(f.basis or "-", language=None)
        if f.evidence:
            st.markdown("**Evidence (computed from the file):**")
            st.json(f.evidence, expanded=False)


with tab_find:
    show = st.multiselect("Show severities", ["critical", "warning", "info", "ok"],
                          default=["critical", "warning", "info"])
    for cat in list(CATEGORIES) + ["Other"]:
        items = [f for f in findings if category_of(f) == cat and f.severity in show]
        n_all = Counter(f.severity for f in findings if category_of(f) == cat)
        if not n_all:
            continue
        badge = " ".join(f"{SEV_ICON[s]} {n_all[s]}" for s in ["critical", "warning", "info", "ok"] if n_all[s])
        st.subheader(f"{cat}  ·  {badge}")
        if not items:
            st.caption("Nothing at the selected severities.")
        for f in items:
            render_finding(f)

    st.info("For a case-specific explanation that connects these findings, open the **👁 Dr. Check's review** tab.")

    if student:
        st.divider()
        st.subheader("Before you submit: engineering significance")
        st.caption("Lecturers look for these in every report.")
        for i, q in enumerate(GENERAL_REFLECTION):
            st.checkbox(q, key=f"refl-{i}")



# ---------------------------------------------------------------- AI agent
def _agent_key() -> str:
    h = hashlib.sha1(file_bytes)
    h.update((mode + "|" + brief + "|" + json.dumps({u.tag: u.kind for u in fs.units.values()})).encode())
    return h.hexdigest()


def _secrets():
    try:
        return st.secrets
    except Exception:
        return None


with tab_agent:
    cfg = load_config(_secrets())
    st.markdown("Dr. Check (the AI agent) reads the rule-based findings, decides what to investigate, calls the same "
                "Python tools to trace causes through connected units, and writes a review. "
                "**It never calculates**: every number it writes must come from a tool result, and the app "
                "checks this below.")
    if cfg is None:
        st.warning("Dr. Check's AI review is not configured. The rule-based findings in the other tabs still work.")
        st.markdown("To enable it, create `.streamlit/secrets.toml` next to `app.py` with:")
        st.code('OPENROUTER_API_KEY = "sk-or-..."\nOPENROUTER_MODEL = "qwen/qwen4-35b-a3b"', language="toml")
    else:
        report_text = st.text_area(
            "Report text (optional)", height=120,
            placeholder="Paste the results/discussion section of the report. Dr. Check checks its claims "
                        "against the stream data.",
            help="Remove names and student IDs first.")
        st.caption(f"Model: `{cfg['model']}` · only stream data, findings, the brief and this text are "
                   "sent; the simulation file itself is not uploaded to the model.")
        runs = st.session_state.setdefault("agent_runs", 0)
        key = _agent_key() + hashlib.sha1(report_text.encode()).hexdigest()
        left = MAX_AGENT_RUNS - runs
        clicked = st.button("Ask Dr. Check to review", type="primary", disabled=left <= 0,
                            help=f"{left} run(s) left in this session.")
        if left <= 0:
            st.caption("Run limit for this session reached (protects the API budget).")
        if clicked:
            st.session_state["agent_runs"] = runs + 1
            with st.status("Dr. Check is reviewing the simulation...", expanded=True) as status:
                def show(step):
                    arg = ", ".join(f"{k}={v}" for k, v in step.args.items())
                    st.write(f"🔧 `{step.tool}({arg})`")
                result = run_agent(fs, cfg, mode=mode, brief=brief, report_text=report_text,
                                   findings=findings, on_step=show)
                status.update(label="Review finished" if not result.error else "Dr. Check could not finish",
                              state="complete" if not result.error else "error", expanded=False)
            st.session_state["agent_result"] = (key, result)

        saved = st.session_state.get("agent_result")
        if saved and saved[0] == key:
            result = saved[1]
            if result.error:
                if mascot("crying"):
                    st.image(mascot("crying"), width=80)
                st.error(f"Dr. Check could not finish: {result.error}")
                st.caption("Common causes: free-tier rate limit (wait a minute), wrong model ID, or no "
                           "internet. The rule-based findings are unaffected.")
            if result.review:
                if result.numbers_unverified:
                    st.warning(f"Number check: {len(result.numbers_unverified)} of {result.numbers_checked} "
                               f"numbers in this review were **not found** in any tool result: "
                               f"{', '.join(result.numbers_unverified)}. Treat them with caution.")
                elif result.numbers_checked:
                    st.success(f"Number check: all {result.numbers_checked} numbers in this review were "
                               "traced to tool results.")
                with st.container(border=True):
                    st.markdown(result.review)
                st.caption("Reviewer sign-off: Dr. Check's review supports, and does not replace, your "
                           "engineering judgment.")
            with st.expander(f"Dr. Check's steps ({len(result.steps)} tool calls · {result.seconds:.0f} s · "
                             f"{result.tokens_in + result.tokens_out:,} tokens)"):
                for i, stp in enumerate(result.steps, 1):
                    arg = ", ".join(f"{k}={v}" for k, v in stp.args.items())
                    st.markdown(f"**{i}. `{stp.tool}({arg})`**")
                    st.json(stp.result, expanded=False)


# ---------------------------------------------------------------- chat
with tab_chat:
    cfg_chat = load_config(_secrets())
    if cfg_chat is None:
        st.warning("Chat needs the AI to be configured (see the Dr. Check's review tab).")
    else:
        chat_key = "chat-" + _agent_key()
        history = st.session_state.setdefault(chat_key, [])
        asked = st.session_state.setdefault("chat_count", 0)
        st.caption("Ask follow-up questions about this simulation, for example: *Why is MIX-2 flagged?*, "
                   "*Is NRTL suitable here?*, *Which stream should I check first?* "
                   "Dr. Check looks numbers up with the same tools and never calculates them itself.")
        if st.button("Clear chat", disabled=not history):
            st.session_state[chat_key] = []
            st.rerun()
        box = st.container(height=520)
        with box:
            if not history:
                with st.chat_message("assistant", avatar=mascot("front")):
                    st.markdown("Hi, I'm Dr. Check. Ask me anything about this simulation's results.")
            for m in history:
                with st.chat_message(m["role"], avatar=mascot("front") if m["role"] == "assistant" else None):
                    st.markdown(m["content"])
                    if m.get("note"):
                        st.caption(m["note"])
        left_q = MAX_CHAT_QUESTIONS - asked
        q = st.chat_input("Ask Dr. Check about this simulation" if left_q > 0 else "Question limit reached",
                          disabled=left_q <= 0)
        if q:
            st.session_state["chat_count"] = asked + 1
            saved_review = st.session_state.get("agent_result")
            review_text = saved_review[1].review if saved_review and saved_review[0].startswith(_agent_key()) else ""
            with box:
                with st.chat_message("user"):
                    st.markdown(q)
                with st.chat_message("assistant", avatar=mascot("front")):
                    with st.spinner("Dr. Check is looking..."):
                        r = chat_reply(fs, cfg_chat, history, q, mode=mode, brief=brief, review=review_text,
                                       findings=findings)
                    answer = r.review or f"Sorry, I couldn't answer: {r.error}"
                    st.markdown(answer)
                    note = (f"Looked up: {', '.join(s.tool for s in r.steps)}" if r.steps else "")
                    if r.numbers_unverified:
                        note += (" · " if note else "") + ("Not traced to tool results: "
                                                            + ", ".join(r.numbers_unverified))
                    if note:
                        st.caption(note)
            history += [{"role": "user", "content": q}, {"role": "assistant", "content": answer, "note": note}]

# ---------------------------------------------------------------- flowsheet
def worst_by_target(findings):
    worst = {}
    order = {"critical": 0, "warning": 1, "info": 2, "ok": 3}
    for f in findings:
        if f.target not in worst or order[f.severity] < order[worst[f.target]]:
            worst[f.target] = f.severity
    return worst


def flowsheet_dot(fs: Flowsheet, worst: dict) -> str:
    lines = ['digraph G { rankdir=TB; nodesep=0.4; ranksep=0.35; bgcolor="transparent"; node [fontname="Helvetica", fontsize=12];',
             'edge [fontname="Helvetica", fontsize=10, color="#888888"];']
    produced = {o for u in fs.units.values() for o in u.outlets}
    consumed = {i for u in fs.units.values() for i in u.inlets}
    for uid, u in fs.units.items():
        sev = worst.get(u.tag, "ok")
        shape = "ellipse" if u.kind in ("Recycle", "EnergyRecycle") else "box"
        lines.append(f'"{uid}" [label="{u.tag}\\n{u.kind}", shape={shape}, style="rounded,filled", '
                     f'fillcolor="{SEV_COLOR.get(sev, "#ffffff")}"];')
    for sid, s in fs.streams.items():
        sev = worst.get(s.tag)
        color = {"critical": "#c0392b", "warning": "#d68910"}.get(sev, "#888888")
        src = next((uid for uid, u in fs.units.items() if sid in u.outlets), None)
        dsts = [uid for uid, u in fs.units.items() if sid in u.inlets]
        if src is None and sid in consumed:
            lines.append(f'"in_{sid}" [label="{s.tag}", shape=plaintext];')
            src = f"in_{sid}"
        if not dsts and sid in produced:
            lines.append(f'"out_{sid}" [label="{s.tag}", shape=plaintext];')
            dsts = [f"out_{sid}"]
        for d in dsts:
            if src:
                lines.append(f'"{src}" -> "{d}" [label="{s.tag}", color="{color}", fontcolor="{color}"];')
    lines.append("}")
    return "\n".join(lines)


with tab_flow:
    worst = worst_by_target(findings)
    st.caption("Units are coloured by their most serious finding: red critical, orange warning, "
               "blue info, green ok.")
    st.graphviz_chart(flowsheet_dot(fs, worst), use_container_width=True)
    T = {sid: s.tag for sid, s in fs.streams.items()}
    E = {eid: e.tag for eid, e in fs.energy_streams.items()}
    st.dataframe(pd.DataFrame([{
        "Unit": u.tag, "Type": u.kind, "Inlets": ", ".join(T[i] for i in u.inlets),
        "Outlets": ", ".join(T[o] for o in u.outlets),
        "Duty in (kW)": round(sum(fs.energy_streams[e].duty for e in u.energy_in), 2) if u.energy_in else None,
        "Duty out (kW)": round(sum(fs.energy_streams[e].duty for e in u.energy_out), 2) if u.energy_out else None,
        "Status": SEV_ICON[worst.get(u.tag, "ok")],
    } for u in fs.units.values()]), hide_index=True, use_container_width=True)


# ---------------------------------------------------------------- streams
with tab_streams:
    flagged = {f.target for f in findings if f.severity in ("critical", "warning")}
    rows = []
    for s in fs.streams.values():
        row = {"Stream": s.tag,
               "T (°C)": None if s.T is None else round(s.T - 273.15, 2),
               "P (bar)": None if s.P is None else round(s.P / 1e5, 4),
               "Mass flow (kg/h)": None if s.mass_flow is None else round(s.mass_flow * 3600, 3),
               "Molar flow (kmol/h)": None if s.molar_flow is None else round(s.molar_flow * 3.6, 4),
               "Vapour fraction": None if s.vapor_fraction is None else round(s.vapor_fraction, 4),
               "Enthalpy flow (kW)": None if s.enthalpy_flow is None else round(s.enthalpy_flow, 2),
               "Flag": "⚠️" if s.tag in flagged else ""}
        for c in fs.compounds:
            row[f"x {c}"] = round(s.mole_fractions.get(c, 0.0), 5)
        rows.append(row)
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
    st.caption("Values read directly from the simulation file (DWSIM SI units converted for display).")


# ---------------------------------------------------------------- report
def build_report() -> str:
    lines = [f"# Dr. Check audit report: {fs.name}", "",
             f"- Mode: {mode}", f"- Property package: {', '.join(fs.property_packages)}",
             f"- Compounds: {', '.join(fs.compounds)}",
             f"- Units / streams: {len(fs.units)} / {len(fs.streams)}",
             f"- Findings: {counts['critical']} critical, {counts['warning']} warning, "
             f"{counts['info']} info, {counts['ok']} ok", ""]
    if brief:
        lines += ["## Design brief", "", brief, ""]
    for cat in list(CATEGORIES) + ["Other"]:
        items = [f for f in findings if category_of(f) == cat and f.severity != "ok"]
        if not items:
            continue
        lines += [f"## {cat}", ""]
        for f in items:
            e = EXPLAIN.get(f.check, {})
            lines += [f"### [{f.severity.upper()}] {f.target}", "", f.message, "",
                      f"- Basis: {f.basis}",
                      f"- {'Hint' if student else 'Suggested action'}: "
                      f"{e.get('hint' if student else 'action', '')}",
                      f"- Evidence: `{json.dumps(f.evidence, default=str)[:600]}`", ""]
    saved = st.session_state.get("agent_result")
    if saved and saved[0].startswith(_agent_key()) and saved[1].review:
        lines += ["## Dr. Check's review (AI agent)", "", f"_Model: {saved[1].model}_", "", saved[1].review, ""]
        if saved[1].numbers_unverified:
            lines += [f"_Number check: not traced to tool results: {', '.join(saved[1].numbers_unverified)}_", ""]
    lines += ["---", "Generated by Dr. Check, an AI simulation audit assistant. Automated checks support, and do not replace, "
              "engineering review."]
    return "\n".join(lines)


with tab_report:
    report = build_report()
    st.download_button("Download report (Markdown)", report, file_name=f"DrCheck_audit_{fs.name[:40]}.md")
    st.markdown(report)
