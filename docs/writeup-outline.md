# Write-up outline

Working title: *Make the reviewer show its work*

1. **Hook.** One real false claim from an AI review: a confident sentence about
   tests or callers that nothing had checked.
2. **The bet.** A review is only as trustworthy as its evidence. Give the model
   tools that establish facts, and make code (not the model) decide what ships.
3. **Starting point: ChangeGuard.** A deterministic analyser and benchmark.
   What it gets right, and why rules alone plateau.
4. **Architecture.** The diagram. The MCP tools and content-hashed evidence ids;
   the three subagents; the sandbox; the hooks.
5. **`verify()`.** The rules, the bugs it caught in development, and the
   "valid but irrelevant evidence id" problem.
6. **Reproduction tests.** Fail on head, pass on base. What the sandbox blocks,
   and what that rules out (third-party imports).
7. **Hooks as guard rails.** Network and write policy, why it is inert outside a
   review, and the Stop gate's two-strikes rule.
8. **Evaluation.**
   - Setup: dataset, matching rules, bootstrap intervals, recordings.
   - Results against ChangeGuard-only and the built-in `/code-review`.
   - Where Gatekeeper loses.
9. **Ablations.** Skills, the verifier, effort, the cheaper scout model, and cost
   per pull request.
10. **What I'd do next.** A bigger mined benchmark with a second labeller;
    language coverage; repro tests with dependencies.
11. **Links.** Repository, plugin install line, demo repository.
