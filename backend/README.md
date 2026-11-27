# guildgate (backend)

The Guildgate Python package: Discord bot, Steward agent, policy engine, Flagsmith
client and the `flagsmith-agent-evals` harness. See the [project README](../README.md).

```bash
uv sync
uv run pytest                 # unit tests (no network)
uv run guildgate-bootstrap    # set up a Flagsmith project
uv run guildgate              # bot + HTTP server
uv run guildgate-evals --offline --repeats 1
```
