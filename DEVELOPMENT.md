# Development workflow

## Branches

| Branch | Role |
|---|---|
| `main` | stable code: what the acquisition runs |
| `development` | new work is written and tested here, then merged into `main` |

For a larger piece of work, branch off `development` and merge it back when it works.

## Clones on bauscia-work-01

| Clone | Branch | Use |
|---|---|---|
| `/home/installs/BAWSHA` | `main` | shared clone of the acquisition (`run_acquisition.py`, `writeGW.py`); `bawenv` is installed from it |
| `~bausciadaq/BAWSHA_development` | `development` | development and tests (the old path `~bausciadaq/BAWSHA_squid` is a link to it) |

## Bringing `development` into `main`

1. In the development clone, once the work is tested:
   `git checkout main && git merge development && git push origin main development && git checkout development`
2. With the acquisition stopped, in `/home/installs/BAWSHA`: `git pull`, then reinstall BAWSHA into
   `bawenv` (it is installed as a copy, not in editable mode, so a pull alone does not reach it).

Code in `development` that needs library changes not yet installed in `bawenv` puts the clone's
`src/` first on `PYTHONPATH` (see `monitoring_gui/web_server.sh`).
