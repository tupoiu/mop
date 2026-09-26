# Playwright can't launch Chromium in the sandboxed dev container

`uv run playwright install chromium` downloads the browser fine, but launching it fails:

```
chrome-headless-shell: error while loading shared libraries: libglib-2.0.so.0
```

`playwright install --with-deps` then fails with `spawn su ENOENT`. The container is
Nix-based: no apt, no sudo, and the Chromium system libraries (nspr, nss, glib) are not
in the store. Shimming `LD_LIBRARY_PATH` at the one glib in `/nix/store` just moves the
error to the next missing library.

So the `frontend-debug` skill cannot run here. Write the `scripts/debug_*.py` script
anyway and run it on a machine with a working Chromium; don't claim a UI was visually
checked when the script never launched.
