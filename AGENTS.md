# Contributor & Agent Guidelines — HA Agent Apps

These instructions apply to all AI coding agents (`agy`, `pi`, etc.) and contributors working in this repository or opening issues/PRs against it.

## 1. Zero PII & Zero Originating-Instance / Integration References

Before staging, committing, pushing, or opening/commenting on any GitHub PR or issue:

- **No PII:** Never include real names, email addresses (use `@example.com` or GitHub noreply), phone numbers, street addresses, GPS coordinates, private LAN IPs (`192.168.x.x`, `10.x.x.x`, `172.16-31.x.x` other than the documented Home Assistant Supervisor Ingress IP `172.30.32.2`), personal remote hostnames (`*.ui.nabu.casa`, `*.ts.net`, `*.duckdns.org`), personal workstation paths (`/Users/<name>`, `/home/<name>`), or real hardware MAC addresses.
- **No originating-installation or integration-specific details:** PRs, commit messages, tests, and code comments must be **generic and self-contained**. Never mention or copy details specific to the Home Assistant server, household, rooms, personal entities (`person.*`, `device_tracker.*`, `notify.mobile_app_*`), Supervisor hashed add-on slugs, local logs, or the specific integration/custom component where a bug or feature request originated.
- **No third-party reference code or names:** Keep this repository strictly clean-room. Do not copy code from or reference unrelated third-party Home Assistant add-on repositories.
- **Sanitize examples & logs:** Replace any real entity IDs, hostnames, IPs, or traces with neutral RFC/synthetic placeholders (`example.com`, `192.0.2.1`, `person.example`, `<entity_id>`).

## 2. Automated Enforcement

- **Antigravity (`agy`):** `.agents/hooks.json` runs `scripts/check_public_hygiene.py --agy-pre-tool-use` before `run_command` executes `git commit`, `git push`, or outbound `gh` PR/issue commands (fail-closed).
- **Pi (`pi`):** `.pi/extensions/public-hygiene.ts` runs `scripts/check_public_hygiene.py --pi-tool-call` before `bash` executes the same commands (fail-closed).
- **Manual / CI check:** Run `make lint && make test` before opening or updating a PR. CI runs `scripts/check_public_hygiene.py --repo .` on every push and scans PR titles/descriptions on every pull request.
- **Optional local denylist:** Put any additional house-, person-, or integration-specific terms (one per line) in `.hygiene-denylist` (gitignored) so local hooks block them automatically.
