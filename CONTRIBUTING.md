# Contributing

1. `docs/design-v2.md` is the source of truth. A change that conflicts with it needs a design update first, in the same pull request.
2. Shell: bash, `set -Eeuo pipefail`, LF line endings, clean `shellcheck -x`. Installer steps must be idempotent: running `install.sh` twice never loses data or regenerates secrets.
3. Python: pinned dependencies, `ruff` clean, tests with `pytest`. Money math uses `Decimal` with `ROUND_HALF_UP`, never `float` or `round()`.
4. SQL: parameterised queries only. Every schema change is a Django migration.
5. Annex-A and Annex-B exports keep the exact PTA column names and order. Golden-file tests guard them.
6. No CDN assets, no Docker, Redis or Celery.

Run the checks that CI runs before opening a pull request:

```bash
shellcheck -x install.sh installer/lib/*.sh tools/phase0/*.sh
```
