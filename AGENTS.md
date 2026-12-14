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

## Documentation and releases

Keep the example in [README.md](README.md) and the unreleased section in [CHANGELOG.md](CHANGELOG.md) current. Stage the changed guides, then follow the [index refresh instructions](https://github.com/ressl/.github/blob/9b3abcb83ca5d36ce42f20208f8bea1dc4857e49/project-checks/README.md) to update `llms.txt`. Preserve its curated introduction.

Use a [Semantic Versioning](https://semver.org/) tag such as `v1.2.3` or `v1.2.3-rc.1` for new releases. Attach any packaged files to the draft before publication. Publishing a release starts the source inventory and signed checksum workflow. Run **Release verification** manually to preview the inventory and checksums without publishing. Leave releases to the maintainer.
