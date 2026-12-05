# Cookie auth: Caddy basic auth -> Authelia

Replace Caddy's HTTP basic auth with Authelia. Caddy asks Authelia about every request
(`forward_auth`). Authelia keeps the login in a session cookie.

Source: `roadmap/ROADMAP.md`, "Auth and accounts".

## Why

- **WebSockets on every browser.** The voice call's audio runs over
  `/api/voice/{id}/audio`. Safari does not send basic-auth credentials on a WebSocket
  handshake, so the socket is refused there. A cookie goes with the handshake in every
  browser, because the socket is same-origin.
- **Stay logged in.** Basic auth lasts until the browser forgets it. A remember-me
  cookie lasts weeks.
- **Groups later.** Authelia has users and groups out of the box. Tinyauth does not.
  Authentik needs about 2 GB of RAM and PostgreSQL.

## Shape

```
browser --cookie--> Caddy --forward_auth--> Authelia (localhost:9091)
                      |
                      +--> app (localhost:APP_PORT)
```

- Authelia's portal is at `auth.mopapp.co.uk`. Caddy serves it without the auth check.
- The session cookie is set on `mopapp.co.uk`, so the app's host and the portal share it.
- No valid cookie: Caddy redirects a page load to the portal, and returns 401 to an
  `/api/*` call.

### Caddyfile

The repo's `Caddyfile` is an example; the deployed one lives outside the repo. This
change updates the example and the README to match:

```
{$AUTH_ADDRESS} {
	reverse_proxy localhost:9091
}

{$SITE_ADDRESS} {
	forward_auth localhost:9091 {
		uri /api/authz/forward-auth
		copy_headers Remote-User Remote-Groups Remote-Email Remote-Name
	}
	reverse_proxy localhost:{$APP_PORT:8000}
}
```

### Authelia config

- Users: file backend (`users_database.yml`), argon2id hashes. One user to start.
- Storage: local SQLite. No PostgreSQL.
- Notifier: filesystem. There is no mail server, and one user does not need resets by
  mail.
- Access control: `default_policy: deny`; `one_factor` for `SITE_ADDRESS`.
- Session: `remember_me` of 30 days. `inactivity` and `expiration` keep Authelia's
  defaults.
- Secrets (JWT, session, storage encryption key) live in files outside the repo. The
  repo holds a config template with no secrets.
- Runs in a podman container, started by systemd through a Quadlet `.container` unit.
  Caddy is an apt package with its own systemd unit, so both start the same way.
- The container publishes `127.0.0.1:9091` only. Config, the users file, secrets and
  the SQLite file are bind-mounted from the host.
- `installs/authelia.sh` sets this up, like `installs/caddy.sh`.
- `installs/authelia.sh` exits with an error if podman has no Quadlet (before 4.4).
  There is no fallback.

## App changes

None are required. The app still has no auth of its own. Its frontend already sends
`credentials: "include"` on every `fetch`.

- `app/main.py` docstring and README "Access Control" name Authelia instead of basic auth.
- `.env.example`: drop `BASIC_AUTH_USER` and `BASIC_AUTH_HASH`; add
  `AUTH_ADDRESS=auth.mopapp.co.uk`.
- The app must stay bound to localhost. `Remote-User` is only trustworthy when Caddy
  sets it.

## Session expiry in the page

When the cookie expires, `/api/*` calls get 401 from Caddy, not from the app.

- `frontend/api.js` on a 401: reload the page. The reload goes to the portal, and the
  portal sends the user back after login.
- A streaming turn or a voice call that gets 401 shows "Logged out" instead of a
  generic error. It does not reload mid-call.

## Migration

Switch over at once. There is one user, so no side-by-side run.

## Not in scope

- Reading `Remote-User` in the app (per-user chats, logs by user).
- Second factor (TOTP, WebAuthn).
- Groups and per-group rules.

## Done when

- iPhone Safari: log in once, start a voice call, and the audio socket connects.
- Close and reopen the browser: still logged in.
- With no cookie: `GET /` redirects to the portal; `GET /api/sessions` returns 401;
  the audio socket handshake is refused.
- `uv run poe check` passes.
