"""Create .streamlit/secrets.toml safely (the key stays hidden while you paste it).

Run from this folder:  python make_secrets.py
"""
from getpass import getpass
from pathlib import Path

key = getpass("Paste your OpenRouter key (it stays hidden), then press Enter: ").strip().strip('"\'“”‘’')
model = input("Paste the model ID (e.g. qwen/qwen4-35b-a3b), then press Enter: ").strip().strip('"\'“”‘’')
if not key.startswith("sk-or-"):
    print("Warning: OpenRouter keys usually start with 'sk-or-'. Check you copied the whole key.")
Path(".streamlit").mkdir(exist_ok=True)
Path(".streamlit/secrets.toml").write_text(
    f'OPENROUTER_API_KEY = "{key}"\nOPENROUTER_MODEL = "{model}"\n', encoding="utf-8")
print("Saved .streamlit/secrets.toml (key length:", len(key), "characters)")
