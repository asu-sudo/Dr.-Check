"""Check that your OpenRouter key and model work, including tool calling.

Run from the simaudit folder (the one with app.py):   py test_llm.py
"""
import json
import tomllib

from openai import OpenAI

try:
    cfg = tomllib.load(open(".streamlit/secrets.toml", "rb"))
except FileNotFoundError:
    raise SystemExit("Can't find .streamlit/secrets.toml - run this from the simaudit folder "
                     "and check the file name (not secrets.toml.txt).")

client = OpenAI(base_url="https://openrouter.ai/api/v1", api_key=cfg["OPENROUTER_API_KEY"])

tools = [{"type": "function", "function": {
    "name": "mass_balance",
    "description": "Compute the mass balance error of a unit from its inlet and outlet flows.",
    "parameters": {"type": "object", "properties": {"unit": {"type": "string"}}, "required": ["unit"]}}}]

print("Testing model:", cfg["OPENROUTER_MODEL"])
reply = client.chat.completions.create(
    model=cfg["OPENROUTER_MODEL"],
    messages=[{"role": "user", "content": "Check whether mixer MIX-2 conserves mass."}],
    tools=tools,
)
msg = reply.choices[0].message
if msg.tool_calls:
    call = msg.tool_calls[0].function
    print("Tool calling works. The model asked for:", call.name, json.loads(call.arguments))
else:
    print("The model answered without using the tool (weak tool calling):\n", msg.content)
if reply.usage:
    print("Tokens used:", reply.usage.prompt_tokens, "in /", reply.usage.completion_tokens, "out")
