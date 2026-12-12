# whatsit

Photograph a shelf, approve what AI recognises, and save it to
[Homebox](https://github.com/sysadminsmedia/homebox). whatsit also prints labels
and links Paperless-ngx documents to the items they belong to.

**Status:** early development; not ready to use.

- Works on phone and desktop. Shoot on one, review on the other.
- Uses Claude, ChatGPT, Gemini, Ollama or any OpenAI-compatible server. whatsit
  does not run AI models itself.
- Nothing is saved to Homebox without approval, unless auto-save is switched on.

Requires Homebox 0.27 or later.

> **You need permission to run whatsit.** It is proprietary software. Anyone can download
> it, but you may only run it with the owner's written permission or a purchased licence.
> To ask for either, [open an issue](https://github.com/metril/whatsit/issues).

## Run it

These steps are for people who have permission or a licence.

```sh
cp docker/compose.example.yml compose.yml   # pins a version; edit if you like
docker compose up -d
docker compose logs whatsit                  # the setup code is in here
```

Sign-in needs HTTPS, so set that up first (see **HTTPS** below) and open whatsit at the
address people will use. Do the first-time setup there, not at `http://localhost:8000`:
the provider sends you back to the public address, and a setup started somewhere else
ends with a lost session and a spent setup code. (`localhost` is fine only if that is the
public address.)

**First start.** The log prints a line such as `Setup code: ABCD-EFGH-IJKL`. Enter it
on the first screen. You are then signed in as a temporary admin. In Settings, set the
public address and your OpenID Connect provider, and run the test sign-in. Once it
passes, only people from that provider can sign in, and the setup code stops working.
Then set the Homebox and Paperless addresses; each person connects their own account
under Connections. Until sign-in is active, connecting Homebox or Paperless is not
possible, because the temporary admin goes away.

**Your sign-in provider.** whatsit uses the authorization code flow with PKCE (S256) and
checks the ID token itself.

- Register whatsit with the redirect address shown in Settings. It is the public address
  followed by `/api/v1/auth/callback`, for example
  `https://whatsit.example.com/api/v1/auth/callback`. If you change the public address
  later, change the redirect address at the provider too.
- The provider must send a `groups` claim, in the ID token or from the userinfo endpoint.
  People in the admin group you enter are admins; the test sign-in fails and says so if
  the claim is missing.
- Requests to the provider and to Homebox and Paperless go out directly. Outbound proxies
  (`HTTP_PROXY` and similar) are not supported and are ignored.

**Locked out of sign-in?** Return to setup mode, then restart to get a new setup code:

```sh
docker compose exec whatsit whatsit reset-auth
docker compose restart whatsit
```

**HTTPS.** Behind a reverse proxy, terminate TLS there and pass the original host through;
set the public address in Settings to the HTTPS address people use.

**Data.** Everything is in `/data`: the database and `secret.key`. `secret.key` decrypts
the saved keys and tokens. Stop the app (`docker compose stop whatsit`) before copying
the folder, so the database is consistent, and back up the whole folder together. If you
bind-mount a host folder instead of a volume, it must be writable by user 1000. Without the key, the saved
secrets cannot be read, and whatsit refuses to start rather than make a new one.
`/data` must be on a local filesystem that supports hard links (a Docker volume or a
local disk). Network shares such as NFS or SMB are not supported.

**Image tags.** `ghcr.io/metril/whatsit` is published for amd64 and arm64 as `X.Y.Z`
(one release; if a failed publish is re-run, the image is rebuilt from the same
commit), `X.Y` (the latest patch of a minor), `latest` (the newest release) and
`sha-<commit>`. Use `X.Y.Z` in production. The version shows at the
bottom of Settings.

The container runs as user 1000 and works with a read-only root filesystem
(`--read-only --tmpfs /tmp`).

## Develop

- Backend (`backend/`): `uv run pytest -n auto`, `uv run ruff check . && uv run ruff format --check .`
- Frontend (`frontend/`): `npm run lint`, `npm run typecheck`, `npm test`, `npm run build`
- End to end (`e2e/`): build the image with `docker build -f docker/Dockerfile -t whatsit:e2e .`,
  then `npm ci && npx playwright install chromium && npx playwright test`. The tests
  start the image and stub Homebox, Paperless and OIDC servers on free local ports.
- Release scripts: `.github/scripts/test-version.sh`

Releases are automatic: a conventional commit message (`feat:`, `fix:`, `feat!:`) on
`main` that passes CI makes the next `vX.Y.Z` tag and image. While the major version is 0,
a breaking change raises the minor version.

## Licence

Proprietary, all rights reserved. Downloading is allowed; running it needs written
permission or a purchased licence. See [LICENSE](LICENSE).
