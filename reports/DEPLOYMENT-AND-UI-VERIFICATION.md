# Docker and analytics verification — November 3, 2026

The current interface is React/HeroUI with the approved compact dark CRM direction. The earlier UI-AUDIT.md describes the superseded interface.

## Implemented analytics

Usage analytics now includes a stacked daily model chart and a semantic model table with tokens, share, active days and API-equivalent estimates. The 7/14/30-day history selector controls both. Hover titles retain exact token counts and raw model identifiers. Daily input/output/cache charts, token composition, quota history, and switch history remain available.

Data sources are local CodexBar transcript scans, Claude Swap account quota readings, and recorded rotation/manual-switch events. The local scan currently contains 28 recorded activity days in the rolling 30-day window. Days with no reading remain unrecorded, not confirmed zero. Per-model data currently contains total tokens and estimated cost only; input/output/cache splits are aggregate daily values. Account quotas are separate from combined transcript usage. No exact tokens-per-account attribution is claimed. Repeated cache reads are included; API-equivalent figures are not subscription charges.

Potential additions from current data: busiest days, model share trends, quota consumption/reset timelines and switch counts/reasons. Request counts, latency, tools, retries, per-model token composition, and project/session grouping require additional collection or scanner changes. Historical account attribution cannot be recovered reliably from the shared transcript data.

## Checks

- 28 Python backend/bridge/isolation/history tests passed.
- 11 frontend tests passed, including model aggregation, unique active dates, missing readings and timeline grouping.
- TypeScript and Vite production build passed; the initial JavaScript bundle retains a size warning (approximately 630 KB before gzip). Charts load as a separate bundle.
- Browser reviewed at 1280×800, 1440×900, and normal 1512×828 desktop size. No page-wide horizontal overflow at those widths. Model chart rendered, model table populated, and switching to 7 days changed totals and active-day counts as expected. Temporary viewport override reset.
- Compact chart metric select replaces cramped tabs. Form validation and management controls were retained.
- Static Impeccable detector produced one font-choice warning for the existing Inter fallback declaration. No external Inter font is loaded; the system sans stack and established HeroUI layout were retained for this operational dashboard. This source scan is not a full accessibility certification.

## Docker and recovery

Web, collector, and rotation containers are healthy after rebuilding and recreating the stack. State is on a dedicated private host bind mount; credentials remain native. The web port is bound to 127.0.0.1. The native bridge and CodexBar integrations are running. Docker Desktop AutoStart is enabled and the login launcher completed successfully (exit 0).

A forced crash of this stack's web process triggered Docker recovery. A full restart of this stack returned all services to healthy and retained the three saved accounts, recorded activity days, quota samples, and switch events. See docker-recovery-test.json. No unrelated containers were restarted or networks pruned. An actual Mac reboot/logout was not performed.

Native bridge integration is required because macOS Keychain and browser authorization remain on the Mac. The old native web/rotation LaunchAgents were unloaded and backed up before the Docker cutover to avoid duplicate workers.

A live idempotent rename traversed web → native bridge → Claude Swap successfully. Account identities and aliases were unchanged. Foreign Origin was rejected with 403 and an invalid account slot with 400. The resulting dashboard reported no upstream errors. See docker-api-verification.json.
