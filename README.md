# logmon: centralized log monitoring

Centralized log monitoring for the load balancers (HAProxy), the Galera database nodes and the
portal. Syslog is received by rsyslog, parsed and classified in Python, stored in MariaDB,
checked by rules that open incidents, and exposed through a REST API behind nginx.

Everything runs in Docker on one Linux VPS, the rsyslog server. The other servers are separate
VMs that reach it by IP. The stack uses plain TCP syslog and plain HTTP (no TLS).

Python project managed with [uv](https://docs.astral.sh/uv/).

## Architecture

| Host | IP | Runs | Sends logs |
| --- | --- | --- | --- |
| rsyslog server (Linux VPS) | 192.168.100.120 | Docker: rsyslog, MariaDB, migrate, API, collector, notifier, nginx | — |
| lb01 | 192.168.100.101 | HAProxy + Keepalived, rsyslog client | yes |
| lb02 | 192.168.100.102 | HAProxy + Keepalived, rsyslog client | yes |
| db01 | 192.168.100.111 | Galera (MariaDB), rsyslog client | yes |
| db02 | 192.168.100.112 | Galera (MariaDB), rsyslog client | yes |
| db03 | 192.168.100.133 | Galera (MariaDB), rsyslog client | yes |
| portal | 192.168.100.150 | Student/Admin portal, rsyslog client | yes |

Only the rsyslog server runs Docker. Clients reach it by IP only.

### How a log line flows

1. A VM's rsyslog forwards every message over TCP 514 to 192.168.100.120.
2. The receiver accepts the message only from the addresses in its allow list. It names the
   sender by IP (table below) and writes `/var/log/remote/<name>/<program>.log`.
3. The collector reads new complete lines, parses them (RFC 5424, RFC 3164 or raw), classifies
   them and stores them in MariaDB. Rules run in the same transaction.
4. A rule that fires opens an incident, or adds to an open one. A new incident queues an email.
5. The notifier sends queued emails over SMTP.
6. Client apps read the data through nginx on port 80, which allows only listed addresses.

### Name mapping (by IP)

The receiver names each VM by its IP address, not by the hostname the VM announces. The mapping
is in `deploy/rsyslog/rsyslog.conf`:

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
and the `$AllowedSender` line in `rsyslog.conf`, then rebuild rsyslog.

## Deploy on the rsyslog server (Linux VPS)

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
nano .env        # set MYSQL_ROOT_PASSWORD and MYSQL_PASSWORD; set SMTP_* and ALERT_RECIPIENTS if needed
```

Do not copy `.venv`, `.env` or `*.db` from a development machine. `.env` is git-ignored.

### 3. Check the allow lists

- `deploy/rsyslog/rsyslog.conf`: the `$AllowedSender` line must list every VM address above.
- `deploy/nginx/nginx.conf`: the `allow` lines must list the client app VPS address. The
  current file allows 127.0.0.1 and 192.168.100.0/24. Add the client app address there.

### 4. Start the stack

```bash
cd /opt/logmon
docker compose up -d --build
docker compose ps
```

`migrate` should show `Exited (0)`. `mariadb` and `api` should show `healthy`.

### 5. Open the firewall (firewalld)

Allow only the sources that need access:

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="192.168.100.0/24" port port="514" protocol="tcp" accept'
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="<client-app-ip>" port port="80" protocol="tcp" accept'
sudo firewall-cmd --reload
sudo firewall-cmd --list-all
```

Docker-published ports (514 and 80) are forwarded by Docker's own rules, so firewalld rules
like these do not filter them. The restriction is enforced by the application allow lists:
the `$AllowedSender` line in `rsyslog.conf` (port 514) and the `allow` lines in `nginx.conf`
(port 80). Keep those lists correct. To filter at the firewall too, add rules to Docker's
`DOCKER-USER` chain.

The API is published on 127.0.0.1 only, so it is reachable through nginx, not directly.

### CentOS and SELinux

If SELinux is enforcing (`getenforce`), bind-mounted files need the right label. The nginx
config is mounted with `:ro,z` in `docker-compose.yml` for this reason. If a container logs
"permission denied" on a mounted file, check `sudo ausearch -m avc -ts recent`. Do not turn
SELinux off. Fix the label instead.

### Services

| Service | Role | Host port |
| --- | --- | --- |
| `rsyslog` | TCP syslog receiver, writes `/var/log/remote/<name>/<program>.log` | 514/tcp |
| `mariadb` | Database (MariaDB 11.4, Galera-compatible) | none |
| `migrate` | Creates the tables once, then exits | none |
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
docker compose exec rsyslog sh -c 'ls /var/log/remote/ && tail -n 3 /var/log/remote/lb01/*.log'
```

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
docker compose logs rsyslog --tail 50       # senders and refused connections
docker compose exec rsyslog ls -R /var/log/remote
docker compose down                         # stop, keep data
docker compose down -v                      # stop and delete ALL data
```

Update after a code or config change: copy the changed files to the server, then run
`docker compose up -d --build`. Data stays in the Docker volumes.

## Configuration

Settings come from the `.env` file (used by Docker Compose) and from `LOGMON_*` environment
variables inside the containers.

| Variable | Default | Purpose |
| --- | --- | --- |
| `MYSQL_ROOT_PASSWORD`, `MYSQL_PASSWORD` | required | Database passwords |
| `API_PORT` | 8000 | API port on 127.0.0.1 of the server |
| `SYSLOG_PORT` | 514 | Syslog port on the server |
| `NGINX_HTTP_PORT` | 80 | Port for client apps |
| `LOGMON_SSH_FAILURE_THRESHOLD` | 5 | Failed SSH logins from one host that open an incident |
| `LOGMON_SSH_FAILURE_WINDOW_MINUTES` | 10 | Window for the SSH threshold |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD` | empty, 587 | SMTP server. Leave `SMTP_HOST` empty to keep alerts queued |
| `SMTP_SENDER`, `SMTP_STARTTLS` | logmon@localhost, true | Sender address and STARTTLS for SMTP |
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

Commands: `init-db`, `collect`, `notify`, `serve`. Each command also accepts `--once` for a
single pass.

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
  rsyslog/           receiver image, receiver config (IP names, allow list), client config
  rsyslog/client/    forwarder for each VM, HAProxy and MariaDB logging snippets
  nginx/nginx.conf   reverse proxy and client allow list
tests/               pytest suite
Dockerfile           application image (API, collector, notifier, migrate)
docker-compose.yml   the full stack
.env.example         settings template
```
