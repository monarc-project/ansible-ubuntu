#!/bin/bash
set -euo pipefail
cd /var/www/html/monarc
test -f data/.ansible-initialized
test -f vendor/autoload.php
mkdir -p data/cache data/LazyServices/Proxy data/DoctrineORMModule/Proxy data/import/files public/captcha
chown -R www-data:www-data data public/captcha
# A replacement container must not reuse configuration/Doctrine caches from the old image.
find data/cache data/LazyServices/Proxy data/DoctrineORMModule/Proxy -type f -delete
exec apache2-foreground
