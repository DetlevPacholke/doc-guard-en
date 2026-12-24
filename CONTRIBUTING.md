# Contributing

Please report bugs and suggestions as an issue, and vulnerabilities only as described in [SECURITY.md](SECURITY.md).

1. Read the rules in [AGENTS.md](AGENTS.md). They apply to people and AI assistants.
2. Set up and test:

   ```powershell
   py -3 -m venv .venv
   .venv\Scripts\python -m pip install -r requirements-dev.txt
   .venv\Scripts\python -m pytest -q
   ```

3. Every new detection needs an attack and a harmless counterpart in the test files.

**No real documents** in issues, tests or commits. Test data is generated. Contributions are licensed under the Apache License 2.0.
