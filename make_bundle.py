"""Combine all source files into one Markdown file for single-file upload.
Run from the project folder: python3 make_bundle.py
Output: finch_source_bundle.md
"""
from pathlib import Path

FILES = [
    ("store.py", "Local SQLite store (schema shared by importers and rules)"),
    ("ingest_crm.py", "CRM importer: all pages, retries, dedupe, all-or-nothing save"),
    ("ingest_venues.py", "Venue scraper: HTML pages to structured fields with evidence"),
    ("rules.py", "Finch hard rules and the plan validator (engineer-owned)"),
    ("agent.py", "Terminal chat agent (main file)"),
    ("prompts.py", "Everything the assistant says (safe for Maya to edit)"),
    ("run_checks.sh", "One command: import both sources and run all checks"),
    ("start.sh", "One command: import, run checks, start the chat"),
    ("tests/__init__.py", "Empty file that makes tests/ a package"),
    ("tests/test_ingest.py", "Ingestion checks"),
    ("tests/test_rules.py", "Hard-rule and validator checks"),
    ("tests/test_agent.py", "Chat guardrail checks"),
]

EXTRACTOR = r'''import re, pathlib, sys
text = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "finch_source_bundle.md").read_text()
for path, body in re.findall(r"^### File \d+: `([^`]+)`.*?^````[a-z]*\n(.*?)^````$", text, re.M | re.S):
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    if path.endswith(".sh"):
        p.chmod(0o755)
    print("wrote", path)'''

out = []
out.append("# Finch Sales Dinner Planning Assistant: source code\n")
out.append("The upload accepts a single file, so all 12 source files are included below, "
           "each in its own section with its exact path.\n")
out.append("## How to recreate the project\n")
out.append("**Option A (automatic):** save this file as `finch_source_bundle.md` in an empty folder, "
           "save the script below as `extract.py` next to it, then run `python3 extract.py`. "
           "It recreates every file, including the `tests/` folder.\n")
out.append("```python\n" + EXTRACTOR + "\n```\n")
out.append("**Option B (manual):** copy each file's code block into a file at the path shown in its heading. "
           "Files starting with `tests/` go in a `tests/` subfolder.\n")
out.append("## How to run\n")
out.append("1. Start the mock server: `python3 finch_mock_server.py`\n"
           "2. Optional: start Ollama with `qwen3:4b` (without it the chat uses scripted wording)\n"
           "3. Run everything: `./start.sh` (imports both sources, runs all checks, starts the chat)\n"
           "4. Checks only, no model or internet needed: `./run_checks.sh`\n")
out.append("Requires Python 3.8+ and no pip installs (standard library only).\n")
out.append("## Files\n")
for i, (path, desc) in enumerate(FILES, 1):
    out.append(f"{i}. `{path}`: {desc}")
out.append("")

for i, (path, desc) in enumerate(FILES, 1):
    body = Path(path).read_text()
    if path.endswith(".sh"):
        body = body.lstrip("\n")          # shebang must be the first line
    body = body.rstrip() + "\n" if body.strip() else ""
    lang = "bash" if path.endswith(".sh") else "python"
    out.append("\n---\n")
    out.append(f"### File {i}: `{path}`\n")
    out.append(f"{desc}.\n")
    out.append(f"````{lang}\n{body}````")

Path("finch_source_bundle.md").write_text("\n".join(out) + "\n")
print(f"Wrote finch_source_bundle.md with {len(FILES)} files")