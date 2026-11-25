# Codex model routing

Use GPT-6.1 Terra as the primary model for this repository. Choose a custom agent only when its task focus will materially help:

- Use `explorer` for bounded, read-only codebase exploration and context gathering.
- Use `lightweight` for small, clearly specified edits or routine fixes.
- Use `architect` for complex design choices, cross-cutting changes, or difficult debugging.
- Use `reviewer` for focused reviews of high-impact changes, security-sensitive work, or complex fixes.

Keep straightforward tasks in the primary thread. Delegate only bounded work that benefits from a separate context, and use no more than two agents at once. Subagents should return concise findings with relevant file paths and should not delegate further. The primary agent owns final decisions and integration.
