# logmon: log query API

A read-only REST API over the logs that rsyslog stores in MariaDB (`Syslog.SystemEvents`),
for the load balancers (HAProxy), the Galera database nodes and the portal.

```
other servers --syslog--> rsyslog on the VPS --> MariaDB Syslog.SystemEvents
                                                        ^ read only
              client --HTTP :8080--> nginx --> logmon API
```

rsyslog and MariaDB are the services already running on the VPS (192.168.100.120). Docker runs
only the API and nginx. logmon does not receive, collect or write logs, and creates no tables.
There is no TLS.

Python project managed with [uv](https://docs.astral.sh/uv/).

## Deploy on the VPS

The VPS needs rsyslog already saving logs to the database through `ommysql`.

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

### 2. Check the logs are in the database

```bash
mysql -h 127.0.0.1 -u rsyslog -p Syslog -e "DESCRIBE SystemEvents; SELECT ID, ReceivedAt, DeviceReportedTime, FromHost, Facility, Priority, SysLogTag, Message FROM SystemEvents ORDER BY ID DESC LIMIT 5; SELECT NOW(), UTC_TIMESTAMP();"
```

- logmon reads the columns named in that query (the standard rsyslog table). If the query
  fails with an unknown column or table, the API cannot read your table as it is.
- The newest rows should be recent, and include the other servers in `FromHost`. If not, fix
  the rsyslog setup first: logmon only shows what is in this table. To receive from other
  servers, rsyslog needs a listener such as `module(load="imtcp")` and
  `input(type="imtcp" port="514")`, loaded once, with their messages reaching the `ommysql`
  action. Check with `sudo rsyslogd -N1` and `sudo ss -ltnp | grep ':514 '`, and open TCP 514 in
  firewalld for those servers.
- The login only needs `SELECT` on `Syslog.SystemEvents`. A separate read-only user is safer
  than the `rsyslog` user, which can write:
  ```sql
  CREATE USER 'logmon'@'localhost' IDENTIFIED BY '<password>';
  GRANT SELECT ON Syslog.SystemEvents TO 'logmon'@'localhost';
  ```
  Then set `MYSQL_USER` and `MYSQL_PASSWORD` in `.env` to match.

**If you installed an earlier version of logmon**, remove its rsyslog file. It sends remote logs
to files and keeps them **out of the database**:

```bash
sudo rm -f /etc/rsyslog.d/10-logmon-receiver.conf /etc/logrotate.d/logmon
sudo rsyslogd -N1 && sudo systemctl restart rsyslog
```

If you removed or commented out your own port 514 listener when installing it, restore that.

### 3. Create the environment file

```bash
cd /opt/logmon        # where you cloned or copied this repo
cp .env.example .env
chmod 600 .env        # it holds the database password
nano .env             # set MYSQL_PASSWORD and DB_UTC_OFFSET
```

`DB_UTC_OFFSET` is the time zone of the stored times. Compare `DeviceReportedTime` of a new row
with `UTC_TIMESTAMP()` from step 2: if it is 6 hours ahead, use `+06:00`; if they match, use
`+00:00`. rsyslog stores local time by default. One offset applies to all rows, so senders in
different time zones, or daylight saving changes, are not handled.

### 4. Start

Ports 8080 and 8000 must be free.

```bash
docker compose up -d --build --remove-orphans
docker compose ps
curl "http://127.0.0.1:8080/api/v1/logs?page_size=5"
```

`api` should show `healthy`. The health check does not test the database; the `logs` request
does. `--remove-orphans` removes containers left over from earlier versions.

### 5. Allow your clients

nginx allows 127.0.0.1 and 192.168.100.0/24 (`deploy/nginx/nginx.conf`). Add an `allow` line
for any other address, then run `docker compose restart nginx`.

Open the port in firewalld, once per client address. Use the zone that handles the client
(`sudo firewall-cmd --get-active-zones`):

```bash
sudo firewall-cmd --permanent --zone=<zone> --add-rich-rule='rule family="ipv4" source address="<client-ip>" port port="8080" protocol="tcp" accept'
sudo firewall-cmd --reload
```

## Client VMs (lb01, lb02, db01, db02, db03, portal)

Set up each VM once.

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

Test from any VM with `logger -t logmon-test "hello from $(hostname)"`, then on the VPS or a
client: `curl "http://192.168.100.120:8080/api/v1/logs?search=hello+from"`.

## Using the API

From another computer use `http://192.168.100.120:8080`; on the VPS, `http://127.0.0.1:8080`.
In Windows PowerShell type `curl.exe`, not `curl`.

| Endpoint | Purpose |
| --- | --- |
| `GET /api/v1/logs` | Query logs |
| `GET /api/v1/health` | Liveness |
| `GET /docs` | Interactive documentation (the page needs internet access for its scripts) |

| Filter | Meaning |
| --- | --- |
| `from`, `to` | Time range on the sender's reported time. ISO 8601, UTC unless an offset is given. Write `+` as `%2B` in a URL |
| `host` | Exact `FromHost` value |
| `facility` | For example `daemon`, `authpriv`, `local0` |
| `severity` | `emerg`, `alert`, `crit`, `err`, `warning`, `notice`, `info`, `debug` (exact match) |
| `syslog_tag` | Program name, for example `sshd` |
| `process_id` | Process ID |
| `search` | Text in the message |
| `page`, `page_size` | Pagination (`page_size` up to 500, default 50) |
| `order` | `desc` (default) or `asc` |

Responses use the `{"success": true, "data": ...}` envelope; dates are in UTC. Each item also has
`category`, `subcategory`, `message_type`, `component` and `event_name`, worked out from the
message when it is read (`src/logmon/classification.py`). They cannot be used as filters; the
API answers 400 if you try.

## Troubleshooting

| Problem | Check |
| --- | --- |
| `{"detail":"Not Found"}` | The URL path. There is no page at `/` |
| `500 Internal Server Error` | `docker compose logs api --tail 50`: database login, grants, or column names |
| `items` is empty | Remove all filters. Then check the table with the query in step 2 |
| Times are shifted by some hours | `DB_UTC_OFFSET`, then `docker compose up -d` |
| Connection times out | The firewall rule and zone, and the client address |
| `403 Forbidden` | The `allow` lines in `nginx.conf` |
| `nginx` keeps restarting | `docker compose logs nginx`. Port 8080 may be in use |

## Operations

```bash
docker compose ps
docker compose logs -f api
docker compose down               # stop logmon; rsyslog and MariaDB keep running
docker compose up -d --build      # apply a code or .env change
docker compose restart nginx      # apply an nginx.conf change
```

## Known limits

- The API has no authentication. Access is limited by the nginx allow list and the firewall.
- Plain HTTP and plain TCP syslog.
- No incidents, detection rules or alerts: this is a log query API only.
- The standard `SystemEvents` table has no indexes for these filters, and logmon adds none, so
  queries slow down as it grows. logmon also does not delete old rows. A database administrator
  can add an index on `DeviceReportedTime` and set up retention.
- Not tested against a real MariaDB server; the tests use SQLite.

## Development

```bash
uv sync
uv run pytest
uv run logmon serve     # needs LOGMON_DATABASE_URL pointing at a database with SystemEvents
```

## Project layout

```
src/logmon/
  api.py             log query API
  db.py              read-only mapping of SystemEvents
  classification.py  message classification
  config.py          settings (LOGMON_* environment variables)
  cli.py             serve command
deploy/
  rsyslog/client/    log forwarding and logging snippets for the other servers
  nginx/nginx.conf   reverse proxy and client allow list
tests/               pytest suite
```
