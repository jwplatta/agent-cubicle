# Optional prompts

These are explicitly selected prompt templates, not repository-wide instructions
or installed plugins. `agents/orchestrator.md` is the only standing runtime persona;
`AGENTS.md` contains repository development guidance.

- `coding/`: former instruction documents, converted to plain prompts without
  provider-specific `applyTo` rules. `schwab-mcp.prompt.md` is specific to that
  project; the Ruby prompts preserve the original project examples.
- `pythonic/`, `rubyist/`, `obsidian-plugin-builder/`, `quant-tutor/`: command prompts
  preserved from the retired plugin collection. Select relevant content manually;
  they no longer register slash commands or plugin hooks.
- `new-react-form-component.prompt.md`: existing React component template.

The 13 substantive plugin skills and their support files were verified against
`~/repos/agent-skills/skills`. Copies there are identical, apart from added skill
metadata in seven SKILL.md files. They remain maintained in that repository.
