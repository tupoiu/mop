# Running `pi` in this container

`pi` is the [Earendil agent harness](https://github.com/earendil-works/pi). It requires
**Node >= 22.19**, but this image ships Node 20 — so we install it with Bun and run it
with Bun.

## Install

```sh
bun install -g @earendil-works/pi-coding-agent

# Bun's shim uses `#!/usr/bin/env node`, which fails on Node 20
# (`node:fs` has no `globSync`). Replace it with a Bun wrapper:
cat > ~/.bun/bin/pi <<'EOF'
#!/bin/sh
exec bun "$HOME/.bun/install/global/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js" "$@"
EOF
chmod +x ~/.bun/bin/pi
```

`~/.bun/bin` is already first on `PATH`.

## Verify

```sh
pi --version                                   # 0.84.4
pi --help
pi auth check --provider anthropic --json      # credential readiness
```

## Use

```sh
export ANTHROPIC_API_KEY=sk-ant-...            # or: pi  →  /login
pi                                             # interactive TUI
pi -p --provider anthropic --model claude-sonnet-4-5 "say hi"   # one-shot
```

## Notes

- Do **not** use `curl -fsSL https://pi.dev/install.sh | sh` here — it hard-requires
  Node >= 22.19 and aborts on Node 20.
- Re-running `bun install -g` (or `pi update --self`) overwrites the wrapper with the
  node shim. Just re-run the `cat > ~/.bun/bin/pi` block above.
- Verified end to end: with a dummy key, `pi -p` reaches the Anthropic API and returns
  a clean `401 authentication_error` — the bundle loads and runs fully under Bun.
  Only a real API key is missing.
