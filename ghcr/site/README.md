# Formation and stage on client2

Run Ansible on the Ubuntu server itself. This playbook creates a separate MariaDB
container for each pair and one Apache RPX container for both domains. Each FO is
served at `/`; its BO is served at `/bo/`. Only RPX publishes ports 80 and 443.
The application images each run their own Apache. Database ports are not published.

The existing single-pair `monarc-ghcr.yaml` playbook remains available for separate
FO/BO domains and a host reverse proxy. Use `playbook/monarc-ghcr-site.yaml` for
the layout in this guide.

## Prepare the server-side inventory

Docker Engine and Compose 2.20.3 or later must already work. Configure Docker's
daemon proxy separately from `/etc/environment`. The repository checkout is
`/var/lib/ansible-ubuntu`; your SSH user owns the checkout. Run Ansible as that
user with sudo escalation, not from a root-owned Python virtual environment.

```bash
cd /var/lib/ansible-ubuntu
source .venv-ghcr/bin/activate
install -d -m 0700 secrets secrets/ghcr
```

Keep the `secrets/ghcr/hosts.yml` inventory you already created. For a new inventory,
copy `ghcr/site/hosts.example.yml` there. It uses `ansible_connection: local` to
manage this server without a second SSH connection.

Create private copies once, preserving any files you have already edited:

```bash
cp -n ghcr/site/vars.example.yml secrets/ghcr/site-vars.yml
cp -n ghcr/site/secrets.example.yml secrets/ghcr/site-vault.yml
chmod 0600 secrets/ghcr/*.yml
```

Set your ACME contact email and approved FO/BO image digests in `site-vars.yml`.
Each pair's images must lock the same `monarc/core` reference. BO must contain
the `monarc.bo` browser-storage prefix; deployment under `/bo/` rejects older
images, which share authentication storage with FO on the same origin. Publish
the ng-backoffice change and update MonarcAppBO's frontend pin before building
that image. Preparation can use an older BO image to stage the database; select
the corrected image before activation.

Copy the actual forward proxy addresses into `monarc_site_http_proxy` and
`monarc_site_https_proxy`. Put authenticated proxy URLs in Vault instead of the
ordinary variables file. These settings are passed to Certbot and the applications;
they do not configure Docker's daemon. Local container requests bypass the proxy.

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
existing files, and starts only the two databases. It does not start applications
or RPX, run migrations, import bootstrap SQL, or create initial application users.
Preparation is rejected for a pair that already has a successful deployment.

```bash
ansible-playbook -i ../secrets/ghcr/hosts.yml ../playbook/monarc-ghcr-site.yaml \
  -e @../secrets/ghcr/site-vars.yml -e @../secrets/ghcr/site-vault.yml \
  -e monarc_site_phase=prepare --ask-vault-pass
```

Generated files live in `/var/lib/monarc/{formation,stage}`. Each directory has
`docker-compose.fo.yml`, `docker-compose.bo.yml` and a `compose.yml` entry file
that loads them together. App data and CAPTCHA directories are bind-mounted from
`/var/lib/monarc-data/{formation,stage}-{fo,bo}`. The database directories are
`/var/lib/monarc-data/database/{formation,stage}`. Configuration files and secrets
are root-readable; only runtime directories are writable by UID/GID 33.

## Manually restore the matching dumps

Keep the source dumps unchanged and preserve their migration-history tables.
Restore only application schemas, not the source server's `mysql` grant tables.
The source databases must be compatible with the selected MariaDB version.

For formation, create the destination schemas if your dumps do not do so:

```bash
cd /var/lib/monarc/formation
sudo docker compose exec -T db sh -ec \
  'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; exec mariadb -uroot -e "CREATE DATABASE IF NOT EXISTS monarc_common CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci; CREATE DATABASE IF NOT EXISTS monarc_master CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci; CREATE DATABASE IF NOT EXISTS monarc_cli CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;"'

sudo docker compose exec -T db sh -ec \
  'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; exec mariadb -uroot monarc_common' < /path/to/formation-common.sql
sudo docker compose exec -T db sh -ec \
  'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; exec mariadb -uroot monarc_master' < /path/to/formation-master.sql
sudo docker compose exec -T db sh -ec \
  'export MYSQL_PWD="$(cat /run/secrets/db_admin_password)"; exec mariadb -uroot monarc_cli' < /path/to/formation-cli.sql
```

Repeat from `/var/lib/monarc/stage` for `monarc_dev_common`, `monarc_dev_master`
and `monarc_dev`. Check dumps for embedded `CREATE DATABASE` and `USE` statements:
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

The domains must resolve to client2 and inbound ports 80/443 must reach it. Port
80 must be available to the RPX container; host Apache must not occupy it. The
Certbot container needs outbound HTTPS through the configured forward proxy.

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
cd /var/lib/monarc/formation
sudo docker compose ps
sudo docker compose exec fo bash
sudo docker compose exec bo bash
```

Check both applications' logins, BO/FO login isolation, CAPTCHA, reports, uploads
and email links. Repeat the deploy command to verify an unchanged run does not
seed users or rerun initialization. Later image changes back up each pair under
`/var/backups/monarc/{formation,stage}` before migrations. Keep backups off-host
as well. Database downgrades require restoring the matching backup, not merely
selecting an older application image.
