# clip-engine

Consolidated clip factory: `sources -> pick -> edit -> safety -> publish -> ops`.

## Tests
Run `PYTHONPATH= python -m pytest -q -m "not gpu and not network"` with CI requirements installed.

## Deploy
Use `deploy/install.sh`, then manage the user services with systemctl. `deploy/update.sh` pulls and restarts `clip-*`.
Secrets belong only in `~/.config/clip-engine/secrets.env`; never commit them.
