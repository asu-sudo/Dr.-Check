"""SimAudit LLM agent.

The agent never calculates. It plans which parts of the flowsheet to investigate,
calls the deterministic tools below, connects related findings, compares results
with the design brief, and writes an explanation. Every number it states must
come from a tool result; the app checks this after the review (verify_numbers).

Works with any OpenAI-compatible endpoint: OpenRouter (default), Alibaba Model
Studio, or a local model served by Ollama. Configure in .streamlit/secrets.toml:

    OPENROUTER_API_KEY = "sk-or-..."
    OPENROUTER_MODEL   = "qwen/qwen4-35b-a3b"
    # optional:
    # OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .audit import audit, category_of
from .checks import Finding
from .parser import Flowsheet

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
MAX_TOOL_CALLS = 8


# ------------------------------------------------------------------ configuration
def load_config(secrets=None) -> dict | None:
    """Read the API settings from Streamlit secrets (if given) or .streamlit/secrets.toml."""
    cfg: dict = {}
    try:
        if secrets is not None:
            cfg = {k: secrets[k] for k in secrets.keys()}
    except Exception:
        cfg = {}
    if not cfg:
        path = Path(".streamlit/secrets.toml")
        if path.exists():
            import tomllib
            try:
                cfg = tomllib.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return None
    if not cfg.get("OPENROUTER_API_KEY") or not cfg.get("OPENROUTER_MODEL"):
        return None
    return {"api_key": cfg["OPENROUTER_API_KEY"], "model": cfg["OPENROUTER_MODEL"],
            "base_url": cfg.get("OPENROUTER_BASE_URL", DEFAULT_BASE_URL)}


# ------------------------------------------------------------------ serialisation helpers
def _r(x, sig=4):
    """Round to `sig` significant figures, keeping results short for the model."""
    if x is None or isinstance(x, (bool, str)):
        return x
    if isinstance(x, int):
        return x
    if x == 0:
        return 0
    return float(f"{x:.{sig}g}")


def _clean(obj):
    """Round numbers, turn fractional errors into percentages, drop empty values."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "rel_error" and isinstance(v, (int, float)):
                out["error_pct"] = _r(v * 100)
            else:
                out[k] = _clean(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, float):
        return _r(obj)
    return obj


def _stream_dict(fs: Flowsheet, sid: str) -> dict:
    s = fs.streams[sid]
    src = next((u.tag for u in fs.units.values() if sid in u.outlets), None)
    dst = [u.tag for u in fs.units.values() if sid in u.inlets]
    d = {"stream": s.tag, "from_unit": src or "feed", "to_units": dst or ["product"],
         "T_C": None if s.T is None else s.T - 273.15,
         "P_bar": None if s.P is None else s.P / 1e5,
         "mass_flow_kg_h": None if s.mass_flow is None else s.mass_flow * 3600,
         "molar_flow_kmol_h": None if s.molar_flow is None else s.molar_flow * 3.6,
         "vapour_fraction": s.vapor_fraction,
         "mole_fractions": {c: x for c, x in s.mole_fractions.items() if abs(x) > 1e-6}}
    return _clean(d)


# ------------------------------------------------------------------ tools
class Toolbox:
    """The functions the model may call. Each returns a JSON-serialisable dict."""

    def __init__(self, fs: Flowsheet, findings: list[Finding]):
        self.fs = fs
        self.findings = findings
        self.ids = {f"F{i + 1}": f for i, f in enumerate(findings)}
        self.by_tag = {s.tag: sid for sid, s in fs.streams.items()}
        self.units_by_tag = {u.tag: u for u in fs.units.values()}

    # -- tool implementations
    def get_flowsheet_summary(self) -> dict:
        fs = self.fs
        T = {sid: s.tag for sid, s in fs.streams.items()}
        return _clean({
            "simulator": fs.simulator, "property_method": fs.property_packages,
            "compounds": fs.compounds, "duties_in_export": fs.duties_known,
            "enthalpy_basis": fs.enthalpy_basis,
            "units": [{"unit": u.tag, "type": u.kind, "inlets": [T[i] for i in u.inlets],
                       "outlets": [T[o] for o in u.outlets]} for u in fs.units.values()],
            "finding_counts": {s: sum(1 for f in self.findings if f.severity == s)
                               for s in ("critical", "warning", "info", "ok")},
        })

    def list_findings(self, severity: str = "all") -> dict:
        rows = []
        for fid, f in self.ids.items():
            if f.severity == "ok" and severity != "ok":
                continue
            if severity not in ("all", f.severity):
                continue
            rows.append({"id": fid, "severity": f.severity, "review_step": category_of(f),
                         "check": f.check, "target": f.target, "message": f.message})
        return {"findings": _clean(rows)}

    def get_finding_evidence(self, finding_id: str) -> dict:
        f = self.ids.get(finding_id)
        if f is None:
            return {"error": f"No finding {finding_id}. Use list_findings to see valid ids."}
        return _clean({"id": finding_id, "check": f.check, "severity": f.severity, "target": f.target,
                       "message": f.message, "basis": f.basis, "evidence": f.evidence})

    def inspect_unit(self, unit: str) -> dict:
        u = self.units_by_tag.get(unit)
        if u is None:
            return {"error": f"No unit '{unit}'. Valid units: {sorted(self.units_by_tag)}"}
        related = [{"id": fid, "severity": f.severity, "check": f.check, "message": f.message}
                   for fid, f in self.ids.items() if f.target == unit]
        return _clean({"unit": u.tag, "type": u.kind, "source_block_type": u.source_type or None,
                       "inlets": [_stream_dict(self.fs, i) for i in u.inlets],
                       "outlets": [_stream_dict(self.fs, o) for o in u.outlets],
                       "findings": related})

    def get_stream(self, stream: str) -> dict:
        sid = self.by_tag.get(stream)
        if sid is None:
            return {"error": f"No stream '{stream}'. Valid streams: {sorted(self.by_tag)}"}
        return _stream_dict(self.fs, sid)

    # -- schema for the model
    SPECS = [
        ("get_flowsheet_summary", "Overview: simulator, property method, compounds, every unit with its "
                                  "inlet/outlet streams, and how many findings of each severity exist.", {}),
        ("list_findings", "List the rule-based findings with their ids (F1, F2, ...).",
         {"severity": {"type": "string", "enum": ["all", "critical", "warning", "info", "ok"],
                       "description": "Filter by severity. 'all' excludes ok findings."}}),
        ("get_finding_evidence", "Formula and computed numbers behind one finding.",
         {"finding_id": {"type": "string", "description": "e.g. F3"}}),
        ("inspect_unit", "One unit's inlet and outlet stream data (T, P, flows, composition, where each "
                         "stream comes from and goes to) and its findings. Use it to trace causes "
                         "through connected units and recycle loops.",
         {"unit": {"type": "string", "description": "Unit/block name exactly as in the summary"}}),
        ("get_stream", "Data for one stream: T, P, flows, vapour fraction, composition, source and "
                       "destination units.",
         {"stream": {"type": "string", "description": "Stream name exactly as in the summary"}}),
    ]

    def schemas(self) -> list[dict]:
        out = []
        for name, desc, props in self.SPECS:
            required = [k for k in props if k != "severity"]
            out.append({"type": "function", "function": {
                "name": name, "description": desc,
                "parameters": {"type": "object", "properties": props, "required": required}}})
        return out

    def call(self, name: str, args: dict) -> dict:
        fn = getattr(self, name, None)
        if fn is None or name.startswith("_") or name not in {s[0] for s in self.SPECS}:
            return {"error": f"Unknown tool {name}"}
        try:
            return fn(**args)
        except TypeError as exc:
            return {"error": f"Bad arguments for {name}: {exc}"}


# ------------------------------------------------------------------ prompts
SYSTEM = """You are Dr. Check, an AI assistant (an AI agent, not a person) that reviews process simulation results (Aspen Plus or DWSIM) \
for results that look plausible but are physically or technically wrong.

Rules you must follow:
1. NEVER calculate anything yourself. Every number you write must appear in a tool result. \
If you need a number, call a tool.
2. Start with get_flowsheet_summary and list_findings. Then investigate the most serious findings: \
use get_finding_evidence and inspect_unit to trace causes through connected units and recycle loops.
3. Connect related findings into one root cause where the evidence supports it (for example a mass \
gap at a mixer fed by a recycle stream and a plant-wide imbalance point to an unconverged recycle).
4. If a design brief or report text is given, compare its claims with the stream data and point out \
contradictions.
5. If the evidence is not conclusive, say "needs reviewer judgment" instead of stating an error.
6. Cite finding ids (F1, F2, ...) and stream/unit names for every claim.
7. Do not give marks or grades. The reviewer makes the final decision.
8. Use at most {max_calls} tool calls, then write the review.

Write the final review in Markdown with these sections:
## Summary  (2-3 sentences: is the simulation trustworthy, and the main reason)
## Key issues  (most serious first; for each: what is wrong, the evidence numbers, the likely cause)
## Connected causes  (findings that share one root cause; omit if none)
## Brief and report check  (only if a brief or report was given)
## Needs reviewer judgment  (anything uncertain)
{audience}"""

AUDIENCE = {
    "Lecturer review": "Audience: a lecturer. Be concise and technical, and suggest what to ask the student "
                       "to fix.",
    "Student self-check": "Audience: the student who built the simulation. Do NOT give the corrected answer. "
                          "Point to where the problem is, explain why it matters, and end each issue with a "
                          "question that helps them find the fix themselves.",
}


# ------------------------------------------------------------------ result
@dataclass
class AgentStep:
    tool: str
    args: dict
    result: dict
    seconds: float


@dataclass
class AgentResult:
    review: str = ""
    steps: list[AgentStep] = field(default_factory=list)
    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    seconds: float = 0.0
    error: str | None = None
    numbers_checked: int = 0
    numbers_unverified: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ number verification
_NUM = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d[\d,]*\.?\d*(?:[eE][-+]?\d+)?")


def _numbers_in(obj, out: list[float]):
    if isinstance(obj, dict):
        for v in obj.values():
            _numbers_in(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _numbers_in(v, out)
    elif isinstance(obj, bool):
        return
    elif isinstance(obj, (int, float)):
        out.append(float(obj))
    elif isinstance(obj, str):
        for m in _NUM.findall(obj):
            try:
                out.append(float(m.replace(",", "")))
            except ValueError:
                pass


def verify_numbers(review: str, steps: list[AgentStep], extra_text: str = "") -> tuple[int, list[str]]:
    """Check that each number in the review appears (to the precision written) in a tool result.

    Small integers (<= 12) are skipped: they are usually counts, list numbers or finding ids.
    """
    known: list[float] = []
    for st in steps:
        _numbers_in(st.result, known)
    _numbers_in(extra_text, known)
    # allow the same value expressed as a fraction <-> percentage
    known += [k * 100 for k in known] + [k / 100 for k in known]
    known = [abs(k) for k in known]   # a sign written in words ("loses 708 kW") is still the tool's number
    text = review.replace("\u2212", "-").replace("\u2013", "-")   # unicode minus / en dash
    text = re.sub(r"\bF\d+\b", " ", text)            # finding ids
    text = re.sub(r"(?<![\d.])\b[A-Za-z]+-?\d+[A-Za-z0-9-]*", " ", text)  # names like MIX-2, S-08, B3 (not 1e-05)
    checked, bad = 0, []
    for m in _NUM.findall(text):
        raw = m.replace(",", "")
        try:
            x = float(raw)
        except ValueError:
            continue
        if abs(x) <= 12 and float(x).is_integer():
            continue
        checked += 1
        # tolerance = rounding at the precision written: "18.6" -> 0.05, "5863" -> 0.5, "56,700" -> 50
        if "." in raw:
            tol = 0.5 * 10 ** -len(raw.split(".")[1])
        else:
            digits = raw.lstrip("+-")
            zeros = len(digits) - len(digits.rstrip("0")) if digits.strip("0") else 0
            tol = 0.5 * 10 ** zeros
        if "e" in raw.lower():   # scientific notation: compare to the significant figures written
            mant = raw.lower().split("e")[0]
            dec = len(mant.split(".")[1]) if "." in mant else 0
            tol = 0.5 * 10 ** -dec * 10 ** int(raw.lower().split("e")[1])
        ok = any(abs(abs(x) - y) <= tol + 1e-12 for y in known)
        if not ok:
            bad.append(m)
    return checked, bad


# ------------------------------------------------------------------ the agent loop
def run_agent(fs: Flowsheet, cfg: dict, mode: str = "Lecturer review", brief: str = "",
              report_text: str = "", findings: list[Finding] | None = None, client=None,
              on_step=None, max_calls: int = MAX_TOOL_CALLS) -> AgentResult:
    """Run the review. `client` can be injected for testing; otherwise an OpenAI client is created."""
    findings = findings if findings is not None else audit(fs)
    tools = Toolbox(fs, findings)
    res = AgentResult(model=cfg.get("model", ""))
    t0 = time.time()
    if client is None:
        from openai import OpenAI
        client = OpenAI(base_url=cfg.get("base_url", DEFAULT_BASE_URL), api_key=cfg["api_key"],
                        timeout=90, max_retries=2)

    user = f"Review this simulation: {fs.name}."
    if brief.strip():
        user += f"\n\nDesign brief:\n{brief.strip()}"
    if report_text.strip():
        user += f"\n\nReport text from the student:\n{report_text.strip()[:6000]}"
    messages = [{"role": "system", "content": SYSTEM.format(max_calls=max_calls,
                                                           audience=AUDIENCE.get(mode, ""))},
                {"role": "user", "content": user}]

    calls = 0
    try:
        for _ in range(max_calls + 2):
            force_answer = calls >= max_calls
            kwargs = dict(model=cfg["model"], messages=messages, temperature=0.2,
                          extra_body={"reasoning": {"effort": "low"}})
            if not force_answer:
                kwargs["tools"] = tools.schemas()
            reply = client.chat.completions.create(**kwargs)
            if getattr(reply, "usage", None):
                res.tokens_in += reply.usage.prompt_tokens or 0
                res.tokens_out += reply.usage.completion_tokens or 0
            msg = reply.choices[0].message
            # keep everything the model returned (including reasoning_details) for the next turn
            assistant = msg.model_dump(exclude_none=True)
            assistant.pop("audio", None)
            assistant.pop("refusal", None)
            messages.append(assistant)

            if msg.tool_calls and not force_answer:
                for tc in msg.tool_calls:
                    try:
                        args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    ts = time.time()
                    result = tools.call(tc.function.name, args)
                    step = AgentStep(tc.function.name, args, result, time.time() - ts)
                    res.steps.append(step)
                    if on_step:
                        on_step(step)
                    messages.append({"role": "tool", "tool_call_id": tc.id,
                                     "content": json.dumps(result, default=str)})
                    calls += 1
                continue

            if msg.content and msg.content.strip():
                res.review = msg.content.strip()
                break
            # empty answer: ask once more for the written review without tools
            messages.append({"role": "user", "content": "Now write the final review in the required format."})
            calls = max_calls
        else:
            res.error = "The model did not produce a final review."
    except Exception as exc:  # network, rate limit, auth ...
        res.error = f"{type(exc).__name__}: {exc}"

    res.seconds = time.time() - t0
    if res.review:
        res.numbers_checked, res.numbers_unverified = verify_numbers(res.review, res.steps, brief + report_text)
    return res


# ------------------------------------------------------------------ chat (follow-up questions)
CHAT_SYSTEM = """You are Dr. Check, an AI assistant (an AI agent, not a person) answering questions about ONE \
process simulation (Aspen Plus or DWSIM) that the user has loaded.

Rules you must follow:
1. NEVER calculate anything yourself. Every number you write must come from a tool result. Call tools to look \
things up: get_flowsheet_summary, list_findings, get_finding_evidence, inspect_unit, get_stream.
2. Answer only about this simulation and the chemical engineering behind it. For anything else, say briefly \
that you can only help with this simulation.
3. Cite finding ids (F1, F2, ...) and stream or unit names when you refer to evidence.
4. If the evidence is not conclusive, say "needs reviewer judgment".
5. Do not give marks or grades.
6. Keep answers short: a few sentences or a short list. Use at most {max_calls} tool calls per answer.
{audience}"""

CHAT_AUDIENCE = {
    "Lecturer review": "Audience: a lecturer. Be direct and technical.",
    "Student self-check": "Audience: a student checking their own work. Do NOT give the corrected value or the "
                          "full fix. Explain the concept, point to where to look, and ask a guiding question.",
}


def chat_reply(fs: Flowsheet, cfg: dict, history: list[dict], question: str, mode: str = "Lecturer review",
               brief: str = "", review: str = "", findings: list[Finding] | None = None, client=None,
               max_calls: int = 5) -> AgentResult:
    """Answer one chat question. `history` holds earlier turns as {"role": "user"|"assistant", "content": str}."""
    findings = findings if findings is not None else audit(fs)
    tools = Toolbox(fs, findings)
    res = AgentResult(model=cfg.get("model", ""))
    t0 = time.time()
    if client is None:
        from openai import OpenAI
        client = OpenAI(base_url=cfg.get("base_url", DEFAULT_BASE_URL), api_key=cfg["api_key"],
                        timeout=90, max_retries=2)
    context = f"Loaded simulation: {fs.name}."
    if brief.strip():
        context += f"\nDesign brief: {brief.strip()}"
    if review.strip():
        context += f"\nYour earlier written review of this simulation:\n{review.strip()[:4000]}"
    messages = [{"role": "system", "content": CHAT_SYSTEM.format(max_calls=max_calls,
                                                                audience=CHAT_AUDIENCE.get(mode, ""))
                 + "\n\n" + context}]
    messages += [{"role": m["role"], "content": m["content"]} for m in history[-10:]]
    messages.append({"role": "user", "content": question})
    calls = 0
    try:
        for _ in range(max_calls + 2):
            force = calls >= max_calls
            kwargs = dict(model=cfg["model"], messages=messages, temperature=0.2,
                          extra_body={"reasoning": {"effort": "low"}})
            if not force:
                kwargs["tools"] = tools.schemas()
            reply = client.chat.completions.create(**kwargs)
            if getattr(reply, "usage", None):
                res.tokens_in += reply.usage.prompt_tokens or 0
                res.tokens_out += reply.usage.completion_tokens or 0
            msg = reply.choices[0].message
            assistant = msg.model_dump(exclude_none=True)
            assistant.pop("audio", None)
            assistant.pop("refusal", None)
            messages.append(assistant)
            if msg.tool_calls and not force:
                for tc in msg.tool_calls:
                    try:
                        args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    ts = time.time()
                    result = tools.call(tc.function.name, args)
                    res.steps.append(AgentStep(tc.function.name, args, result, time.time() - ts))
                    messages.append({"role": "tool", "tool_call_id": tc.id,
                                     "content": json.dumps(result, default=str)})
                    calls += 1
                continue
            if msg.content and msg.content.strip():
                res.review = msg.content.strip()
                break
            messages.append({"role": "user", "content": "Please answer the question now."})
            calls = max_calls
        else:
            res.error = "No answer was produced."
    except Exception as exc:
        res.error = f"{type(exc).__name__}: {exc}"
    res.seconds = time.time() - t0
    if res.review:
        # numbers may also come from the question, the brief or the earlier review
        res.numbers_checked, res.numbers_unverified = verify_numbers(
            res.review, res.steps, " ".join([question, brief, review]))
    return res
