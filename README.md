# logmon: centralized log monitoring

Centralized log monitoring for the load balancers (HAProxy), the Galera database nodes and the
portal. Syslog is received by rsyslog, parsed and classified in Python, stored in MariaDB,
checked by rules that open incidents, and exposed through a REST API behind nginx.

Everything runs on one Linux VPS, the rsyslog server. It uses the rsyslog, MariaDB and mail
services already running there; only the logmon application and nginx run in Docker. The other
servers are separate VMs that reach it by IP. The stack uses plain TCP syslog and plain HTTP (no TLS).

Python project managed with [uv](https://docs.astral.sh/uv/).

## Architecture

| Host | IP | Runs | Sends logs |
| --- | --- | --- | --- |
| rsyslog server (Linux VPS) | 192.168.100.120 | Host services: rsyslog, MariaDB, mail. Docker: migrate, API, collector, notifier, nginx | — |
| lb01 | 192.168.100.101 | HAProxy + Keepalived, rsyslog client | yes |
| lb02 | 192.168.100.102 | HAProxy + Keepalived, rsyslog client | yes |
| db01 | 192.168.100.111 | Galera (MariaDB), rsyslog client | yes |
| db02 | 192.168.100.112 | Galera (MariaDB), rsyslog client | yes |
| db03 | 192.168.100.133 | Galera (MariaDB), rsyslog client | yes |
| portal | 192.168.100.150 | Student/Admin portal, rsyslog client | yes |

Only this server runs Docker. Clients reach it by IP only.

### How a log line flows

1. A VM's rsyslog forwards every message over TCP 514 to 192.168.100.120.
2. The server's rsyslog service accepts the message only from the addresses in its allow list. It names the
   sender by IP (table below) and writes `/var/log/remote/<name>/<program>.log`.
3. The collector reads new complete lines, parses them (RFC 5424, RFC 3164 or raw), classifies
   them and stores them in MariaDB. Rules run in the same transaction.
4. A rule that fires opens an incident, or adds to an open one. A new incident queues an email.
5. The notifier sends queued emails through the server's mail service.
6. Client apps read the data through nginx on port 80, which allows only listed addresses.

### Name mapping (by IP)

The receiver names each VM by its IP address, not by the hostname the VM announces. The mapping
is in `deploy/rsyslog/server/logmon-receiver.conf`:

| IP | Name on the server |
| --- | --- |
| 192.168.100.101 | lb01 |
| 192.168.100.102 | lb02 |
| 192.168.100.111 | db01 |
| 192.168.100.112 | db02 |
| 192.168.100.133 | db03 |
| 192.168.100.150 | portal |

The name is used for the folder under `/var/log/remote/` and for the `host` of stored events.
Any other sender is refused by the allow list. If an address changes, update both the mapping
and the `$AllowedSender` line in the installed `/etc/rsyslog.d/10-logmon-receiver.conf`, then run
`sudo rsyslogd -N1 && sudo systemctl restart rsyslog`.

## Deploy on the rsyslog server (Linux VPS)

Before you start, the VPS needs:

- rsyslog running (`systemctl is-active rsyslog`)
- MariaDB running, with the `Syslog` database and the `rsyslog` user
- a mail server accepting mail on 127.0.0.1:25 (or the details of another SMTP server)
- root (`sudo`) access

Steps 1 to 8 install Docker, configure logmon and connect it to these services. If you are
upgrading from the all-Docker version, read the note in step 7 first.

### 1. Install Docker (CentOS)

Use Docker's official CentOS repository:

```bash
sudo dnf -y install dnf-plugins-core
sudo dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
sudo dnf -y install docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo systemctl enable --now docker
docker compose version
```

If `docker compose version` does not print a version, the compose plugin is missing. Install
`docker-compose-plugin` again.

### 2. Copy the repo and create the environment file

```bash
sudo mkdir -p /opt/logmon && sudo chown "$USER" /opt/logmon
# copy this repo to /opt/logmon (git clone, scp, or rsync)
cd /opt/logmon
cp .env.example .env
chmod 600 .env   # it holds the database password
nano .env        # set MYSQL_PASSWORD and ALERT_RECIPIENTS; check the other values
```

The password goes into a connection URL, so characters such as `@ : / # %` break it. Letters
and digits are safest.

Do not copy `.venv`, `.env` or `*.db` from a development machine. `.env` is git-ignored.

### 3. Check the allow lists

- `deploy/rsyslog/server/logmon-receiver.conf`: the `$AllowedSender` line must list every VM address above.
- `deploy/nginx/nginx.conf`: the `allow` lines must list the client app VPS address. The
  current file allows 127.0.0.1 and 192.168.100.0/24. Add the client app address there.

### 4. Check the database

logmon uses the existing MariaDB, database `Syslog`, user `rsyslog`. It creates its own tables
there (`log_events`, `incidents`, `receiver_checkpoints`, `notification_outbox`) and does not
read or change other tables.

```bash
mysql -h 127.0.0.1 -u rsyslog -p Syslog -e "SELECT CURRENT_USER(); SHOW GRANTS;"
```

The user needs `SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX` on `Syslog.*`. If the login or
the grants fail, fix them as the MariaDB administrator. The account is usually
`'rsyslog'@'localhost'`, which also matches connections to 127.0.0.1 unless the server has
`skip_name_resolve` on (then create `'rsyslog'@'127.0.0.1'`):

```sql
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX ON Syslog.* TO 'rsyslog'@'localhost';
```

MariaDB must accept TCP connections (`skip_networking` off). It can stay bound to 127.0.0.1.

### 5. Check the mail server

By default alerts go to the mail server on `127.0.0.1:25` with no login and no STARTTLS.

```bash
sudo ss -ltnp | grep ':25 '
```

Set `ALERT_RECIPIENTS` in `.env`. To deliver to outside addresses, the mail server itself must
be able to send there, and may reject the default sender `logmon@localhost`: set `SMTP_SENDER`
to an address in your domain. For a server that needs a login (usually port 587), set `SMTP_*`
accordingly with `SMTP_STARTTLS=true`.

### 6. Set up the server's rsyslog

rsyslog is already running, so only add the logmon configuration to it. First check what it
already does:

```bash
systemctl is-active rsyslog
sudo ss -ltnp | grep ':514 '
sudo grep -rnE 'imtcp|InputTCPServerRun|AllowedSender|ommysql' /etc/rsyslog.conf /etc/rsyslog.d/
```

(Commented lines do not matter.)

- If a TCP listener on 514 is already configured, remove its lines so that only the logmon
  file listens there.
- If `ommysql` writes received logs into the database (the `SystemEvents` table), note that
  messages arriving on the logmon listener go only to the `remote` ruleset, so those remote
  messages would **no longer be inserted** there. To keep that, add the same `ommysql` action
  inside the `ruleset(name="remote")` block. logmon itself reads the files, not `SystemEvents`.

Create the group that lets the collector read the files. Its GID must be 10001, the same as in
the application image:

```bash
sudo groupadd --system --gid 10001 logmon
sudo mkdir -p /var/log/remote
sudo chown root:logmon /var/log/remote
sudo chmod 0750 /var/log/remote
sudo setfacl -m g:logmon:rx -m d:g:logmon:rx /var/log/remote
```

The default ACL keeps new files readable by the group even if the rsyslog service runs with a
restrictive umask.

Install the receiver and log rotation:

```bash
cd /opt/logmon
sudo cp deploy/rsyslog/server/logmon-receiver.conf /etc/rsyslog.d/10-logmon-receiver.conf
sudo cp deploy/rsyslog/server/logrotate-logmon /etc/logrotate.d/logmon
sudo rsyslogd -N1                 # check the configuration; fix any error before restarting
sudo systemctl restart rsyslog
sudo ss -ltnp | grep ':514 '      # rsyslogd should be listening
```

### 7. Start the stack

Ports 80 and 8000 must be free on the server (`sudo ss -ltnp | grep -E ':(80|8000) '`). To use
another HTTP port, change `listen` in `deploy/nginx/nginx.conf`.

```bash
cd /opt/logmon
docker compose up -d --build
docker compose ps -a
```

`migrate` should show `Exited (0)` and `api` should show `healthy`.

**Upgrading from the all-Docker version:** create `/var/log/remote` (step 6), then run
`docker compose down --remove-orphans` before restarting rsyslog, to free port 514. Data in the
old `db-data` and `remote-logs` Docker volumes is not moved to the host.

### 8. Open the firewall (firewalld)

Allow only the sources that need access:

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="192.168.100.0/24" port port="514" protocol="tcp" accept'
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="<client-app-ip>" port port="80" protocol="tcp" accept'
sudo firewall-cmd --reload
sudo firewall-cmd --list-all
```

Ports 514 and 80 are on the host network, so firewalld filters them. `$AllowedSender` (514) and
the nginx `allow` lines (80) are a second check. Remove any broader rule that opens these ports
to everyone. The API listens on 127.0.0.1 only.

### CentOS and SELinux

If SELinux is enforcing (`getenforce`), bind-mounted files need the right label. The nginx
config is mounted with `:ro,z` in `docker-compose.yml` for this reason. `/var/log/remote` is
not relabelled, because rsyslog must keep writing to it; instead the collector container alone
runs with `label:disable` (it is unprivileged and mounts the logs read-only). If a container logs
"permission denied" on a mounted file, check `sudo ausearch -m avc -ts recent`. Do not turn
SELinux off. Fix the label instead.

### Services

Host services (already on the VPS):

| Service | Role | Port |
| --- | --- | --- |
| rsyslog | TCP syslog receiver, writes `/var/log/remote/<name>/<program>.log` | 514/tcp |
| MariaDB | Database `Syslog` | 127.0.0.1:3306 |
| Mail server | Sends alert emails | 127.0.0.1:25 |

Docker (all on the host network):

| Service | Role | Port |
| --- | --- | --- |
| `migrate` | Creates missing tables once, then exits | none |
| `api` | REST API (FastAPI), docs at `/docs` | 127.0.0.1:8000 |
| `nginx` | HTTP entry point for client apps, with an IP allow list | 80/tcp |
| `collector` | Reads the rsyslog files into the database | none |
| `notifier` | Sends queued alert emails | none |

## Client VMs (lb01, lb02, db01, db02, db03, portal)

Set up each VM once. The VM's own hostname does not matter, because the server names it by IP.

1. Install the forwarder:
   ```bash
   sudo cp deploy/rsyslog/client/logmon-forward.conf /etc/rsyslog.d/90-logmon-forward.conf
   sudo systemctl restart rsyslog
   ```
   It forwards every message to `192.168.100.120:514` and keeps a disk queue (up to 1 GB) if
   the server is down.
2. On the load balancers (lb01, lb02): merge `deploy/rsyslog/client/haproxy-logging.cfg` into
   `/etc/haproxy/haproxy.cfg`, then check and restart:
   ```bash
   sudo haproxy -c -f /etc/haproxy/haproxy.cfg
   sudo systemctl restart haproxy
   ```
3. On the database servers (db01, db02, db03): copy `deploy/rsyslog/client/mariadb-logging.cnf`
   to `/etc/my.cnf.d/99-logmon.cnf` (CentOS), then restart MariaDB. Check the option names for
   your version first: `mariadbd --help --verbose | grep -i syslog`.

Test from any VM:
```bash
logger -t logmon-test "hello from $(hostname)"
```
On the rsyslog server, the line should appear under `/var/log/remote/<name>/`:
```bash
sudo ls /var/log/remote/
sudo sh -c 'tail -n 3 /var/log/remote/lb01/*.log'
```

## Test the whole chain

This checks log delivery, storage, incidents and email. It creates a **real critical incident**
and sends a real alert to `ALERT_RECIPIENTS`, so tell the recipients first. On one client VM:

```bash
logger -t logmon-test "TEST ONLY: No space left on device"
```

After about a minute, on the rsyslog server:

```bash
curl "http://127.0.0.1/api/v1/logs?search=TEST+ONLY"    # the line was stored
curl "http://127.0.0.1/api/v1/incidents?status=open"    # an incident was opened
docker compose logs notifier --tail 5                   # sent: 1 on the pass that sent it
```

`sent` means the mail server accepted the message, not that it reached the inbox. If it does not
arrive, check the mail server's log (for Postfix, `sudo journalctl -u postfix`) and the spam
folder. Then resolve the test incident, using its `id` from the second command:

```bash
curl -X POST "http://127.0.0.1/api/v1/incidents/<id>/resolve"
```

## Troubleshooting

| Problem | Check |
| --- | --- |
| rsyslog does not restart or does not listen on 514 | `sudo rsyslogd -N1`, `sudo journalctl -u rsyslog -n 50`, and whether another listener uses port 514 |
| No files under `/var/log/remote/` | The sender is in `$AllowedSender`, firewalld allows it, and its forwarder is running |
| Files exist but no logs are stored | `docker compose logs collector`. An unreadable folder can produce no message: check `getent group logmon` shows GID 10001 and `sudo getfacl /var/log/remote /var/log/remote/*` shows the `logmon` group. Folders created before the ACL was set need `sudo setfacl -R -m g:logmon:rX /var/log/remote` |
| `migrate` fails | `docker compose logs migrate`. Check the password, grants and TCP access (step 4) |
| A container fails with a missing bind source | `/var/log/remote` does not exist (step 6) |
| `nginx` keeps restarting | `docker compose logs nginx`. Port 80 may be in use |
| API returns 403 | Add the client address to the `allow` lines in `deploy/nginx/nginx.conf`, then `docker compose restart nginx` |
| No alert email | `docker compose logs notifier`, `ALERT_RECIPIENTS` and `SMTP_*` in `.env`, and the mail server's log. A repeat of an open incident sends no new email. After 5 failed attempts a message is marked `failed` and is not retried |

After changing `.env`, run `docker compose up -d` to apply it.

## Using the API

From a client app VPS (or any address on the allow list):

```bash
curl "http://192.168.100.120/api/v1/health"
curl "http://192.168.100.120/api/v1/logs?host=db01&page_size=20"
curl "http://192.168.100.120/api/v1/incidents?status=open"
```

| Endpoint | Purpose |
| --- | --- |
| `GET /api/v1/logs` | Log viewer. Filters: `from`, `to`, `host`, `facility`, `severity`, `syslog_tag`, `process_id`, `message_type`, `category`, `subcategory`, `search`, `page`, `page_size`, `order` |
| `GET /api/v1/incidents` | Incidents. Filters: `status` (open/resolved), `severity`, `limit` |
| `POST /api/v1/incidents/{id}/resolve` | Mark an incident resolved |
| `GET /api/v1/health` | Liveness |
| `GET /docs` | Interactive API documentation |

Responses use the `{"success": true, "data": ...}` envelope.

## Operations

```bash
docker compose ps                           # service status
docker compose logs -f collector            # watch ingestion
sudo journalctl -u rsyslog -n 50            # rsyslog errors and refused senders
sudo ls -R /var/log/remote
docker compose down                         # stop logmon; host services keep running
```

Update after a code or config change: copy the changed files to the server, then run
`docker compose up -d --build`. After an nginx config change, also run
`docker compose restart nginx`. A receiver config change needs the copy and rsyslog restart from
step 6. Data stays in the host's MariaDB. Received log files are rotated daily, keeping 14
rotations. `migrate` creates missing tables but does not alter existing ones.

## Configuration

Settings come from the `.env` file (used by Docker Compose) and from `LOGMON_*` environment
variables inside the containers.

| Variable | Default | Purpose |
| --- | --- | --- |
| `MYSQL_PASSWORD` | required | Database password |
| `MYSQL_HOST`, `MYSQL_PORT` | 127.0.0.1, 3306 | MariaDB server |
| `MYSQL_DATABASE`, `MYSQL_USER` | Syslog, rsyslog | Database and user |
| `LOGMON_SSH_FAILURE_THRESHOLD` | 5 | Failed SSH logins from one host that open an incident |
| `LOGMON_SSH_FAILURE_WINDOW_MINUTES` | 10 | Window for the SSH threshold |
| `SMTP_HOST`, `SMTP_PORT` | 127.0.0.1, 25 | Mail server. Set `SMTP_HOST=` (empty) to keep alerts queued |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | empty | Only if the mail server needs a login |
| `SMTP_SENDER`, `SMTP_STARTTLS` | logmon@localhost, false | Sender address and STARTTLS |
| `ALERT_RECIPIENTS` | empty | Comma-separated administrator addresses |

## What is detected

| Rule | Fires when | Severity |
| --- | --- | --- |
| `critical_service_stopped` | HAProxy, Keepalived or MariaDB is stopped | Critical |
| `critical_service_failed` | HAProxy, Keepalived or MariaDB fails | Critical |
| `mail_service_down` | Postfix is stopped or fails | Warning |
| `galera_unhealthy` | Galera logs non-Primary, not ready or desync | Critical |
| `filesystem_full` | Log shows "No space left on device" | Critical |
| `unexpected_user_created` | A new user account is created | Warning |
| `vip_failover` | Keepalived logs a MASTER, BACKUP or FAULT change | Warning |
| `ssh_bruteforce` | SSH failures from one host reach the threshold | Warning |
| `error_log` | Any log at error level or worse | Warning, or Critical for crit and above |

Each incident is keyed by rule, host and component. Repeats add to its count. Only a new
incident queues an email. After an incident is resolved, the next time its rule fires a new
incident opens.

## How it works (code)

- **Parsing** (`src/logmon/parsing.py`): RFC 5424, RFC 3164, `tag: message` lines, and anything
  else kept as `raw`. The original line is always stored. Missing fields stay `null`.
- **Classification** (`src/logmon/classification.py`): ordered regex rules map messages to
  category, subcategory, component and event name. Unmatched lines are `unclassified`.
- **Collection** (`src/logmon/collector.py`): reads only complete lines. Events and the file
  checkpoint are written in one transaction, so a crash neither loses nor duplicates events.
  Rotation is detected by inode change or by the file shrinking.
- **Incidents** (`src/logmon/rules.py`): the rules above.
- **Notifications** (`src/logmon/notifier.py`): messages stay `pending` until SMTP succeeds, and
  are marked `failed` after 5 attempts.

## Known limits

- The collector does not read rotated files. Lines written after its last pass and before the
  daily rotation (normally a few seconds, more if the collector is stopped) are not stored in
  the database. They remain in the rotated file.
- Plain TCP syslog and plain HTTP. There is no TLS anywhere in this deployment.
- The API has no authentication. Access is limited by the nginx allow list and the firewall.
- Only the log-based part of the design. Direct health checks are not implemented: HAProxy
  stats, Galera `wsrep_*` status queries, and heartbeat or receiver monitors.
- The MariaDB path has not been tested against a Galera cluster.
- Rule thresholds and patterns are a starting point. Tune them against real logs.
- A line that rsyslog cannot parse as a syslog message (for example a bare `Hello from lb01`)
  gets the first word as its host and the second as its program name. Senders should emit
  proper syslog headers.

## Development

```bash
uv sync                  # create .venv and install dependencies
uv run pytest            # run the test suite
uv run logmon --help     # command line entry points
```

Commands: `init-db`, `collect`, `notify`, `serve`. `collect` and `notify` also accept `--once`
for a single pass. Without a `.env` or `LOGMON_DATABASE_URL`, they use a local SQLite file.

## Project layout

```
src/logmon/
  config.py          settings (LOGMON_* environment variables)
  db.py              SQLAlchemy models and engine helpers
  parsing.py         syslog parsing and normalization
  classification.py  message classification and fingerprints
  collector.py       checkpointed file collector
  rules.py           analysis and incident engine
  notifier.py        SMTP outbox worker
  api.py             FastAPI application
  cli.py             command line entry points
deploy/
  rsyslog/server/    host rsyslog drop-in (IP names, allow list) and logrotate rule
  rsyslog/client/    forwarder for each VM, HAProxy and MariaDB logging snippets
  nginx/nginx.conf   reverse proxy and client allow list
tests/               pytest suite
Dockerfile           application image (API, collector, notifier, migrate)
docker-compose.yml   logmon and nginx containers
.env.example         settings template
```
