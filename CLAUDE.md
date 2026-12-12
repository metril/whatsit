# whatsit

Photo-first cataloguing for Homebox, with label printing and Paperless-ngx links.
Design and phase plans: `docs/superpowers/` (local only, not committed). Read the design before planning a phase.

## Rules

- This repo is public. Never commit names, home photos, hostnames, URLs, IPs or deployment details of a real installation. Use `example.com` in samples.
- Shooting never waits for AI, photos are never lost, and nothing reaches Homebox without approval or an auto-save the user switched on. Code enforces this, never a prompt.
- Versions come from git tags (`vX.Y.Z`), set by CI from conventional commit messages. Never edit a version by hand.
- Every setting lives in the web UI. Add no environment variables.
- Secrets are encrypted at rest and never returned by the API.
- homebox-companion is GPL-3.0. Learn from its behaviour; never copy its code.
- Homebox `PUT /v1/entities/{id}` replaces the whole item: read first, then send everything back, including `locationId`.

## Commands

- Backend (`backend/`): `uv run pytest -n auto`, `uv run ruff check . && uv run ruff format --check .`
- Frontend (`frontend/`): `npm run lint`, `npm run typecheck`, `npm test`, `npm run build`

Tests must stay safe to run in parallel: per-test data directories, no shared state or fixed ports.

## Agent skills

### Issue tracker

Issues and specs live in this repo's GitHub Issues. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default role names are used as they are. See `docs/agents/triage-labels.md`.

### Domain docs

Single context: `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
