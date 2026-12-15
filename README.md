# Dr. Check: AI simulation audit assistant

Logo: `assets/logo_wide.png`. App icon: `assets/icon.png`. Mascot expressions: `assets/mascot/` (front, side, happy, angry, crying).

Audits exported DWSIM simulations for results that look plausible but are wrong.

## Run it

    pip install -r requirements.txt
    streamlit run app.py

A browser tab opens at http://localhost:8501. Choose the simulator, then "Sample case" or "Upload".

## Turning on the AI agent

1. Copy your `.streamlit` folder (with `secrets.toml`) into this folder, or run `python make_secrets.py`.
2. Check the connection: `python test_llm.py` should print "Tool calling works".
3. Start the app and open the "Dr. Check's review" tab.

Without a key the app still runs all rule-based checks. Each browser session is limited to 10 agent runs.
Never upload `.streamlit/secrets.toml` anywhere; `.gitignore` already excludes it from Git.

## Aspen Plus .apw / .bkp files (beta)

Opening an Aspen file needs Aspen Plus, so it happens on the student's computer: drag the `.apw` or `.bkp` onto `exporter/Export for Dr. Check.bat` and upload the `.drcheck.json` it creates. The online app offers the exporter as a download. When Dr. Check itself runs on a Windows computer with Aspen Plus (`streamlit run app.py`), `.apw` and `.bkp` files can be uploaded directly.

## Stress test

`python tests/inject_tests.py` plants marked-up numbers in correct flowsheets and reports how many Dr. Check catches (results in `tests/inject_results.json`).

## Exporting from Aspen Plus

1. Run the simulation until it converges.
2. Results Summary > Streams. Select all streams, then "Send to Excel" (or copy the table into Excel). Save as .xlsx.
3. Optional but recommended: File > Export > choose "Input file (*.inp)". This gives the property method and block types.
4. In SimAudit choose Aspen Plus > Upload, add the .xlsx (and .inp). Check the block types in the "Blocks" panel.

Use SI or MET units if possible; common ENG units (F, psia, lb/hr, Btu/hr) are also converted.
The stream summary has no heat or work duties, so mixers, splitters and valves are energy-balanced and
other blocks show their implied duty (H_out - H_in).

Command-line check without the interface:

    python run_checks.py samples/*.dwxmz

## Files

| File | What it does |
| --- | --- |
| app.py | Streamlit interface: lecturer and student modes, findings, flowsheet, streams, report |
| simaudit/parser.py | Reads a DWSIM .dwxmz into Stream / Unit / Flowsheet objects |
| simaudit/aspen.py | Reads an Aspen Plus stream summary (.xlsx/.csv) and optional .inp file |
| simaudit/checks.py | Physics tools: plant, unit, component and energy balances; physical bounds |
| simaudit/rules.py | Judgment rules: property package suitability, operating conditions, assumptions, structure |
| simaudit/audit.py | Runs all tools and groups findings by the lecturers' four review steps |
| simaudit/agent.py | LLM agent: tools, agent loop, number verification (OpenAI-compatible: OpenRouter, Alibaba, Ollama) |
| test_llm.py / make_secrets.py | Check the LLM connection / create the secrets file safely |
| simaudit/explain.py | Why-it-matters, suggested action, student hint, reflection question per check |

## Sample cases

samples/aspen: synthetic ethanol-water flash cases (one clean, one with injected errors) for testing.

From the FOSSEE DWSIM Flowsheeting Project (IIT Bombay). Credit the named authors when presenting results.
