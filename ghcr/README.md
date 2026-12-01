# Deploy FrontOffice and BackOffice GHCR images

For the formation/stage layout with a containerised RPX, BO under `/bo/` and a
manual database restore phase, use [the site playbook](site/README.md).

This separate playbook installs one linked FO/BO pair on Ubuntu 26.04 or 24.04.
It uses Docker Engine with Compose, one private MariaDB container, and prepared
application images built with `Dockerfile.ghcr`. PHP runs inside both images;
FrontOffice also includes LibreOffice for document conversion. Node and Composer
are used only while preparing the release on the build machine.
The legacy `monarc.yaml` playbook and its host installation roles are not used.

The pair has separate database users, a shared common schema, persistent office
data volumes and localhost-only HTTP listeners (FO `18581`, BO `18582`). Host
Apache can serve the two domains over HTTPS alongside your manually installed
pair. Only the two `<project>-fo/bo` vhosts are managed; other sites, the host's
MariaDB and existing Docker daemon settings are preserved.
Application code is root-owned; Apache writes only to office `data` and
`public/captcha` volumes. Startup uses `apache2-foreground` so Apache receives
container stop signals directly. Select rebuilt images containing that helper;
image preflight rejects older images before stopping an existing pair.

## 1. Publish and select the application images

Merge/push the release workflow changes and publish a GitHub release for the
approved tag in each app repository. Pushing tags alone does not publish images. Both release workflows build the prepared application
before publishing `ghcr.io/monarc-project/monarcappfo` or `monarcappbo`.
The new BO image publisher must run before its image can be deployed.

Use the exact published tag or, preferably, the manifest digest shown by GHCR.
Do not assume an application package version already has a corresponding image.
For example, inspect your actual published tag:

```bash
docker buildx imagetools inspect ghcr.io/monarc-project/monarcappfo:YOUR_RELEASE_TAG
docker buildx imagetools inspect ghcr.io/monarc-project/monarcappbo:YOUR_RELEASE_TAG
```

Record `ghcr.io/monarc-project/monarcappfo@sha256:...` and the matching BO reference
in your deployment variables. Each office may have a different release version.
Both images must lock the same `monarc/core` source reference; the playbook checks
this before stopping an existing pair.
The playbook accepts explicit `v...` release tags or manifest digests and requires
prepared images. To deploy a stage build, inspect its published image and use
its `@sha256:...` reference; `stage` and `stage-<commit>` tags are rejected.
For private packages, use a GitHub username and token with `read:packages` access.

## 2. Prepare the controller and private inventory

Use Python 3.12–3.14 on the controller. This playbook uses only built-in Ansible
modules, so no Docker/Python collections or the old Poetry environment are needed.

From the repository root:

```bash
python3 -m venv .venv-ghcr
. .venv-ghcr/bin/activate
python -m pip install -r ghcr/requirements.txt
mkdir -p secrets/ghcr
chmod 700 secrets secrets/ghcr
cp ghcr/hosts.example.yml secrets/ghcr/hosts.yml
cp ghcr/vars.example.yml secrets/ghcr/vars.yml
cp ghcr/secrets.example.yml secrets/ghcr/vault.yml
chmod 600 secrets/ghcr/*.yml
```

Edit those copies. Use one inventory host for the server. Choose the new pair's
two domains and image references; leave the manual pair's paths and credentials
out of this inventory. Set five distinct random passwords, for example by running
`openssl rand -hex 24` separately for each value. Initial administrator passwords
must contain 32–72 non-space printable ASCII characters. Encrypt the completed secrets file:

```bash
ansible-vault encrypt secrets/ghcr/vault.yml
```

Set SMTP host, credentials and TLS settings for password recovery. If SMTP is
omitted, this playbook does not install a mail relay inside the containers.
Database credentials and SMTP strings are safely encoded in PHP configuration.

Verify the SSH host fingerprint through your server provider/console, then connect
once with SSH to populate `known_hosts`. The deployment config enables host-key
checking. The SSH user needs sudo; supply `--ask-become-pass` if it requires a password.

## 3. Prepare HTTPS

Point both domains to the server. With Apache management enabled (the default),
the playbook requires existing certificate/key files for both names. Use your
existing certificate provisioning process. For a server using Certbot's Apache
HTTP challenge, with working DNS and port 80 reachable, the preparation is:

```bash
sudo apt-get update
sudo apt-get install -y apache2 certbot python3-certbot-apache
sudo certbot certonly --apache -d fo-ansible.example.com
sudo certbot certonly --apache -d bo-ansible.example.com
```

Set the resulting certificate paths in `vars.yml`. Keep certificate renewal and
its Apache reload hook configured through that certificate provisioning process.
The playbook validates certificate file existence, then runs Apache's configuration
test before reloading. It does not request certificates or change the manual sites.

If an existing reverse proxy is managed elsewhere, set
`monarc_ghcr_manage_apache: false`, route its two HTTPS domains to the localhost
ports, and still configure the correct domains for `publicHost`.

Docker is installed from its signed Ubuntu repository. If Docker Engine and a
current Compose plugin are already managed on the host, set
`monarc_ghcr_install_docker: false`. Existing conflicting `docker.io` packages
must be handled through your normal host package management before installation;
the playbook does not remove a running Docker installation.

## 4. Check and deploy

Run from `ghcr` so this playbook uses its own config, including host-key verification:

```bash
cd ghcr
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
ansible -i ../secrets/ghcr/hosts.yml monarc_ghcr -m ansible.builtin.ping
ansible-playbook -i ../secrets/ghcr/hosts.yml ../playbook/monarc-ghcr.yaml \
  -e @../secrets/ghcr/vars.yml -e @../secrets/ghcr/vault.yml \
  --ask-vault-pass --syntax-check
ansible-playbook -i ../secrets/ghcr/hosts.yml ../playbook/monarc-ghcr.yaml \
  -e @../secrets/ghcr/vars.yml -e @../secrets/ghcr/vault.yml \
  --ask-vault-pass --check
ansible-playbook -i ../secrets/ghcr/hosts.yml ../playbook/monarc-ghcr.yaml \
  -e @../secrets/ghcr/vars.yml -e @../secrets/ghcr/vault.yml \
  --ask-vault-pass
```

Check mode validates inputs, platform and certificate files and displays the plan.
It skips package/file installation, image pulls, database work, container startup
and HTTP checks; it cannot prove a first installation succeeds.
Avoid `--diff` for deployment credentials.

The real run pulls and checks both prepared images before stopping an existing
pair. On first install it imports the BO common database, migrates BO, then
migrates FO with read-only common access. Seeds run once per new office schema;
the seeded `admin@admin.localhost` passwords are replaced with the Vault values
before either application is exposed. Log into both HTTPS sites with those values.

Run the same command a second time to check idempotence. An unchanged deployment
does not repeat initialization or seeds. Recheck your manually installed FO/BO
sites after deployment. A shared common database does not automatically register
the FO in BO's client provisioning inventory or synchronize uploaded document
template files between the offices.

## 5. Operations and updates

On the server, substitute your directory/project if you changed the defaults:

```bash
sudo docker compose --project-directory /opt/monarc-ansible \
  -p monarc-ansible -f /opt/monarc-ansible/compose.yml ps
sudo docker compose --project-directory /opt/monarc-ansible \
  -p monarc-ansible -f /opt/monarc-ansible/compose.yml logs --tail=100 fo bo
```

Change the pinned image references in your variables and rerun the playbook.
Configuration/image changes stop only this pair, back up the old database,
application data, configuration, scripts and secrets to
`/opt/monarc-ansible/backups/<timestamp>/`, then run BO/FO migrations before
starting replacement containers. A backup is complete only when its `COMPLETE`
file exists. These backups contain unencrypted database/application data and
plaintext credentials, including the database, SMTP and initial administrator
secrets. Archive compression does not encrypt them. Local access is restricted
to root; encrypt every off-server copy before transfer and storage, and keep
the encryption keys separately. Ansible Vault protects the controller's Vault
file, not the generated runtime configuration or these backups.

Backups are retained indefinitely; the playbook does not prune them. Set an
operator-managed retention policy and monitor disk usage. For example, keep
upgrade backups for 30 days and always retain the last known-good matching
database/data/configuration backup until the new release and a restore have
been verified. Remove expired local and remote copies only after confirming
that the required recovery points remain available. Failed backups without a
`COMPLETE` file also require inspection and cleanup. Test restoration from the
encrypted off-server copies.

An older image alone is not a database rollback: restore its matching database,
data volumes and configuration together while both apps are stopped.

An interrupted bootstrap or seed fails closed and needs inspection/restoration;
do not delete its state markers to force another seed. Migration failures leave
the applications stopped. Inspect a failed initialization locally with the same
`docker compose ... run --rm --no-deps bo-init` (or `fo-init`) command; Ansible
suppresses potentially sensitive initialization output.

The database administration password is fixed for an existing deployment; rotate
it separately in MariaDB before coordinating its secret file. Office database
passwords may be changed through Vault. Changing an *initial* administrator
password variable after installation does not reset existing users' passwords.

Named volumes belong to this Compose project. Do not use `down --volumes` on an
installation you want to keep. Application code is always supplied by the images;
no source checkout, `update-all.sh`, Composer or npm run on the server. Optional
statistics services are not part of this FO/BO playbook.

For controller/platform prerequisites, see the
[Ansible support matrix](https://docs.ansible.com/projects/ansible/latest/reference_appendices/release_and_maintenance.html)
and [Docker Ubuntu installation](https://docs.docker.com/engine/install/ubuntu/).
