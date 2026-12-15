# Changelog

## Unreleased

- Show the first cloud recipe assignment as **Slot 1 (Sync 0)**. Keep local recipe numbers and cloud write values unchanged.
- Distinguish a grinder start from **Arm locally** on the Grind-by-Sync card and in the phase sensor's `start_source` attribute. Thanks to [Tobias712 for the hardware observations](https://github.com/ressl/mahlkoenig-e64-ws/issues/2#issuecomment-7748823102).

## [v1.2.7](https://github.com/ressl/mahlkoenig-e64-ws/releases/tag/v1.2.7) · 2026-12-14

- Keep the original shot timer when MARO reports an unknown status on firmware 2.2 or 2.2.1.
- Distinguish paused, unavailable and local-only MARO entries. Skip shot checks on unavailable accounts and resume when a source is ready.
- Show Auto-Sync readiness alongside the grind prediction and keep manual input usable during a connection change.
- Explain when to use a local scale and how cloud recipe slots relate to the active grinder recipe.
- Update the pinned Node setup action and Ruff. Use pytest-cov 7.1.0 on Python 3.14.2 and later.
- Add a walkthrough, documentation checks and an automatically refreshed index for agents.
- Mask local network addresses in the dashboard preview.
- Prepare signed checksums and a software inventory for future releases.

## [v1.2.6](https://github.com/ressl/mahlkoenig-e64-ws/releases/tag/v1.2.6) · 2026-12-14

Grind-by-Sync access, isolated logins and Home Assistant 2026.12

## [v1.2.5](https://github.com/ressl/mahlkoenig-e64-ws/releases/tag/v1.2.5) · 2026-12-08

MARO Local-Only GbS Sync Detection, Log Warning & Card Guidance
