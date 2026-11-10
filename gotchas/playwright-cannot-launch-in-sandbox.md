# Playwright can't launch Chromium in the sandboxed dev container

`uv run playwright install chromium` downloads the browser fine, but launching it fails:

```
chrome-headless-shell: error while loading shared libraries: libglib-2.0.so.0
```

`playwright install --with-deps` then fails with `spawn su ENOENT`. The container is
Nix-based: no apt, no sudo, and the Chromium system libraries (nspr, nss, glib) are not
in the store. Shimming `LD_LIBRARY_PATH` at the one glib in `/nix/store` just moves the
error to the next missing library.

So Chromium cannot run on the sandbox host itself. Run it in a container instead:

```
installs/podman.sh                      # once per container rebuild
scripts/in-browser-container.sh pytest tests_e2e --browser chromium -o timeout=60
scripts/in-browser-container.sh python scripts/debug_<slug>.py
```

The first test pays for the browser launch, which can take longer than the 5 s
pytest timeout here. Hence `-o timeout=60`.

Don't claim a UI was visually checked when the script never launched.
