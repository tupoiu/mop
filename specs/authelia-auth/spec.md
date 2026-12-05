# Cookie auth: Caddy basic auth -> Authelia

Replace Caddy's HTTP basic auth with Authelia. Caddy asks Authelia about every request
(`forward_auth`). Authelia keeps the login in a session cookie.

Source: `roadmap/ROADMAP.md`, "Auth and accounts".

## Why

- **One login per call, not two.** The voice call's audio now runs over a WebSocket,
  `/api/voice/{id}/audio`. The browser does not reuse the page's basic-auth login for
  the socket, so starting a call asks for the login again. A cookie goes with the
  socket's handshake in every browser, because the socket is same-origin.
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

- The app is at `mopapp.co.uk` (`SITE_ADDRESS`). Authelia's portal is at
  `auth.mopapp.co.uk`. Caddy serves it without the auth check.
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
- Access control: `default_policy: deny`; `one_factor` for `mopapp.co.uk`.
- Session: `expiration: 12h`, `inactivity: 1h`, `remember_me: 14d`. Without
  "Remember me", a login ends after 12 hours, or after 1 hour idle. With it, a login
  lasts 14 days.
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

With no valid cookie, Authelia redirects a request to the portal (302, or 303 for a
POST). `fetch` cannot follow that redirect to another origin, so the call fails as a
network error. Authelia answers 401 instead when the request has
`X-Requested-With: XMLHttpRequest`. (Checked against Authelia 4.39.28 behind Caddy 2.)

- Every request goes through `request()` in `frontend/api.js`, which sends that header.
- On a 401 the page reloads. The reload goes to the portal, and the portal sends the
  user back after login.
- A turn or a voice call that gets 401 shows "Logged out. Reload the page to log in
  again." The page then does not reload by itself, so the message the user sent stays
  on screen.
- The audio socket cannot send the header. Its handshake gets 302 and fails. The call's
  POST comes first and gets the 401.

## Migration

Switch over at once. There is one user, so no side-by-side run.

## Not in scope

- Reading `Remote-User` in the app (per-user chats, logs by user).
- Second factor (TOTP, WebAuthn).
- Groups and per-group rules.

## Done when

- iPhone Safari: log in once, start a voice call, and the audio socket connects with
  no second login prompt.
- Close and reopen the browser: still logged in.
- With no cookie: `GET /` redirects to the portal; `GET /api/sessions` returns 401;
  the audio socket handshake is refused.
- `uv run poe check` passes.
