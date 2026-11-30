# The report server on a Compute Engine VM

`python3 -m traffic_server reports` (see `docs/TRAFFIC_SERVER.md`, *Crowd reports*) on one small VM
in the project `greenlight-maps-traffic`, behind Caddy, which gets the certificate and is the only
thing that faces the internet.

| Resource | Name and setting |
| --- | --- |
| VM | `traffic-reports`, `us-central1-a`, `e2-micro`, Debian 12, 10 GB `pd-standard`, Shielded VM, network tag `traffic-reports` |
| Address | `traffic-reports` (static, `us-central1`, Premium tier, the default): `34.28.196.30` |
| URL | `https://greenlight.syntroit.com/report` since 2026-11-30 (A record at the domain's registrar, metadata key `traffic-host`; Let's Encrypt certificate, issued on the first try). Before: `https://34-28-196-30.sslip.io/report`, which `startup.sh` still uses when `traffic-host` is not set. Commands below that name the `sslip.io` host are as they were run then |
| Firewall | `traffic-reports-web`: tcp 80 and 443 from anywhere to the tag `traffic-reports`. SSH only through IAP: `default-allow-ssh` allows tcp 22 from `35.235.240.0/20` (Google's IAP range) only, and `default-allow-rdp` is deleted; `gcloud compute ssh … --tunnel-through-iap` |
| Service account | `traffic-reports@greenlight-maps-traffic.iam.gserviceaccount.com`, no project role; scope `devstorage.read_write` only |
| Bucket access | on `gs://greenlight-maps-traffic-private`, by IAM conditions (below: `roads/` read, `crowd/` read and write), and `roles/storage.objectViewer` on `gs://greenlight-maps-traffic-deploy` |
| Code | `gs://greenlight-maps-traffic-deploy/traffic_server.tar.gz`: `traffic_server/*.py` and the unit and Caddyfile of this directory; installed only if it matches the instance metadata `traffic-code-sha256` (since 2026-11-30 00:03Z, [After the security audit](#after-the-security-audit-2026-11-29)) |

The files here:

- `startup.sh`: the instance metadata `startup-script`. At every boot (and when run again by hand)
  it installs Caddy from its Debian repository and unattended upgrades if missing, fetches the
  tarball with the VM's token from the metadata server and `curl`, checks its SHA-256 against the
  instance metadata `traffic-code-sha256` (a tarball that does not match, or no value, stops the
  script: the version installed before keeps running), replaces `/opt/traffic`, installs the unit
  and the Caddyfile and restarts both services.
- `traffic-reports.service`: the report server as the system user `traffic` (no shell, no home),
  on `127.0.0.1:8081` only (not `::`), `--trust-forwarded`, `Restart=always`, hardened.
- `Caddyfile`: `https://<TRAFFIC_HOST>`, `POST /report` to `127.0.0.1:8081`,
  everything else 404; no access log, no admin API (`admin off`), only the `tls` loggers.
- `check-on-vm.sh`: what was looked at on the VM (run through `g compute ssh … --command 'bash -s'`).

The unit's hardening: `UMask=0077`, `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`,
`PrivateTmp`, `PrivateDevices`, `ProtectProc=invisible`, `SystemCallFilter=@system-service`,
`MemoryDenyWriteExecute`, `CapabilityBoundingSet=` (none), `RestrictAddressFamilies`, the
`Protect*`/`Restrict*` kernel options, `MemoryMax=256M` and `LimitCORE=0` (a core file would hold
the salt and the hashes). With all of them the server starts, serves and writes the state (checked
on the VM). The VM has no swap (`free -m`: `Swap: 0`, checked 2026-11-28), so the server's memory
does not reach the disk that way either.

Caddy's admin API is off, so nothing on the machine can reconfigure it. The packaged unit's
`ExecReload` (`caddy reload`) goes through that API and so fails: `startup.sh` restarts Caddy
instead, and so should anyone (`systemctl restart caddy`; `stop` works, it is a signal).

Caddy's repository key is fetched from Cloudsmith over HTTPS as Caddy's install page says
(https://caddyserver.com/docs/install#debian-ubuntu-raspbian). That page gives no fingerprint, so
none is pinned. (The key installed on 2026-11-28 is `6576 0C51 EDEA 2017 CEA2 CA15 155B 6D79 CA56 EA34`,
`Caddy Web Server <contact@caddyserver.com>`, read from the key itself, which proves nothing.)
`startup.sh` prints the fingerprint of the key it fetches to its log (the serial console). **To
pin it:** once Caddy publishes the fingerprint on a page of its own (not Cloudsmith's), put it in
`startup.sh` and refuse a key with another one; read 2026-11-29, the install page still gives none.
On 2026-11-30 no boot log had the line any more (the journal starts at the reboot of 2026-11-29
02:17Z and the serial console no longer holds it); the keyring installed on the VM shows the same
primary key, `65760C51EDEA2017CEA2CA15155B6D79CA56EA34`, with the subkeys
`15136FB52CCAE0C37FD951B45884A18B779C85D1`, `D59FC5219C50B989D95FCE4E531A6B20FA058A70` and
`2F5C3BE9886ACD2913299EFBABA1F9B8875A6661` (read from the keyring, which proves nothing either).
The source list is written by `startup.sh`, not downloaded.

## Rules for running it

- `--trust-forwarded` is required behind Caddy: without it every phone is one sender, `127.0.0.1`.
- Caddy must be the only proxy in front. The server takes the last entry of `X-Forwarded-For`,
  which Caddy writes (it trusts no incoming one). Another proxy or a CDN in front would make that
  entry its own address, and all phones one sender again.
- The server listens on `127.0.0.1` only.
- The VM is IPv4-only on purpose (subnet and NIC `IPV4_ONLY`, no AAAA record for the `sslip.io`
  name, and `startup.sh` refuses a non-IPv4 address). The server counts an IPv6 /64 as one sender
  (`report_server.sender_address`), so IPv6 could be switched on; until it is, phones on IPv6-only
  mobile networks arrive through their carrier's NAT64, many behind one IPv4 address, and share one
  sender. Check that the /64 rule is still in the code before adding an AAAA record or an IPv6 NIC.
- Caddy protects against slow clients: `read_header 5s`, `read_body 10s`, `write 10s`, `idle 30s`,
  and a body of at most 1 KB for `/report` (the server takes 512 bytes), read whole before the
  server is contacted (`request_buffers 1KB`, which needs Caddy v2.7.0 or newer: check
  `caddy version` in `check-on-vm.sh`'s output) and at most 32 connections to the server
  (`max_conns_per_host`, Caddy v2.5.0 or newer). The server has its own bounds as well: 40 requests
  at a time (`503` beyond), 5 s and 96 KiB for a whole request (`docs/TRAFFIC_SERVER.md`, *Crowd
  reports*). HTTP/3 is off (the firewall opens TCP only).
- The process exits 0 if its serving thread dies; the unit has `Restart=always`.
- A restart of the report server (a new tarball, a reboot, a crash) loses all evidence, by design:
  the jams then need three senders again.

## What is logged, and where

| Where | What | Client addresses? |
| --- | --- | --- |
| `journalctl -u traffic-reports` | start, stop, failures by exception type only, the state of the road manifest when it changes, and once an hour a line of totals (reports taken, used, `429`, unknown region, unused otherwise; evidence entries and senders now): numbers only | no |
| `journalctl --namespace caddy -u caddy` | Caddy's own log, only its `tls` loggers at `INFO` and above (certificate maintenance, obtaining, renewing, failures), and the environment Caddy prints at start (`--environ`). Kept in memory only (`Storage=volatile` for the journal namespace `caddy`), so gone at a reboot | no: neither a phone's nor anyone else's. (Before the allowlist, the `http` logger wrote the addresses of Let's Encrypt's validators at issuance; those lines were removed with `journalctl --namespace caddy --rotate --vacuum-time=1s`) |
| `journalctl -u caddy` (default namespace, and `/var/log/syslog` through rsyslog) | systemd's start/stop lines of the unit | no |
| `journalctl -u ssh`, `/var/log/auth.log` | sshd: the address of whoever connects. Since port 22 is open to IAP only, that is Google's IAP range (`35.235.240.0/20`); before, the Mac and an internet scanner | not phones' |
| Cloud Logging | nothing from the VM: the guest agent cannot write there (scope `devstorage.read_write` only; it says `Cannot connect to cloud logging`) | no |

- No `log` directive in the site, so no access log. The Debian package's default Caddyfile is
  replaced; its global options add none either (`/etc/caddy/Caddyfile` is the only configuration).
- Caddy's log is an allowlist (`include tls`). Left out with everything else: `http.log.error` and
  `http.handlers.reverse_proxy`, which can carry the request with `remote_ip`, and the `http`
  logger, whose HTTP-challenge lines name the validators' addresses. A certificate that cannot be
  obtained or renewed still shows (`tls.obtain`, `tls.renew`). A Caddy that cannot start writes
  `Error: …` to stderr outside the logger, and the unit fails. Checked by stopping the report server:
  `POST /report` gave 502 and Caddy logged no line (`check-on-vm.sh`).
- Go's server messages (TLS handshake errors, with the remote address) are logged by Caddy at
  `DEBUG` under `http.stdlib`, out of the allowlist anyway: garbage sent to port 443, a wrong SNI
  and a connection that sent nothing for 8 s left no line.
- Google: VPC flow logs are off on the `default` subnet of `us-central1`, logging is off on the
  firewall rules, Data Access audit logs are off (no `auditConfigs`), and no Ops Agent is installed.
  The Admin Activity audit log records the commands below (who, which resource).

## Commands, in order, as they were run on 2026-11-28

`g` stands for `gcloud --configuration <your gcloud configuration> --project greenlight-maps-traffic`. Run from
the root of the repository.

```bash
g(){ gcloud --configuration <your gcloud configuration> --project greenlight-maps-traffic "$@"; }

# Looking first. The private bucket has uniform bucket-level access (needed for IAM conditions).
g storage buckets describe gs://greenlight-maps-traffic-private \
  --format="yaml(uniform_bucket_level_access,location,public_access_prevention)"
g iam service-accounts list --format="value(email)"
g compute instances list            # failed: the Compute Engine API was not enabled
g compute addresses list            # likewise
g compute firewall-rules list       # likewise
g services list --enabled --format="value(config.name)"

# The road indexes, uploaded by the rematch agent on the Mac
# (launchctl kickstart gui/$(id -u)/app.greenlightmaps.traffic-rematch).
g storage ls -l gs://greenlight-maps-traffic-private/roads/261110/
g storage cat gs://greenlight-maps-traffic-private/roads/261110/US_Minnesota_Minneapolis.reportable.json

# Compute Engine. Enabling it created the network `default` with Google's four rules:
# default-allow-icmp, default-allow-internal, default-allow-rdp (3389), default-allow-ssh (22).
g services enable compute.googleapis.com
g compute networks list
g compute firewall-rules list
g compute networks subnets list --filter="region:us-central1"

# The service account and what it may do in the private bucket.
g iam service-accounts create traffic-reports \
  --display-name="Traffic report server (VM traffic-reports)" \
  --description="Reads roads/ and deploy/, writes crowd/ of the private bucket. No other role."
SA=traffic-reports@greenlight-maps-traffic.iam.gserviceaccount.com
P='projects/_/buckets/greenlight-maps-traffic-private/objects'
g storage buckets add-iam-policy-binding gs://greenlight-maps-traffic-private \
  --member=serviceAccount:$SA --role=roles/storage.objectViewer \
  --condition="title=traffic-reports-read,description=Road indexes and the code of the report server,expression=resource.name.startsWith(\"$P/roads/\") || resource.name.startsWith(\"$P/deploy/\")"
g storage buckets add-iam-policy-binding gs://greenlight-maps-traffic-private \
  --member=serviceAccount:$SA --role=roles/storage.objectUser \
  --condition="title=traffic-reports-crowd,description=The crowd state the report server writes,expression=resource.name.startsWith(\"$P/crowd/\")"
g storage buckets get-iam-policy gs://greenlight-maps-traffic-private --format=json

# The address and the firewall rule.
g compute addresses create traffic-reports --region us-central1 --description="The report server traffic-reports"
g compute addresses describe traffic-reports --region us-central1 --format="value(address,networkTier,status)"
g compute firewall-rules create traffic-reports-web --network default --direction INGRESS --action ALLOW \
  --rules tcp:80,tcp:443 --source-ranges 0.0.0.0/0 --target-tags traffic-reports \
  --description="HTTP (certificate, redirect) and HTTPS to the report server"

# The code: the package's modules and this directory's unit and Caddyfile, nothing else.
(cd tools/python && COPYFILE_DISABLE=1 tar --no-mac-metadata --uid 0 --gid 0 --uname root --gname root \
  -czf /tmp/traffic_server.tar.gz traffic_server/*.py \
  traffic_server/deploy/gce/Caddyfile traffic_server/deploy/gce/traffic-reports.service)
g storage cp /tmp/traffic_server.tar.gz gs://greenlight-maps-traffic-private/deploy/traffic_server.tar.gz

# The VM. pd-standard: the free tier's disk is standard persistent disk (the default for e2 is balanced).
g compute instances create traffic-reports --zone us-central1-a --machine-type e2-micro \
  --image-family debian-12 --image-project debian-cloud \
  --boot-disk-size 10GB --boot-disk-type pd-standard \
  --service-account traffic-reports@greenlight-maps-traffic.iam.gserviceaccount.com \
  --scopes https://www.googleapis.com/auth/devstorage.read_write \
  --address traffic-reports --tags traffic-reports \
  --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring \
  --metadata block-project-ssh-keys=TRUE \
  --metadata-from-file startup-script=tools/python/traffic_server/deploy/gce/startup.sh
g compute instances get-serial-port-output traffic-reports --zone us-central1-a   # until "(re)started"

# The checks (curl from the Mac: see docs/TRAFFIC_SERVER.md), then:
g storage ls -l gs://greenlight-maps-traffic-private/crowd/
g storage cat gs://greenlight-maps-traffic-private/crowd/state.json
# On the VM, to look: the first version of check-on-vm.sh (without the 502 step and the unit
# properties added later). The first ssh put the Mac's key into the instance metadata.
g compute ssh traffic-reports --zone us-central1-a --command 'bash -s' \
  < tools/python/traffic_server/deploy/gce/check-on-vm.sh

# Caddyfile changed twice (no Via, no "Server: Caddy" on the redirect and on errors): a new
# tarball, then the startup script again on the VM. That is how the code is updated.
g storage cp /tmp/traffic_server.tar.gz gs://greenlight-maps-traffic-private/deploy/traffic_server.tar.gz
g compute ssh traffic-reports --zone us-central1-a --command 'sudo google_metadata_script_runner startup'

# What Google keeps, and the publisher before the deploy.
g logging read 'resource.type="gce_instance"' --freshness=1h --limit 5 --format="value(timestamp,logName)"
g projects get-iam-policy greenlight-maps-traffic --format="json(auditConfigs)"
g compute networks subnets describe default --region us-central1 --format="value(enableFlowLogs,logConfig)"
g compute firewall-rules describe traffic-reports-web --format="value(logConfig.enable)"
g run services describe traffic-publisher --region us-central1
g artifacts docker images list us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic --include-tags

# The publisher that merges crowd/state.json (revision traffic-publisher-00004-89n; the one before
# was traffic-publisher-00003-js7, publisher:v2).
g builds submit tools/python/traffic_server --region us-central1 \
  --config tools/python/traffic_server/deploy/gcp/cloudbuild.yaml \
  --substitutions _IMAGE=us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v3
g run deploy traffic-publisher --region us-central1 \
  --image us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v3 --no-allow-unauthenticated \
  --max-instances 1 --concurrency 1 --service-account traffic-publisher@greenlight-maps-traffic.iam.gserviceaccount.com \
  --set-env-vars TRAFFIC_PUBLIC_BUCKET=greenlight-maps-traffic,TRAFFIC_PRIVATE_BUCKET=greenlight-maps-traffic-private \
  --command python3 --args="-m,traffic_server,serve,--window,150"
g logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="traffic-publisher" AND resource.labels.revision_name="traffic-publisher-00004-89n"' \
  --freshness=10m --limit 6
g storage cat gs://greenlight-maps-traffic-private/crowd/state.json
g compute instances describe traffic-reports --zone us-central1-a
g compute disks describe traffic-reports --zone us-central1-a

# Later the same evening (done by the project owner): no RDP, SSH from Google's IAP range only.
g compute firewall-rules delete default-allow-rdp --quiet
g compute firewall-rules update default-allow-ssh --source-ranges 35.235.240.0/20
# IAP ssh then worked with nothing else: no API enabled, no role granted (the owner account has them).
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'echo iap-ok'

# Closed down further: admin API off, Caddy's log an allowlist, more unit hardening, the source
# list written inline. A new tarball and startup script, then the script again through IAP.
g storage cp /tmp/traffic_server.tar.gz gs://greenlight-maps-traffic-private/deploy/traffic_server.tar.gz
g compute instances add-metadata traffic-reports --zone us-central1-a \
  --metadata-from-file startup-script=tools/python/traffic_server/deploy/gce/startup.sh
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'sudo google_metadata_script_runner startup'
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'bash -s' \
  < tools/python/traffic_server/deploy/gce/check-on-vm.sh
# The validators' addresses of the first issuance out of Caddy's in-memory journal.
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap \
  --command 'sudo journalctl --namespace caddy --rotate --vacuum-time=1s; sudo systemctl restart caddy'
g storage cat gs://greenlight-maps-traffic-private/crowd/state.json
g logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="traffic-publisher" AND jsonPayload.crowd_age:*' \
  --freshness=5m --limit 1

# After the final review (same evening). The road manifest, written by the rematch agent on the Mac
# (its first run after the change wrote it):
launchctl kickstart gui/$(id -u)/app.greenlightmaps.traffic-rematch
g storage cat gs://greenlight-maps-traffic-private/roads/manifest.json
# The report server: a new tarball (unit with LimitCORE=0), then the startup script through IAP.
# startup.sh did not change, so no add-metadata. The tarball before is kept until this one works.
g storage cp gs://greenlight-maps-traffic-private/deploy/traffic_server.tar.gz <scratch>/previous.tar.gz
g storage cp <scratch>/traffic_server.tar.gz gs://greenlight-maps-traffic-private/deploy/traffic_server.tar.gz
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'sudo google_metadata_script_runner startup'
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap \
  --command 'systemctl is-active traffic-reports caddy; systemctl show traffic-reports -p LimitCORE; free -m'
# The publisher: publisher:v4, revision traffic-publisher-00005-xx2.
g builds submit tools/python/traffic_server --region us-central1 \
  --config tools/python/traffic_server/deploy/gcp/cloudbuild.yaml \
  --substitutions _IMAGE=us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v4
g run deploy traffic-publisher --region us-central1 \
  --image us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v4 --no-allow-unauthenticated \
  --max-instances 1 --concurrency 1 --service-account traffic-publisher@greenlight-maps-traffic.iam.gserviceaccount.com \
  --set-env-vars TRAFFIC_PUBLIC_BUCKET=greenlight-maps-traffic,TRAFFIC_PRIVATE_BUCKET=greenlight-maps-traffic-private \
  --command python3 --args="-m,traffic_server,serve,--window,150"
# The crowd metric and alert (REST: gcloud alpha/beta are not installed). The policy file gets
# "notificationChannels" with the channel "Traffic alerts email" added before the POST.
A="Authorization: Bearer $(g auth print-access-token)"
curl -X POST -H "$A" -H "Content-Type: application/json" \
  --data-binary @tools/python/traffic_server/deploy/gcp/crowd-states-metric.json \
  https://logging.googleapis.com/v2/projects/greenlight-maps-traffic/metrics
curl -X POST -H "$A" -H "Content-Type: application/json" --data-binary @<policy with channel>.json \
  https://monitoring.googleapis.com/v3/projects/greenlight-maps-traffic/alertPolicies
# The metric's filter widened to crowd_age>=-60 (states up to 60 s ahead are usable).
curl -X PUT -H "$A" -H "Content-Type: application/json" \
  --data-binary @tools/python/traffic_server/deploy/gcp/crowd-states-metric.json \
  https://logging.googleapis.com/v2/projects/greenlight-maps-traffic/metrics/traffic_crowd_states

# 2026-11-29: the publisher with the incidents (Project 2b), publisher:v5, revision
# traffic-publisher-00006-vfh. Its roads objects roads/261110/<Region>.incident_roads.json.gz were in
# the private bucket already (rematch). The report VM was not touched.
g builds submit tools/python/traffic_server --region us-central1 \
  --config tools/python/traffic_server/deploy/gcp/cloudbuild.yaml \
  --substitutions _IMAGE=us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v5
g run deploy traffic-publisher --region us-central1 \
  --image us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v5 --no-allow-unauthenticated \
  --max-instances 1 --concurrency 1 --service-account traffic-publisher@greenlight-maps-traffic.iam.gserviceaccount.com \
  --set-env-vars TRAFFIC_PUBLIC_BUCKET=greenlight-maps-traffic,TRAFFIC_PRIVATE_BUCKET=greenlight-maps-traffic-private \
  --command python3 --args="-m,traffic_server,serve,--window,150"
g logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="traffic-publisher" AND resource.labels.revision_name="traffic-publisher-00006-vfh"' \
  --freshness=15m --limit 40
g storage ls -L "gs://greenlight-maps-traffic/261110/US_Minnesota_Minneapolis.incidents"

# 2026-11-29 21:45Z: publisher:v6 (af9bb6fe2e: segments only for route-matched main-line incidents, no
# closure beside a parallel carriageway of the route, a missed feed read held over up to 300 s),
# revision traffic-publisher-00007-sps. Built with `git status --short tools/python` clean.
g builds submit tools/python/traffic_server --region us-central1 \
  --config tools/python/traffic_server/deploy/gcp/cloudbuild.yaml \
  --substitutions _IMAGE=us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v6
g run deploy traffic-publisher --region us-central1 \
  --image us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v6 --no-allow-unauthenticated \
  --max-instances 1 --concurrency 1 --service-account traffic-publisher@greenlight-maps-traffic.iam.gserviceaccount.com \
  --set-env-vars TRAFFIC_PUBLIC_BUCKET=greenlight-maps-traffic,TRAFFIC_PRIVATE_BUCKET=greenlight-maps-traffic-private \
  --command python3 --args="-m,traffic_server,serve,--window,150"
g logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="traffic-publisher" AND resource.labels.revision_name="traffic-publisher-00007-sps"' \
  --freshness=15m --limit 40

# 2026-11-29 22:15Z: publisher:v7 (9f30dcab76: a road split into short pieces still closes, incidents on a
# corridor beside the main line ('I-94 CD') are icons only, the error fields joined), revision
# traffic-publisher-00008-gxb. Built with `git status --short tools/python` clean.
g builds submit tools/python/traffic_server --region us-central1 \
  --config tools/python/traffic_server/deploy/gcp/cloudbuild.yaml \
  --substitutions _IMAGE=us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v7
g run deploy traffic-publisher --region us-central1 \
  --image us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v7 --no-allow-unauthenticated \
  --max-instances 1 --concurrency 1 --service-account traffic-publisher@greenlight-maps-traffic.iam.gserviceaccount.com \
  --set-env-vars TRAFFIC_PUBLIC_BUCKET=greenlight-maps-traffic,TRAFFIC_PRIVATE_BUCKET=greenlight-maps-traffic-private \
  --command python3 --args="-m,traffic_server,serve,--window,150"
g logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="traffic-publisher" AND resource.labels.revision_name="traffic-publisher-00008-gxb"' \
  --freshness=15m --limit 40
```

To roll the publisher back: `g run services update-traffic traffic-publisher --region us-central1
--to-revisions traffic-publisher-00008-gxb=100` (revision `traffic-publisher-00009-q7l`, `publisher:v8`,
serves since 2026-11-29 23:56Z; `00008-gxb` is `publisher:v7`, `00007-sps` is `publisher:v6`, `00006-vfh` is
`publisher:v5`, `00005-xx2` is `publisher:v4`, `00004-89n` is `publisher:v3`).

## After the security audit (2026-11-29)

Done on 2026-11-29/30 (UTC) with the tree of 982a7e5c3a, `git status --short tools/python` clean, the
suite 475 tests OK. The code is that of the commits after the audit
(`docs/superpowers/specs/2026-11-28-traffic-project-3-addendum.md`, *After the security audit*).
Step 6 was run first: `publisher:v8`, revision `traffic-publisher-00009-q7l`, since 23:56Z. What
happened at each step:

1. `caddy version`: `v2.11.9`.
2. The bucket in `US-CENTRAL1` (as the private bucket), uniform access, public access prevention
   `enforced`. Its IAM policy: the project's default legacy bindings (owners and editors own the
   bucket and its objects, viewers read them) and `roles/storage.objectViewer` for
   `traffic-reports@…` only.
3. Tarball SHA-256 `243c3a709d78d48797ca2b2854a57b6d14a530f1fa9072443a3e2e02fd1d5377`. bsdtar
   still wrote `LIBARCHIVE.xattr.com.apple.provenance` headers despite `--no-mac-metadata`; GNU tar
   on the VM printed "Ignoring unknown extended header keyword" for each file and installed them.
4. Before the script, the new Caddyfile was validated on the VM: copied to a temporary file and
   `sudo -u caddy env HOME=/var/lib/caddy TRAFFIC_HOST=34-28-196-30.sslip.io caddy validate --config
   <file> --adapter caddyfile`: "Valid configuration". Then the script (exit 0) and
   `check-on-vm.sh`: "installed:" and the metadata are the hash, the deploy bucket's read 200,
   `roads/` 200, `match/`, `state/`, listing and writes 403, the stopped server 502 with no Caddy line.
   The previous startup script and tarball were kept outside the repository for a rollback.
5. The old object removed (the private bucket's soft delete keeps it 7 days); the binding
   `traffic-reports-read` now `roads/` only.

```bash
g(){ gcloud --configuration <your gcloud configuration> --project greenlight-maps-traffic "$@"; }
SA=traffic-reports@greenlight-maps-traffic.iam.gserviceaccount.com
P='projects/_/buckets/greenlight-maps-traffic-private/objects'

# 1. Caddy on the VM must be v2.7.0 or newer for request_buffers in the new Caddyfile (an older one
#    refuses the file and does not start). Unattended upgrades keep it current; look first:
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'caddy version'

# 2. A bucket for the code that only the project's owners write: the publisher's service account has
#    no role on it (on the private bucket it has objectUser on everything, deploy/ included). The
#    VM's service account reads it.
g storage buckets create gs://greenlight-maps-traffic-deploy --location us-central1 \
  --uniform-bucket-level-access --public-access-prevention
g storage buckets add-iam-policy-binding gs://greenlight-maps-traffic-deploy \
  --member=serviceAccount:$SA --role=roles/storage.objectViewer
g storage buckets get-iam-policy gs://greenlight-maps-traffic-deploy --format=json

# 3. The tarball there, and its SHA-256 in the instance metadata, which only an identity with
#    compute.instances.setMetadata on the VM can set.
(cd tools/python && COPYFILE_DISABLE=1 tar --no-mac-metadata --uid 0 --gid 0 --uname root --gname root \
  -czf /tmp/traffic_server.tar.gz traffic_server/*.py \
  traffic_server/deploy/gce/Caddyfile traffic_server/deploy/gce/traffic-reports.service)
g storage cp /tmp/traffic_server.tar.gz gs://greenlight-maps-traffic-deploy/traffic_server.tar.gz
g compute instances add-metadata traffic-reports --zone us-central1-a \
  --metadata traffic-code-sha256="$(shasum -a 256 /tmp/traffic_server.tar.gz | cut -d' ' -f1)"

# 4. The new startup script (it reads the new bucket and checks the hash), then run it; then look.
#    First the new Caddyfile, validated on the VM (the script restarts Caddy with it):
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'f=$(mktemp); cat >"$f"; chmod 644 "$f";
  sudo -u caddy env HOME=/var/lib/caddy TRAFFIC_HOST=34-28-196-30.sslip.io caddy validate --config "$f" --adapter caddyfile;
  rm -f "$f"' < tools/python/traffic_server/deploy/gce/Caddyfile
g compute instances add-metadata traffic-reports --zone us-central1-a \
  --metadata-from-file startup-script=tools/python/traffic_server/deploy/gce/startup.sh
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'sudo google_metadata_script_runner startup'
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'bash -s' \
  < tools/python/traffic_server/deploy/gce/check-on-vm.sh
# In its output: "installed:" is the hash set in step 3, the deploy bucket's read is 200.

# 5. The old copy out of the private bucket, and the VM's read access under deploy/ there.
g storage rm gs://greenlight-maps-traffic-private/deploy/traffic_server.tar.gz
g storage buckets remove-iam-policy-binding gs://greenlight-maps-traffic-private \
  --member=serviceAccount:$SA --role=roles/storage.objectViewer \
  --condition="title=traffic-reports-read,description=Road indexes and the code of the report server,expression=resource.name.startsWith(\"$P/roads/\") || resource.name.startsWith(\"$P/deploy/\")"
g storage buckets add-iam-policy-binding gs://greenlight-maps-traffic-private \
  --member=serviceAccount:$SA --role=roles/storage.objectViewer \
  --condition="title=traffic-reports-read,description=Road indexes,expression=resource.name.startsWith(\"$P/roads/\")"

# 6. The publisher with the new samples reader (publisher:v8), as for publisher:v7 above. Run first,
#    2026-11-29 23:56Z: revision traffic-publisher-00009-q7l.
g builds submit tools/python/traffic_server --region us-central1 \
  --config tools/python/traffic_server/deploy/gcp/cloudbuild.yaml \
  --substitutions _IMAGE=us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v8
g run deploy traffic-publisher --region us-central1 \
  --image us-central1-docker.pkg.dev/greenlight-maps-traffic/traffic/publisher:v8 --no-allow-unauthenticated \
  --max-instances 1 --concurrency 1 --service-account traffic-publisher@greenlight-maps-traffic.iam.gserviceaccount.com \
  --set-env-vars TRAFFIC_PUBLIC_BUCKET=greenlight-maps-traffic,TRAFFIC_PRIVATE_BUCKET=greenlight-maps-traffic-private \
  --command python3 --args="-m,traffic_server,serve,--window,150"
```

Who can still write the code or the hash: the project's owners and editors (by their legacy bucket
roles and `compute.instances.setMetadata`), among them Compute Engine's default service account
while it has the project role Editor (audit, L5: not changed here).

### Pinning the base image

`deploy/gcp/Dockerfile` takes `python:3.12-slim` by tag: no digest of it is recorded here, and none
is made up. **To pin it:** on a machine with Docker,
`docker pull python:3.12-slim && docker inspect --format '{{index .RepoDigests 0}}' python:3.12-slim`
gives `python@sha256:<digest>`; write `FROM python:3.12-slim@sha256:<digest>` in the Dockerfile,
commit it, and build as in step 6. Bump it on purpose, with the same two commands.

## Updating, stopping, removing

- New code: build the tarball as above, `g storage cp` it to `gs://greenlight-maps-traffic-deploy/`,
  set its hash (`g compute instances add-metadata … --metadata traffic-code-sha256=…`, as in step 3
  above), then
  `g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'sudo google_metadata_script_runner startup'`
  (or `g compute instances reset`). The evidence in memory is lost. Without the new hash the script
  refuses the tarball and the old code keeps running.
- New `startup.sh`: `g compute instances add-metadata traffic-reports --zone us-central1-a
  --metadata-from-file startup-script=tools/python/traffic_server/deploy/gce/startup.sh`, then as above.
- Stop taking reports: `g compute instances stop traffic-reports --zone us-central1-a`. The address
  stays reserved and costs $0.005 an hour while it is attached to the stopped VM.
- Remove: `g compute instances delete traffic-reports --zone us-central1-a`,
  `g compute addresses delete traffic-reports --region us-central1`,
  `g compute firewall-rules delete traffic-reports-web`, the two bindings
  (`g storage buckets remove-iam-policy-binding … --condition-from-file` or `--all`), and
  `g iam service-accounts delete traffic-reports@greenlight-maps-traffic.iam.gserviceaccount.com`.

## Cost

By the pricing pages read on 2026-11-28:

| Item | Price | Per month |
| --- | --- | --- |
| `e2-micro` in `us-central1` | Free Tier: one non-preemptible e2-micro per month in us-west1, us-central1 or us-east1 ([free features](https://docs.cloud.google.com/free/docs/free-cloud-features)) | $0 |
| 10 GB `pd-standard` | Free Tier: 30 GB-months of standard persistent disk | $0 |
| External IPv4 on a standard VM | $0.005 an hour, the first hour of the month free ([network pricing](https://cloud.google.com/vpc/network-pricing), *External IP address pricing*) | about $3.65 |
| Internet egress, Premium tier | first 1 GiB a month free from North America, then $0.12/GiB; the answers are a few hundred bytes plus TLS | $0 |
| Writes of `crowd/state.json`, one a minute (~43,800) | Class A, $0.005 per 1,000 in a regional bucket ([storage pricing](https://cloud.google.com/storage/pricing)); the Free Tier's 5,000 a month are already used by the publisher | about $0.22 |
| Reads of road indexes (a few a day; Class B, $0.0004 per 1,000) | | $0 |

About **$3.87 a month**: $3.65 for the address, $0.22 for the writes. Premium is the default tier; the Free Tier's 1 GB of
egress is a Premium-tier allowance ("Always Free usage limits do not apply to Standard Tier", which
has its own 200 GiB), and either is far more than the server sends, so the default was kept.

## A name of our own (2026-11-30)

`greenlight.syntroit.com` (A record `34.28.196.30`, made by the operator at the registrar). `startup.sh`
reads the name from the metadata key `traffic-host`; the tarball is unchanged.

```bash
g compute instances add-metadata traffic-reports --zone us-central1-a \
  --metadata traffic-host=greenlight.syntroit.com \
  --metadata-from-file startup-script=tools/python/traffic_server/deploy/gce/startup.sh
g compute ssh traffic-reports --zone us-central1-a --tunnel-through-iap --command 'sudo google_metadata_script_runner startup'
```

Caddy obtained the certificate in 5 s. From outside: a well-formed report 204, garbage 400, `GET /` 404,
`http://` 308; the `sslip.io` name fails the TLS handshake. To go back: remove the key
(`remove-metadata --keys traffic-host`) and run the script again.

## Publisher v9: stations without a speed are estimated (2026-11-30)

Tree of 3ac0879602, `git status --short tools/python` clean, the suite 528 tests OK. The same two
commands as for v8 with `publisher:v9`: revision `traffic-publisher-00010-2sq`, serving since 15:14Z.
With the match files as they were it estimated nothing (`filled_stations` 0, five cycles). Then the
daily re-matching script was run by hand (15:16Z: all four regions "uploaded", now with `near`); the
publisher read them at its next reading of the regions and the cycles of 15:26Z and 15:27Z say
"170 estimated". The Minneapolis file then had 20,110 segments (about 18,600 before).

To roll back: `g run services update-traffic traffic-publisher --region us-central1
--to-revisions traffic-publisher-00009-q7l=100`; the match files stay.
