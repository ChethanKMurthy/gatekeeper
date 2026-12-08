# Manual trial: 20 cases, with and without tools

For each case, prepare a repository (`uv run python scripts/prepare_case.py <id>`)
and review the `change` branch in Claude Code twice:

1. **Without tools:** in a session without the Gatekeeper MCP server, ask for a
   review of `main...change` using the review-rubric skill.
2. **With tools:** in a session with the server connected (`.mcp.json`), ask for
   the same review using the tools.

Record the findings (file:line, severity) and what changed between the two.

| Case id | Findings without tools | Findings with tools | What changed |
|---|---|---|---|
| py-breaking-001 | | | |
| py-breaking-003 | | | |
| py-coverage-001 | | | |
| py-error-001 | | | |
| py-logic-001 | | | |
| py-migration-001 | | | |
| py-secret-001 | | | |
| py-security-001 | | | |
| py-test-001 | | | |
| py-neg-001 | | | |
| py-neg-002 | | | |
| ts-breaking-001 | | | |
| ts-security-001 | | | |
| ts-neg-001 | | | |
| js-security-001 | | | |
| json-deps-001 | | | |
| sql-migration-001 | | | |
| ho-py-injection-001 | | | |
| ho-py-neg-logging-001 | | | |
| h2-py-neg-validation-001 | | | |

The list is the smoke subset (`eval/smoke_cases.txt`), which covers every split,
four languages and five negative controls.
