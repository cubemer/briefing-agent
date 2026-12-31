# Running the brief on the server

The app runs as a systemd service behind nginx at `briefing.poroq.com`. Its history
is one SQLite file in `/var/lib/briefing`. This folder holds a copy of every file that
is installed by hand, so the server is never the only place that has them. Nothing
here names the server: runbooks say `ssh hostinger`.

```
Cloudflare → nginx → uvicorn on 127.0.0.1:8096 (unit briefing, user briefing)
                     /var/lib/briefing/history.sqlite
briefing-run.timer     05:00 America/Denver   starts the brief
briefing-backup.timer  03:40 UTC              checked snapshot, newest 14 kept, one copied offsite
briefing-deploy.timer  every 5 minutes        follows the repo's release branch
```

## What goes where

| File here | Installed at | Owner, mode |
| --- | --- | --- |
| `briefing.service`, `briefing-run.*`, `briefing-backup.*`, `briefing-offsite.service`, `briefing-deploy.*`, `briefing-deploy-failed.service` | `/etc/systemd/system/` | root, 0644 |
| `briefing-activate` | `/usr/local/bin/briefing-activate` | root, 0755 |
| `cf-realip` | `/usr/local/sbin/cf-realip` | root, 0755 |
| `pull-deploy.briefing.conf` | `/etc/pull-deploy/briefing.conf` | root, 0644 |
| `pull-deploy.patch` | applied to `/usr/local/bin/pull-deploy` | |
| `nginx.conf` | `/etc/nginx/sites-available/com.poroq.briefing.conf` | root, 0644 |
| `nginx-briefing-proxy.conf` | `/etc/nginx/snippets/briefing-proxy.conf` | root, 0644 |
| `case-study/index.html` | `/usr/share/nginx/com.poroq.briefing/html/case-study/index.html` | jmcz, 0644 |
| `env.example` (names only) | `/etc/briefing/env`, values set by hand | root, 0600 |
| one line `X-Run-Token: <RUN_TOKEN>` | `/etc/briefing/run-header` | root, 0600 |

## First-time setup, in order

1. **User and folders.** System user `briefing`, no login shell. `/opt/briefing/` with
   `incoming/`, `app/`, `previous/` and `venv/` owned by `pulldeploy`
   (`python3 -m venv /opt/briefing/venv` as that user). `/var/lib/briefing-deploy/` for root.
2. **Settings.** Create `/etc/briefing/env` from `env.example` and fill in the values.
   Generate `RUN_TOKEN` and `SESSION_SECRET` with `openssl rand -hex 32`. Write
   `/etc/briefing/run-header`. Make the login hash after the first deploy (step 5) with
   `sudo -u briefing /opt/briefing/venv/bin/python /opt/briefing/app/scripts/hash_password.py`
   and paste the printed value as `DASH_PASSWORD_HASH`.
3. **Shared deploy script.** Apply `pull-deploy.patch`. Confirm `psv-deploy` and
   `jmcz-page-deploy` still run clean afterwards.
4. **Units.** Install the units, `briefing-activate` and the pull-deploy config;
   `systemctl daemon-reload`. Do not enable `briefing-run.timer` yet.
5. **First deploy.** `systemctl enable --now briefing.service briefing-deploy.timer`.
   Within five minutes the journal of `briefing-deploy` says `briefing is now at <commit>`.
6. **History.** As the service user, with the settings loaded:
   `python scripts/backfill.py` (see "Commands" for the full line). It prints what each source returned.
7. **Real addresses.** Install `cf-realip`, run it once, then make it follow the firewall refresh
   with a drop-in `/etc/systemd/system/cf-firewall.service.d/realip.conf`:
   `[Service]` / `ExecStartPost=/usr/local/sbin/cf-realip`.
8. **nginx.** Move the case study file into `case-study/`, install the snippet and the
   site, `nginx -t`, then `systemctl reload nginx` (reload, never restart).
9. **Backups.** `mkdir` the offsite folder named in `briefing-offsite.service`, enable
   `briefing-backup.timer`, start `briefing-backup.service` once and open the copy it made.
10. **Checks**, then the first run by hand, then enable `briefing-run.timer` at cutover.

## Commands

Start a run by hand and read its state (both need root, for the token file):

```bash
sudo curl -fsS -X POST -H @/etc/briefing/run-header http://127.0.0.1:8096/run
```

```bash
sudo curl -fsS -H @/etc/briefing/run-header http://127.0.0.1:8096/status
```

Backfill history (safe to repeat):

```bash
sudo systemd-run --wait --pipe -p User=briefing -p EnvironmentFile=/etc/briefing/env -p WorkingDirectory=/opt/briefing/app /opt/briefing/venv/bin/python scripts/backfill.py
```

Check the site from the server itself (the firewall refuses outside requests that skip Cloudflare):

```bash
curl -sS -o /dev/null -w "%{http_code}\n" --resolve briefing.poroq.com:443:127.0.0.1 --cacert /etc/pki/cloudflare/poroq.com.pem https://briefing.poroq.com/
```

Expected: `/` and `/case-study/` 200, `/run` and `/status` 404, `/brief` 303 to `/login`.

No secret is visible to other users:

```bash
systemctl show briefing -p Environment
```

## How a deploy happens

A push to `master` runs the tests. If they pass, CI moves the `release` branch to that
commit. Within five minutes `briefing-deploy` fetches it into `/opt/briefing/incoming`,
and `briefing-activate` installs the pinned dependencies, copies the build into place,
restarts the service and waits for `/health`. If a brief is being written it waits for
the next tick. If the new build does not come up healthy it puts the previous one back
and leaves a notice at login. To roll back by choice, move `release` back to a good commit.

## When something is wrong

- **No brief by 05:30.** The heartbeat monitor alerts. `systemctl status briefing briefing-run`,
  then `journalctl -u briefing --since 04:55`.
- **Deploy notice at login.** `journalctl -u briefing-deploy -p err`.
- **Locked out of the login.** Five wrong passwords from one address lock it for 15 minutes;
  `systemctl restart briefing` clears the count. Changing `SESSION_SECRET` signs everyone out.
- **Restore.** Stop the service, copy a file from `/var/lib/briefing/snapshots/` over
  `history.sqlite`, remove `history.sqlite-wal` and `history.sqlite-shm`, start the service.
