#!/bin/bash
set -euo pipefail
cd /var/www/html/monarc
test -f data/.ansible-initialized
test -f vendor/autoload.php
mkdir -p data/cache data/LazyServices/Proxy data/DoctrineORMModule/Proxy data/import/files public/captcha
chown -R www-data:www-data data public/captcha
# A replacement container must not reuse configuration/Doctrine caches from the old image.
find data/cache data/LazyServices/Proxy data/DoctrineORMModule/Proxy -type f -delete
# Do not inherit a baked-in development proxy or resolve an absent sidecar.
a2disconf scenario-ui-proxy >/dev/null 2>&1 || true
if [ "${MONARC_SCENARIO_ENABLED:-false}" = true ]; then
    a2enmod proxy proxy_http headers >/dev/null
    ln -sf "/deployment/scenario-${MONARC_OFFICE:?}-proxy.conf" /etc/apache2/conf-enabled/scenario-deployment.conf
else
    rm -f /etc/apache2/conf-enabled/scenario-deployment.conf
fi
apache2ctl configtest
exec apache2-foreground
