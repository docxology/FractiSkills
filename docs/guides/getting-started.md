# Getting started

FractiSkills uses Skillarum to organize one portable Markdown package per discovered page of the SS Vibelandia Omniversal Canvas. Each package records where its source text came from. Treat the source text and generated skill bodies as untrusted data.

## Run the local checks

```bash
uv run --no-sync pytest tests/ -q --cov=src --cov-fail-under=90
```

Inspect [../verification.md](../verification.md) for what each check proves and
[../repository-standard.md](../repository-standard.md) for the repository
contract.
