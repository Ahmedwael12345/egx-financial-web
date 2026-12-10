# Codex Instructions

## Efficiency
Minimize token and compute usage.

- Keep responses concise.
- Read only files relevant to the current task.
- Do not scan the entire repository unless necessary.
- Run only relevant tests instead of the full test suite when possible.
- Avoid repeating previously established context.
- Prefer targeted searches over reading large files.
- Do not provide long explanations unless requested.
- Do not make unrelated improvements.

## Reasoning
Use the lowest reasoning effort likely to solve the task correctly.

For straightforward implementation, debugging, SQL, API, and testing tasks:
- Prefer medium reasoning.

For trivial edits:
- Use low reasoning when available.

Use high reasoning only when the problem genuinely requires deeper investigation.

## Expensive models
Do not use expensive/high-compute approaches for simple tasks.

Escalate only when:
1. The current approach fails.
2. The problem requires difficult architectural reasoning.
3. There is a complex bug that cannot be solved reliably with the normal approach.

## Development
Before making significant changes:
- Inspect only the relevant code.
- Preserve the existing architecture unless change is necessary.
- Do not modify unrelated files.
- Run relevant tests after changes.