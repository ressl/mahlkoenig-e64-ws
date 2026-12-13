# Working on Mahlkönig E64 WS for Home Assistant

Start in `custom_components/mahlkoenig_e64_ws/`. Check the manifest for the
integration version and dependencies. The bundled card source lives under
`frontend/` in the integration directory. Shared examples live in `dashboards/`
and `blueprints/`.

## Change boundaries

Local monitoring, Grind-by-Sync and cloud access are separate options.
Test the affected mode with mocked responses. Keep local-only paths usable
without a cloud account. Use invented device and account identifiers.
Review the [accessibility guidance](ACCESSIBILITY.md) for card changes.

## Checks

Use `uv sync --dev`, `uv run ruff check custom_components tests` and
`uv run pytest tests/ -v`. For dashboard changes run
`node --check custom_components/mahlkoenig_e64_ws/frontend/mahlkoenig-e64-ws-cards.js`.
Distinguish syntax checks from actual browser or device tests. Use fixtures
for automated checks so no live grinder action is required.
