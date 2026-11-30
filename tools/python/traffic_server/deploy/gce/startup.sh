#!/bin/bash
# The startup script of the VM traffic-reports (instance metadata startup-script), see README.md.
#
# Runs as root at every boot, and again with `sudo google_metadata_script_runner startup`. Each run
# installs what is missing, fetches traffic_server.tar.gz from the deploy bucket, checks it against
# the SHA-256 in the instance metadata (traffic-code-sha256), puts it in /opt/traffic and restarts the
# report server and Caddy: running it again updates the code. A tarball that does not match is not
# installed: the script stops there, and the version installed before keeps running.
#
# Nothing here prints the access token: it goes to curl in a file only root can read, not on a
# command line, and the script does not trace its commands (no set -x). Its output goes to the
# journal of google-startup-scripts.service and to the serial console.
set -euo pipefail

# Only the operator writes this bucket (README.md); the VM's service account reads it.
BUCKET=greenlight-maps-traffic-deploy
OBJECT=traffic_server.tar.gz
METADATA=http://metadata.google.internal/computeMetadata/v1
export DEBIAN_FRONTEND=noninteractive

# Caddy from its own Debian repository (https://caddyserver.com/docs/install#debian-ubuntu-raspbian),
# and unattended upgrades for Debian and for Caddy. The source list is written here, not downloaded,
# and again at every run.
write_caddy_list() {
  cat >/etc/apt/sources.list.d/caddy-stable.list <<'EOF'
deb [signed-by=/usr/share/keyrings/caddy-stable-archive-keyring.gpg] https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main
EOF
  chmod 644 /etc/apt/sources.list.d/caddy-stable.list
}
if ! command -v caddy >/dev/null || [ ! -f /etc/apt/apt.conf.d/52traffic-unattended-upgrades ]; then
  apt-get update
  apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl gnupg unattended-upgrades
  # Caddy's install page gives no fingerprint for this key, so none is pinned here (README.md). Its
  # fingerprint goes to the log, for the operator to compare.
  curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key >"/tmp/caddy-stable.key"
  echo "Caddy's repository key: $(gpg --batch --show-keys --with-colons /tmp/caddy-stable.key \
    | awk -F: '$1 == "fpr" { print $10; exit }')"
  gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg /tmp/caddy-stable.key
  rm -f /tmp/caddy-stable.key
  chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  write_caddy_list
  apt-get update
  apt-get install -y caddy
  cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
  # The default origins are Debian's; Caddy is the part that faces the internet.
  cat >/etc/apt/apt.conf.d/52traffic-unattended-upgrades <<'EOF'
Unattended-Upgrade::Origins-Pattern:: "site=dl.cloudsmith.io,component=main";
EOF
fi
write_caddy_list
# The package needs Python 3.11 or newer, as Debian 12 has.
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'

id traffic >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin traffic

# The code: the token of the VM's service account from the metadata server, then the object.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
chmod 700 "$work"
curl -sSf --retry 5 -H 'Metadata-Flavor: Google' "$METADATA/instance/service-accounts/default/token" \
  | python3 -c 'import json, sys; print("Authorization: Bearer " + json.load(sys.stdin)["access_token"])' \
  >"$work/auth"
curl -sSf --retry 5 -H @"$work/auth" -o "$work/code.tar.gz" \
  "https://storage.googleapis.com/storage/v1/b/$BUCKET/o/$OBJECT?alt=media"
rm -f "$work/auth"
# The SHA-256 the operator set when uploading it. Who can write the bucket cannot set it: that needs
# compute.instances.setMetadata on this VM.
expected=$(curl -sSf --retry 5 -H 'Metadata-Flavor: Google' "$METADATA/instance/attributes/traffic-code-sha256" \
  || true)
case "$expected" in
  *[!0-9a-f]* | "") echo "No SHA-256 in the metadata key traffic-code-sha256: not installed" >&2; exit 1 ;;
esac
if [ ${#expected} -ne 64 ] || ! echo "$expected  $work/code.tar.gz" | sha256sum --check --status; then
  echo "traffic_server.tar.gz does not match traffic-code-sha256: not installed" >&2
  exit 1
fi

rm -rf /opt/traffic.new
mkdir -p /opt/traffic.new
tar -xzf "$work/code.tar.gz" -C /opt/traffic.new --no-same-owner --no-same-permissions
test -f /opt/traffic.new/traffic_server/__main__.py
echo "$expected" >/opt/traffic.new/CODE_SHA256
chmod -R u=rwX,go=rX /opt/traffic.new
rm -rf /opt/traffic.old
if [ -d /opt/traffic ]; then mv /opt/traffic /opt/traffic.old; fi
mv /opt/traffic.new /opt/traffic
rm -rf /opt/traffic.old

# The unit and the Caddyfile come with the code. The name of the site is the metadata key traffic-host
# (a name whose A record is the external address); without it, the external address with dashes at
# sslip.io, for development. Caddy reads it from TRAFFIC_HOST.
deploy=/opt/traffic/traffic_server/deploy/gce
address=$(curl -sSf --retry 5 -H 'Metadata-Flavor: Google' \
  "$METADATA/instance/network-interfaces/0/access-configs/0/external-ip")
case "$address" in
  *[!0-9.]* | "") echo "Not an IPv4 address: $address" >&2; exit 1 ;;
esac
install -m 644 "$deploy/traffic-reports.service" /etc/systemd/system/traffic-reports.service
install -m 644 "$deploy/Caddyfile" /etc/caddy/Caddyfile
install -d /etc/systemd/system/caddy.service.d /etc/systemd/journald@caddy.conf.d
host=$(curl -sSf --retry 5 -H 'Metadata-Flavor: Google' "$METADATA/instance/attributes/traffic-host" || true)
case "$host" in
  "") host="${address//./-}.sslip.io" ;;
  *[!a-z0-9.-]* | .* | *. | -*) echo "Not a host name in traffic-host: $host" >&2; exit 1 ;;
esac
printf '[Service]\nEnvironment=TRAFFIC_HOST=%s\n' "$host" >/etc/systemd/system/caddy.service.d/traffic.conf
# Caddy's journal is its own namespace and stays in memory: gone at a reboot. See README.md, "What is logged".
cat >/etc/systemd/journald@caddy.conf.d/traffic.conf <<'EOF'
[Journal]
Storage=volatile
EOF
printf '[Service]\nLogNamespace=caddy\n' >/etc/systemd/system/caddy.service.d/journal.conf

systemctl daemon-reload
systemctl enable traffic-reports.service caddy.service
systemctl restart traffic-reports.service
# Restart, not reload: the packaged unit reloads through the admin API, which the Caddyfile turns off.
systemctl restart caddy.service
echo "traffic-reports and caddy (re)started for $host"
