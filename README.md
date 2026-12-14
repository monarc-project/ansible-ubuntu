# Ansible playbook for MONARC deployment

For two linked FO/BO pairs on one server with a containerised Apache RPX, BO under
`/bo/`, automatic certificates and manual database restoration, use the
[server-side paired deployment guide](ghcr/site/README.md).

For prepared FrontOffice/BackOffice GHCR images on Ubuntu 26.04 or 24.04, use the
separate [GHCR deployment playbook](ghcr/README.md). It supports a linked pair
alongside existing manual installations. The host installation roles below use
the older deployment layout.

The host roles download release archives using `monarcfo_version` and
`monarcbo_version` independently. Their defaults target the upcoming application
versions; publish the matching `MonarcAppFO-<tag>.tar.gz` and
`MonarcAppBO-<tag>.tar.gz` assets before deploying, or override each variable with
an available compatible release. Component package versions do not select an
application's release tag.

This playbook is used to deploy the whole MONARC architecture in accordance to
the figure below.

![MONARC architecture](images/monarc-architecture.png "MONARC architecture")


### Ansible roles

There are three main roles, described below.

### monarcco

Common tasks for the front office and the back office.

### monarcbo

[Backoffice](https://github.com/monarc-project/MonarcAppBO).

### monarcfo

[Frontoffice](https://github.com/monarc-project/MonarcAppFO).
Can be multiple installation per client to balance to the load.

### extra roles

`role-apache2` and `role-certbot` are extra generic utility roles

## Requirements

* Python 3 on all servers;
* [Ansible](https://www.ansible.com/) must be installed on the configuration
  server;
* [PyMySQL](https://pypi.org/project/PyMySQL) on the BO and the FO; installed
  through role `monarcco`
* Postfix on the BO and all FO servers (for the password recovery feature of
  MONARC).


Python 3 should be the default on the system. For example:

```bash
$ python --version
Python 3.10.0
```
These roles have been tested with Ansible 2.9.6 - as shipped by default with
Ubuntu 20.04; you can use the packaged version or another more recent version
(from pip, poetry, virtualenv, ...)

The `monarcco` role installs the latest available PHP 8.4 patch, requiring PHP 8.4.28 or later,
and enables its Apache module explicitly. On Ubuntu it uses the Ondřej PHP PPA
over HTTPS with an explicit `signed-by` keyring because Ubuntu 22.04 does not ship PHP 8.4. Set
`monarc_php_apt_repository` to an empty value only if the target already has a
trusted repository providing the requested PHP 8.4 packages.

For servers using an outbound proxy, set `http_proxy` and `https_proxy` in the
inventory as shown below. The PHP repository tasks pass these to the remote
modules, falling back to proxy environment variables collected from the target.
The role downloads the PPA signing key over HTTPS to
`/etc/apt/keyrings/ondrej-php.asc` and uses it only for the PHP source entry in
`/etc/apt/sources.list.d/ondrej-php.list`. This avoids the PPA shorthand's GPG
keyserver request. Existing unscoped `.list` entries for the PHP PPA are removed
before the scoped entry is added. The previous role-managed key in
`/etc/apt/trusted.gpg.d/ondrej-php.asc` is removed after repository setup succeeds.
An existing inventory override of `ppa:ondrej/php` is automatically translated
to the scoped source; custom repositories and an empty value remain supported.

PHP extensions are installed with versioned names. Existing generic
`php-imagick` and `php-apcu` packages can otherwise pull the PPA's default PHP
version into an upgrade. The role checks that removing those generic packages
does not remove other packages, then installs their selected-version replacements
without autoremove. APCu is preserved when it was already installed. The role
selects `/usr/bin/php8.4` as the default CLI interpreter in manual mode and verifies both that
default and the versioned executable. Existing PHP versions remain installed;
review their use before removing them separately.

Get the playbook for MONARC and install Ansible on the configuration server:

```bash
$ git clone https://github.com/monarc-project/ansible-ubuntu.git
$ cd ansible-ubuntu/
```

Poetry is not mandatory but convenient to manage the dependencies. Installation
is described [here](https://github.com/python-poetry/poetry#installation=).

```bash
$ poetry install
$ poetry shell
```

## Configuration

### SSH

* create a user named *ansible* on each server:
  * ``sudo adduser ansible``
* generate a SSH key for the user *ansible* on the configuration server:
  * ``ssh-keygen -t rsa -C "your_email@example.com"``
* from the configuration server:
  * ``ssh-copy-id ansible@BO``
  * ``ssh-copy-id ansible@FO``
  * ``ssh-copy-id ansible@RPX``

At that point you can check that it is possible to connect from the
configuration server to the other servers without having to enter a password.

### Unix groups

* add the user *ansible* in the *sudo* group:
  * ``sudo usermod -aG sudo ansible``
* give the permission to ansible to use sudo without password:
  * add ``ansible ALL=(ALL:ALL) NOPASSWD:ALL`` in the file */etc/sudoers* with *visudo*


### Ansible

* create a configuration file, _inventory/hosts_ with your own configuration:

```ini
[all:vars]
ansible_python_interpreter=/usr/bin/python3

# comment if you don't need a proxy
http_proxy="http://fqdn:3128/"
https_proxy="http://fqdn:3128/"
# docker config for statsservice
# Choose an unused private subnet for your environment.
docker_config_bip="172.30.0.1/24"
docker_config_proxy="{{ http_proxy }}"

[monarc:vars]
env_prefix=""
publicHost="monarc.example.com"
master="bo.internal.example.com"
monarc_statsservice_admin_token="<secret>"
monarc_statsservice_secret_key="<secret>"
monarc_statsservice_url="https://{{ publicHost }}/dashboard"
monarc_statsservice_port=5005

twoFactorAuthEnforced="true"

isDefaultExportWithAssessments="false"
isCaptchaEnabled="true"
captchaFailedLoginAttempts=3

emailFrom="no-reply@{{ publicHost }}"
protocol="https"
bourlalias="monarcbo"

# front office systems
[dev]
fo1.internal.example.com
fo2.internal.example.com

# master / back office
[master]
bo.internal.example.com monarc_sql_password="<secret>"

# public facing reverse proxy
[rpx]
rpx.internal.example.com

[monarc:children]
rpx
master
dev

```

A good test for connectivity and Ansible configuration would be to call
`ansible -m ping`; you should get an answer from all the FrontOffice servers,
the BackOffice and reverse proxy (rpx).

In the section ``[dev]``, ``fo1.internal.example.com`` should be resolved
by the internal DNS. It is the internal name of the FrontOffice server. Same
for the other servers. If you can not change the internal DNS, it is possible
to handle this thanks to the file ``/etc/hosts`` of the system.

The variable `monarc_sql_password` is the password for the SQL database on the
BackOffice. Ansible will use it in order to create a new SQL user on the back
office with the corresponding databases.

Finally, launch Ansible from the `playbook` directory:

```bash
ansible-playbook monarc.yaml
```

Ansible will install and configure the back office, the front office(s) and the
reverse proxy. Consequently the configuration server should be able to contact
these servers through SSH. For more details on how to execute Ansible read the
next section.

### Optional maintenance page during native deployments

Maintenance is off by default. To serve a static HTML page on the existing RPX
while updating the applications, run from `playbook/`:

```bash
bash deploy.sh -i ../inventory/ -e monarc_maintenance=true
```

When using the existing wrapper, pass the same Ansible arguments to it:

```bash
./cronjob.sh -e monarc_maintenance=true
```

`cronjob.sh` forwards these arguments through `update.sh` and `deploy.sh` to Ansible.
Leave them out of the regular cron entry to keep scheduled runs without maintenance. The
maintenance page covers the Ansible deployment; the wrapper's inventory updates
before it and delivery-template synchronization afterwards run outside that window.

`deploy.sh` enables maintenance, runs the unchanged FO/BO/RPX deployment sequence,
and disables maintenance in an exit trap. It evaluates the flag through Ansible;
without the flag, the maintenance invocations skip their actions. A direct
`ansible-playbook monarc.yaml` call performs deployment only; use `deploy.sh` or
`cronjob.sh` for automatic maintenance and cleanup.

RPX returns HTTP **503** with `Retry-After: 300` instead of proxying FO, BO and
dashboard requests. The page needs no PHP or database connection. ACME challenge
URLs remain available, and other virtual hosts are unaffected. Ansible checks
Apache's configuration before each graceful reload. The first use requires the
MONARC virtual host already installed by the native RPX role.

Normal proxying is restored after deployment finishes, **including an Ansible
task failure**; the deployment command still reports the failure. This restores
routing, not application code or databases. If the Ansible process is killed,
the controller disconnects, or RPX becomes unreachable, automatic cleanup cannot
be guaranteed. After resolving the interruption, restore routing explicitly:

```bash
ansible-playbook -i ../inventory/ monarc-maintenance.yaml \
  -e monarc_maintenance_state=disabled
```

Use `monarc_maintenance_state=enabled` with the same standalone playbook to enable
maintenance manually. The standalone playbook requires an explicit state. For
maintenance across several separate deployment commands, enable it manually,
run those commands without `monarc_maintenance=true`, then disable it manually.

Include **all RPX hosts** when using `--limit`, for example:

```bash
bash deploy.sh -i ../inventory/ --tags fo --limit 'dev:rpx' \
  -e monarc_maintenance=true
```

This page covers the MONARC domain on RPX, including applications excluded from
a limited or tagged deployment. It blocks new requests; pause scheduled updates
and application jobs separately and let active work finish before migrations.
Check mode does not change maintenance state. Optional inventory variables
`monarc_maintenance_title`, `monarc_maintenance_message` and
`monarc_maintenance_retry_after` customize the page and retry interval.




## Notes

### Updating the inventory of Ansible

Adding/removing a client to/from the Ansible inventory can be done with the
script `update.sh` via cron as the user `ansible`.

```bash
crontab -e
```

Use the paths to your checkout and virtual environment, and the BackOffice's
internal DNS name or address. For example:

```bash
# m h  dom mon dow   command
0 * * * * /path/to/ansible-ubuntu/playbook/update.sh /path/to/ansible-ubuntu/playbook/ bo.internal.example.com /path/to/venv/bin/ansible-playbook /path/to/venv/bin/python
```

The fourth argument optionally selects the Python executable. Absolute paths
ensure the cron job uses the intended Ansible and Python environment.

The frequency of the task defined by cron is up to you.



The script ``update.sh`` will:

* update the inventory of Ansible;
* launch Ansible for the creation/suppression of clients;
* synchronize the template of deliveries.

The `add_inventory.py` and `del_inventory.py` scripts are used to dynamically
edit the inventory files of the configuration server. These scripts are used by
``update.sh``.

You can use `list_inventory.py` to check all the current clients in the
inventory of Ansible. If you want to check the connectivity between the
configuration server and the front office servers:

```bash
ansible@CFG:~$ ./list_inventory.py ../inventory/ | cut -f 1 -d ' ' | uniq | xargs -n 1 ping -w 1
```



### TLS certificate

#### Self-signed certificate

Generation of the certificate:

```bash
# openssl req -x509 -nodes -days 1000 -newkey rsa:2048 -keyout /etc/sslkeys/monarc.key -out /etc/sslkeys/monarc.crt
```

And then edit `playbook/monarc.yml` to set `SSLCertificateFile:` and
`SSLCertificateKeyFile:`, you **must** certbot support by setting
`certbot_enabled: false`

#### Let's Encrypt certificate

By default the playbook will attempt to generate a X509 ("https") certificate
using certbot and Let's Encrypt.

You don't need to set anything but you reverse proxy need an access to Let's
Encrypt API servers - if you set up `http_proxy` values in inventory the
certbot role will perform the right config for the renewal

The value of `emailFrom` will be used for the contact email while registering
the account with Let's Encrypt.

### Postfix

Installation of Postfix on the BO and the FO is **not done** by Ansible. You
have to do it manually.

The native roles use the local Postfix relay on `localhost:25`. They do not
generate a `smtpOptions` section: `emailFrom` configures the sender address,
not an SMTP server. MONARC submits mail to this local relay using plain SMTP;
Postfix separately manages TLS and authentication for its onward delivery.

The native FO configuration is `/var/www/<client-name>/local.php`, selected by
the Apache vhost's `APP_CONF_DIR`. FO installation and update roles regenerate
that file from their `client_config.php.j2` templates. Configure an external
SMTP server through `smtpOptions` in the managed template if local Postfix is
not used; an edit to the generated file alone will be overwritten by Ansible.

For example, the application supports this SMTP configuration:

```php
'smtpOptions' => [
    'host' => 'smtp.example.org',
    'port' => 587,
    'connection_class' => 'login',
    'connection_config' => [
        'username' => 'monarc@example.org',
        'password' => 'REPLACE_WITH_VAULT_MANAGED_PASSWORD',
        'ssl' => 'tls',
    ],
],
```

With explicit SMTP settings, Symfony Mailer negotiates STARTTLS when the server
advertises it and verifies its certificate. Use the certificate's hostname and
a trusted certificate chain. A Postfix log ending immediately after `STARTTLS`
means the message has not reached the queue; check the PHP transport exception
for the TLS error. An empty `ssl` setting does not disable Symfony 6.4's
automatic STARTTLS.

## Issues

For security issues please contact us to
[info@cases.lu](mailto:info@cases.lu?subject=MONARC).

For other issues (ideas, improvements, etc.), you can directly submit
it to [GitHub](https://github.com/monarc-project/MonarcAppFO/issues)

## License

This project is licensed under the GNU Affero General Public License v3.0.
See [LICENSE](LICENSE) for the full text.
