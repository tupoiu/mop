# Vendored browser libraries

The frontend has no build step. These files are copied as published and are not edited,
except that the trailing `sourceMappingURL` comment is removed.

| File | Package | Version | Source | sha256 |
|---|---|---|---|---|
| `marked.esm.js` | marked (MIT) | 18.1.1 | `https://cdn.jsdelivr.net/npm/marked@18.1.1/lib/marked.esm.js` | `3131eb6f6cc1711da76e7847e11a2f07d0957f5ecf32a3ceb58e98d72859f5f3` |
| `purify.es.js` | DOMPurify (Apache-2.0 / MPL-2.0) | 3.4.17 | `https://cdn.jsdelivr.net/npm/dompurify@3.4.17/dist/purify.es.mjs` | `a23ba9b1063ff7f345fca86a1380cf144b2c26083c73b66e200d20b4a07d8ea0` |

To update: download the new version, strip the sourcemap comment, update this table.
Keep DOMPurify current. It is the only thing between model output and `innerHTML`.
