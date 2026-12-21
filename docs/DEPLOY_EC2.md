# ☁️ Deployment: DevJourney API on AWS EC2 (next to the other APIs)

> **Goal:** run this API and its worker on the same EC2 instance as SpendWise and the other APIs, at its own path:
> **`https://<domain>/devjourney/`** (SpendWise: `/spendwise/`, Movie Explorer: `/movieexplorer/`, Evently: `/evently/`, Momentum: `/momentum/`, ConnectHub: `/connecthub/`).
>
> **Stack:** git pull + Python venv + systemd + Nginx + HTTPS, the same scripts-over-SSH setup as the other APIs, plus Redis on the server. The instance itself and every concept are explained in SpendWise-APi's [docs/DEPLOY_EC2.md](https://github.com/MuhammadFaheemAkram/SpendWise-APi/blob/main/docs/DEPLOY_EC2.md). This page covers what's different for DevJourney.

---

## 🏗 The picture

```
 phone ──HTTPS──► Nginx :443  (one site, one certificate: /etc/nginx/sites-available/apis)
                    ├─ /spendwise/...   ──► spendwise-api.service    127.0.0.1:8000
                    ├─ ...
                    └─ /devjourney/...  ──► devjourney-api.service   127.0.0.1:8008 ──┬─► Neon (DevJourney DB)
                                            devjourney-worker.service (arq jobs)  ─────┤
                                                                                        └─► Redis 127.0.0.1:6379, database 4
```

| File | Role |
|---|---|
| `deploy/ec2/setup_server.sh` | **Once per server:** packages (with **Redis**, localhost only), swap and uv (skipped if another API already did them), the `devjourney` user, clone + venv in `/opt/devjourney/devjourney-api`, the `var/exports` folder, secrets file, both systemd units, this API's Nginx path, first deploy. Safe to run again |
| `deploy/ec2/deploy.sh` | **Every deploy:** `git pull --ff-only` → `uv pip install -r requirements.txt` → `alembic upgrade head` → **publish the catalog** (`scripts.import_content`) → restart the API **and** the worker → wait for `/health` |
| `deploy/ec2/run.sh` | **One-off commands** with the server's settings, as the `devjourney` user: give someone a role, seed demo data, check the content files, `alembic current` |
| `deploy/ec2/devjourney-api.service` | systemd unit: `uvicorn app.main:app` on `127.0.0.1:8008 --root-path /devjourney`, one process, restart on crash, sandboxed |
| `deploy/ec2/devjourney-worker.service` | systemd unit: `arq app.jobs.worker.WorkerSettings` (reminders, pushes, data exports, account deletion, monthly partitions); 40 s to stop so running jobs can finish |
| `deploy/ec2/nginx-apis.conf` | The shared Nginx site (same file as in the other repos; whichever API is set up first creates it) |
| `deploy/ec2/nginx-location-devjourney.conf` | This API's path: `/devjourney/` → `127.0.0.1:8008` (`/etc/nginx/apis.d/devjourney.conf`) |
| `deploy/ec2/devjourney.env.example` | Template for `/etc/devjourney/devjourney.env` (`DATABASE_URL`, `PGSSLMODE`, `REDIS_URL`, `JWT_SECRET_KEY`, `EXPORT_DIR`, `PUSH_PROVIDER`) |

**How the path works:** Nginx strips `/devjourney` before passing the request on, so the API's routes don't change (`/devjourney/api/v1/roadmaps` reaches the app as `/api/v1/roadmaps`). `--root-path /devjourney` makes the URLs the app builds itself include the prefix: Swagger at `/devjourney/docs` loads `/devjourney/openapi.json`, `POST /me/exports` answers with `Location: /devjourney/api/v1/me/exports/<id>`, and a finished export's signed `downloadUrl` is `https://<domain>/devjourney/api/v1/exports/<id>/download?...`.

**What runs, compared with docker-compose.yml:** the API (one process instead of two replicas, for memory) and the worker. Neon replaces the `db` container, the server's Redis replaces `redis`, and `migrate` and `catalog` are steps of `deploy.sh`. Not on the server: the `proxy` container's shared catalog cache (the phones still cache the catalog themselves: `Cache-Control: public, max-age=300` and ETags, so a repeat request is a small `304`) and Jaeger (`OTEL_ENABLED=false`).

---

## 🛠 Deploy it (once)

**0. Order matters on the existing server.** SpendWise must be on the shared site first (its `setup_server.sh` moves it from `/` to `/spendwise/`). This script checks and stops with that instruction if SpendWise still has its old site. On a fresh server it doesn't matter.

**1. A Neon database for DevJourney** (its own project or database, not another API's). Copy its **direct** connection string (the host without `-pooler`). The migrations turn on two extensions, `pg_trgm` and `unaccent` (search); Neon allows both.

**2. Log in and run the setup:**

```bash
ssh spendwise-ec2
curl -fsSLO https://raw.githubusercontent.com/MuhammadFaheemAkram/DevJourney-APi/main/deploy/ec2/setup_server.sh
sudo bash setup_server.sh
```

It installs Redis if it isn't there yet (`redis-cli ping` → `PONG`), and reuses the shared site's domain and HTTPS certificate.

**3. Fill in the secrets:**

```bash
sudo nano /etc/devjourney/devjourney.env
```

- `DATABASE_URL`: Neon's URL **changed in two places**, because DevJourney's async driver (asyncpg) refuses Neon's `?sslmode=require&channel_binding=require`:

  ```
  Neon gives:  postgresql://USER:PASSWORD@ep-xxxx.eu-central-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require
  Use:         postgresql+asyncpg://USER:PASSWORD@ep-xxxx.eu-central-1.aws.neon.tech/neondb
  ```

  Keep `PGSSLMODE=require` (already in the file): asyncpg reads it, so every connection still uses TLS.
- `JWT_SECRET_KEY`: generate it with the command in the file.
- `REDIS_URL`, `EXPORT_DIR`, the pool sizes and `WORKER_MAX_JOBS` are already right for this server.

**4. First deploy:**

```bash
sudo bash /opt/devjourney/devjourney-api/deploy/ec2/deploy.sh
```

Step 3 runs the migrations, then publishes `content/*.yaml` as catalog release 1 (`Published release 1: {'roadmaps': 5, ...}`). Then → `Healthy: {"status":"ok","database":"ok"}` and the public URL. From your Mac: `https://<domain>/devjourney/docs` and `https://<domain>/devjourney/api/v1/roadmaps`.

**5. Your admin account.** Register in the app (or in Swagger: `POST /api/v1/auth/register`), then:

```bash
sudo bash /opt/devjourney/devjourney-api/deploy/ec2/run.sh scripts.set_role you@example.com ADMIN
```

Optional, demo data: add `DEMO_USER_PASSWORD=...` to the env file, then `sudo bash /opt/devjourney/devjourney-api/deploy/ec2/run.sh scripts.seed_demo_data` (demo learner, editor and admin accounts, all with that password; for a test server, not a real one).

---

## 🔁 Every deploy after that

Push to GitHub, then:

```bash
ssh spendwise-ec2 'sudo bash /opt/devjourney/devjourney-api/deploy/ec2/deploy.sh'
```

It only restarts `devjourney-api` and `devjourney-worker`; the other APIs keep running. A job cut off by the restart runs again later.

**The catalog on every deploy.** `scripts.import_content` publishes `content/*.yaml` only when a file changed (otherwise it's a no-op). It **refuses** when the CMS draft has unpublished edits, so a deploy never overwrites an editor's work. If it fails (that, or a mistake in a YAML file), the deploy still restarts the new code, prints the error again at the end and exits with an error. Fix it (publish or discard the CMS draft, or fix the file), then run `deploy.sh` again. To publish the files over a CMS draft on purpose:

```bash
sudo bash /opt/devjourney/devjourney-api/deploy/ec2/run.sh scripts.import_content --discard-draft
```

| Task | Command |
|---|---|
| Status | `sudo systemctl status devjourney-api devjourney-worker` |
| Live logs (API / worker) | `sudo journalctl -u devjourney-api -f` / `sudo journalctl -u devjourney-worker -f` |
| Restart without deploying | `sudo systemctl restart devjourney-api devjourney-worker` |
| Ready? (Postgres) | `curl -s http://127.0.0.1:8008/ready` |
| Jobs waiting in the queue | `redis-cli -n 4 zcard arq:queue` |
| Check the content files (no database) | `sudo bash /opt/devjourney/devjourney-api/deploy/ec2/run.sh scripts.import_content --check` |
| Which migration the database is on | `sudo bash /opt/devjourney/devjourney-api/deploy/ec2/run.sh alembic current` |
| All APIs' paths | `ls /etc/nginx/apis.d/` |
| Memory with all APIs | `free -h` |

---

## 🔔 Push notifications (FCM), when you want real ones

Until then `PUSH_PROVIDER=log`: reminders and streak alerts still run on time, and each push is written to the worker's log instead of being sent.

1. In the Firebase console: Project settings → Service accounts → **Generate new private key** (a JSON file; a secret).
2. Copy it to the server and put it where the services can read it but not change it:

   ```bash
   scp firebase-service-account.json spendwise-ec2:/tmp/
   ssh spendwise-ec2
   sudo install -d -o root -g devjourney -m 750 /opt/devjourney/devjourney-api/secrets
   sudo install -o root -g devjourney -m 640 /tmp/firebase-service-account.json /opt/devjourney/devjourney-api/secrets/
   rm /tmp/firebase-service-account.json
   ```

   (`secrets/` is in `.gitignore`, so `git pull` never touches it.)
3. In `/etc/devjourney/devjourney.env`: `PUSH_PROVIDER=fcm` and `FIREBASE_CREDENTIALS_FILE=secrets/firebase-service-account.json`, then `sudo systemctl restart devjourney-api devjourney-worker`.
4. Check it: `sudo bash /opt/devjourney/devjourney-api/deploy/ec2/run.sh scripts.check_fcm` (a dry run that sends nothing).

---

**The app:** the base URL for the EC2 server is `https://<domain>/devjourney/`.
