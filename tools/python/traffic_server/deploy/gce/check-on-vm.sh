#!/bin/bash
# What was looked at on the VM traffic-reports, see README.md. From the root of the repository:
#   g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'bash -s' \
#     < tools/python/traffic_server/deploy/gce/check-on-vm.sh
# It prints versions, units, listening sockets, the bucket access of the VM's service account (HTTP
# codes only: the token is in a variable, never printed), what happens with the report server
# stopped, and the journals. It stops the report server for a few seconds: the evidence is lost.
set -u

echo "## versions"
python3 --version
caddy version
echo "## units"
systemctl is-active traffic-reports caddy
systemctl show traffic-reports -p User -p Restart -p UMask -p NoNewPrivileges -p ProtectSystem -p ProtectProc \
  -p PrivateTmp -p MemoryDenyWriteExecute -p SystemCallFilter | cut -c1-120
echo "## listening (nothing on 2019; 8081 on 127.0.0.1 only)"
sudo ss -ltnp | grep -E 'python|caddy'

echo "## bucket access of the service account"
token=$(curl -s -H 'Metadata-Flavor: Google' \
  http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')
objects=https://storage.googleapis.com/storage/v1/b/greenlight-maps-traffic-private/o
upload="https://storage.googleapis.com/upload/storage/v1/b/greenlight-maps-traffic-private/o?uploadType=media"
code() { curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $token" "$@"; }
echo "read roads/261110/US_Minnesota_Minneapolis.reportable.json: $(code "$objects/roads%2F261110%2FUS_Minnesota_Minneapolis.reportable.json?alt=media")"
echo "read roads/manifest.json: $(code "$objects/roads%2Fmanifest.json?alt=media")"
echo "read gs://greenlight-maps-traffic-deploy/traffic_server.tar.gz: $(code "https://storage.googleapis.com/storage/v1/b/greenlight-maps-traffic-deploy/o/traffic_server.tar.gz?alt=media")"
echo "metadata traffic-code-sha256: $(curl -s -H 'Metadata-Flavor: Google' \
  http://metadata.google.internal/computeMetadata/v1/instance/attributes/traffic-code-sha256)"
echo "installed: $(cat /opt/traffic/CODE_SHA256)"
echo "read match/261110/US_Minnesota_Minneapolis.match.json: $(code "$objects/match%2F261110%2FUS_Minnesota_Minneapolis.match.json?alt=media")"
echo "read state/samples.json: $(code "$objects/state%2Fsamples.json?alt=media")"
echo "list the bucket: $(code "$objects?prefix=roads/")"
echo "write roads/iam-test: $(code -X POST --data x -H 'Content-Type: text/plain' "$upload&name=roads/iam-test")"
echo "write match/iam-test: $(code -X POST --data x -H 'Content-Type: text/plain' "$upload&name=match/iam-test")"
echo "read crowd/state.json: $(code "$objects/crowd%2Fstate.json?alt=media")"
unset token

echo "## the report server stopped: a report is answered 502, and Caddy logs nothing of it"
since=$(date '+%Y-%m-%d %H:%M:%S')
sudo systemctl stop traffic-reports
host=$(systemctl show caddy -p Environment | sed -n 's/.*TRAFFIC_HOST=\([^ ]*\).*/\1/p')
curl -s -o /dev/null -w '%{http_code}\n' -X POST --data '{}' --resolve "$host:443:127.0.0.1" "https://$host/report"
sudo systemctl start traffic-reports
sleep 2
echo "caddy lines since $since: $(sudo journalctl --namespace caddy -u caddy --since "$since" --no-pager -o cat | wc -l)"

echo "## journal of traffic-reports"
sudo journalctl -u traffic-reports --no-pager -o cat | tail -20
echo "## journal of caddy (namespace caddy, in memory), without the environment printed at start"
sudo journalctl --namespace caddy -u caddy --no-pager -o cat | grep -vE '^[A-Za-z_.]+=' | tail -30
echo "## IPv4 addresses anywhere in the caddy journal"
sudo journalctl --namespace caddy --no-pager -o cat | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | sort | uniq -c
echo "## IPv4 addresses in the default journal (sshd: who connected)"
sudo journalctl --no-pager -o cat | grep -oE '([0-9]{1,3}\.){3}[0-9]{1,3}' | sort | uniq -c | sort -rn | head -15
