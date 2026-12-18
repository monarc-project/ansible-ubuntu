# Deploy two FO/BO pairs behind an Apache reverse proxy

Run Ansible on the Ubuntu server itself. This playbook creates a separate MariaDB
container for each pair and one Apache RPX container for both domains. Each FO is
served at `/`; its BO is served at `/bo/`. Only RPX publishes ports 80 and 443.
The application images each run their own Apache. Database ports are not published.

The examples use `site-a.example.com` and `site-b.example.com`, with pair names
`site-a` and `site-b`. Replace them with your own domains and pair names. Each
pair name must start with a lowercase letter and contain only lowercase letters,
digits or hyphens, with at least two characters. Use matching pair keys in
`monarc_site_secrets`. Pair names determine directories, Compose projects and
container aliases; retain the names already configured for an existing deployment.

The existing single-pair `monarc-ghcr.yaml` playbook remains available for separate
FO/BO domains and a host reverse proxy. Use `playbook/monarc-ghcr-site.yaml` for
the layout in this guide.

Optional statistics use the standalone `stats-service:v0.6.0` image on x86-64
hosts. Set `stats_enabled: true` and `stats_image` on the selected pair, with
`stats_db_password`, `stats_secret_key` and `stats_api_key` in that pair's Vault
entry. The pair gets private PostgreSQL storage and FO API settings automatically.
The dashboard's public proxy route remains operator-managed; its container alias
is `monarc-<pair>-stats:5000`. See [the statistics configuration](../README.md#optional-statistics-service).

## Prepare the server-side inventory

Docker Engine and Compose 2.20.3 or later must already work. Configure Docker's
daemon proxy separately from `/etc/environment` if your network requires a proxy.
The commands below assume a checkout at `/var/lib/ansible-ubuntu`; adapt that
repository path if needed. Your SSH user owns the checkout. Run Ansible as that
user with sudo escalation, not from a root-owned Python virtual environment.

```bash
cd /var/lib/ansible-ubuntu
source .venv-ghcr/bin/activate
install -d -m 0700 secrets secrets/ghcr
```

For a new inventory, copy `ghcr/site/hosts.example.yml` to
`secrets/ghcr/hosts.yml`. Keep an existing inventory if already configured. The
example uses `monarc_server` as an inventory alias and `ansible_connection: local`
to manage the server on which Ansible runs without a second SSH connection.

Create private copies once, preserving any files you have already edited:

```bash
cp -n ghcr/site/vars.example.yml secrets/ghcr/site-vars.yml
cp -n ghcr/site/secrets.example.yml secrets/ghcr/site-vault.yml
chmod 0600 secrets/ghcr/*.yml
```

Set your ACME contact email and approved FO/BO image digests in `site-vars.yml`.
Each pair's images must lock the same `monarc/core` reference. BO must contain
the `monarc.bo` browser-storage prefix to isolate FO and BO authentication on
the same origin. The playbook checks this before activation; select compatible
images or rebuild BO with a frontend release containing that prefix.

If required, set `monarc_site_http_proxy` and `monarc_site_https_proxy` to your
network's forward proxy addresses; otherwise leave them empty. Put authenticated
proxy URLs in Vault instead of the ordinary variables file. These settings are
passed to Certbot and the applications; they do not configure Docker's daemon.
Local container requests bypass the proxy.

Generate ten distinct passwords with `openssl rand -hex 24` and fill the Vault
template. Initial administrator passwords are retained as fresh-install settings;
restore mode never changes existing users or passwords. Configure a pair's
`smtp_host`, `smtp_port`, `smtp_tls` and `smtp_username`, with `smtp_password` in
its Vault section, if password-recovery email is needed.

```bash
ansible-vault encrypt secrets/ghcr/site-vault.yml
cd ghcr
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
ansible -i ../secrets/ghcr/hosts.yml monarc_ghcr -m ansible.builtin.ping
ansible-playbook -i ../secrets/ghcr/hosts.yml ../playbook/monarc-ghcr-site.yaml \
  -e @../secrets/ghcr/site-vars.yml -e @../secrets/ghcr/site-vault.yml \
  --ask-vault-pass --check
```

Add `--ask-become-pass` to deployment commands if sudo requires your password.
Check mode validates the plan without pulling images or changing services.

## Stage the databases and configuration

The default phase is `prepare`. It pulls the images, validates their release
assembly, creates the shared proxy network, writes private configuration, copies
packaged runtime files such as FO fonts into empty bind mounts without replacing
existing files, and starts only the databases, including PostgreSQL if statistics
are enabled. It does not start applications or RPX, run migrations, import
bootstrap SQL, or create initial application users.
Preparation is rejected for a pair that already has a successful deployment.

```bash
ansible-playbook -i ../secrets/ghcr/hosts.yml ../playbook/monarc-ghcr-site.yaml \
  -e @../secrets/ghcr/site-vars.yml -e @../secrets/ghcr/site-vault.yml \
  -e monarc_site_phase=prepare --ask-vault-pass
```

With the example pair names, generated files live in
`/var/lib/monarc/{site-a,site-b}`. Each directory has
`docker-compose.fo.yml`, `docker-compose.bo.yml` and a `compose.yml` entry file
that loads them together. App data and CAPTCHA directories are bind-mounted from
`/var/lib/monarc-data/{site-a,site-b}-{fo,bo}`. The database directories are
`/var/lib/monarc-data/database/{site-a,site-b}`. Configuration files and secrets
are root-readable; only runtime directories are writable by UID/GID 33.

## Manually restore the matching dumps

Keep the source dumps unchanged and preserve their migration-history tables.
Restore only application schemas, not the source server's `mysql` grant tables.
The source databases must be compatible with the selected MariaDB version.

For `site-a`, create the destination schemas if your dumps do not do so. Use
the schema names configured in your private variables file:

```bash
cd /var/lib/monarc/site-a
sudo docker compose exec -T db sh -ec \
  'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; exec mariadb -uroot -e "CREATE DATABASE IF NOT EXISTS site_a_common CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci; CREATE DATABASE IF NOT EXISTS site_a_bo CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci; CREATE DATABASE IF NOT EXISTS site_a_fo CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;"'

sudo docker compose exec -T db sh -ec \
  'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; exec mariadb -uroot site_a_common' < /path/to/site-a-common.sql
sudo docker compose exec -T db sh -ec \
  'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; exec mariadb -uroot site_a_bo' < /path/to/site-a-bo.sql
sudo docker compose exec -T db sh -ec \
  'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; exec mariadb -uroot site_a_fo' < /path/to/site-a-fo.sql
```

Repeat from `/var/lib/monarc/site-b` for `site_b_common`, `site_b_bo`
and `site_b_fo`. Check dumps for embedded `CREATE DATABASE` and `USE` statements:
the database argument does not override those statements. Remap names in a working
copy if required before importing. If source dump files are root-only, use a root
shell for the input redirection as well. Protect dumps because they contain users
and application data.

Restore uploaded documents/templates into the matching office `data` directory,
preserving `/var/www/html/monarc/data`'s relative structure. Exclude old deployment
markers and generated cache/proxy files. Keep the packaged fonts and set restored
runtime files to UID/GID 33. Never run `docker compose down --volumes` during this
process. Deployment backs up the imported schemas and files before their first
managed migration; keep an independent copy of the original dumps and files.

## Activate applications and certificates

The configured domains must resolve to the deployment server and inbound ports
80/443 must reach it. Port 80 must be available to the RPX container; host Apache
must not occupy it. The Certbot container needs outbound HTTPS, through a forward
proxy if your network requires one.

Keep `initialization_mode: restore` for both pairs. This mode requires users and
migration history in each office and common-schema migration history. It runs BO
migrations before FO, skips bootstrap/seeds, preserves passwords, and grants the
dedicated FO user only SELECT access to the matching common schema. The pairs
cannot access each other's databases. Use `fresh` only for an intentional empty
installation without imported data.

```bash
cd /var/lib/ansible-ubuntu/ghcr
ansible-playbook -i ../secrets/ghcr/hosts.yml ../playbook/monarc-ghcr-site.yaml \
  -e @../secrets/ghcr/site-vars.yml -e @../secrets/ghcr/site-vault.yml \
  -e monarc_site_phase=deploy --ask-vault-pass
```

Apache initially serves HTTP ACME challenges, Certbot obtains both certificates,
and Apache then enables HTTPS and proxies each BO under `/bo/`. The persistent
certificate store is `/var/lib/monarc-data/rpx/certificates`. A systemd timer checks
renewal twice daily and reloads RPX only after a certificate renewal succeeds. The
certificate client has no Docker socket mount. The playbook checks both offices
on both HTTPS domains through the server's own RPX, without a DNS round trip.

```bash
sudo systemctl list-timers monarc-ghcr-renew.timer
sudo systemctl status monarc-ghcr-renew.timer --no-pager
cd /var/lib/monarc/site-a
sudo docker compose ps
sudo docker compose exec fo bash
sudo docker compose exec bo bash
```

Check both applications' logins, BO/FO login isolation, CAPTCHA, reports, uploads
and email links. Repeat the deploy command to verify an unchanged run does not
seed users or rerun initialization. Later image changes back up each pair under
`/var/backups/monarc/{site-a,site-b}` before migrations. Keep backups off-host
as well. Database downgrades require restoring the matching backup, not merely
selecting an older application image.

## Set the database buffer pool for each pair

Each pair's MariaDB container starts with a **512 MiB InnoDB buffer pool** by
default. Set `db_buffer_pool_size: 512M` on an existing pair in
`secrets/ghcr/site-vars.yml` to make the value explicit. A pair can override it
independently, for example with `1G`. MariaDB's `M` suffix means MiB.
Two pairs at `512M` use 1 GiB for buffer pools, in addition to other database and
application memory. This does not impose a container memory limit.

No application or database image rebuild is needed. Rerun the deploy command
above with `monarc_site_phase=deploy`; the changed configuration follows the
existing backup process and recreates the affected database container while its
FO/BO applications are stopped. Keep existing pair names, domains, credentials
and image digests. Do not edit the generated Compose files directly.

After deployment, run from each pair's directory, such as
`/var/lib/monarc/formation` or `/var/lib/monarc/stage`:

```bash
sudo docker compose -f compose.yml exec -T db sh -ec '
  export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"
  exec mariadb -uroot -e "SELECT @@global.innodb_buffer_pool_size AS buffer_pool_bytes;"
'
```

The value should be `536870912` for `512M`. The startup setting survives database
container restarts and recreation, unlike a temporary `SET GLOBAL` change.
