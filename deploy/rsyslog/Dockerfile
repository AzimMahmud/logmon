# rsyslog receiver: accepts TCP syslog from the servers and writes one file per host/program.
FROM debian:bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends rsyslog bsdutils \
 && rm -rf /var/lib/apt/lists/*

# Same GID as the logmon app user, so the collector can read the files (see rsyslog.conf).
RUN groupadd --system --gid 10001 logmon

COPY rsyslog.conf /etc/rsyslog.conf

EXPOSE 514/tcp

# -n: stay in the foreground so the container keeps running.
CMD ["rsyslogd", "-n", "-f", "/etc/rsyslog.conf"]
