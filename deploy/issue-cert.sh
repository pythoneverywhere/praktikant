#!/usr/bin/env bash
# Выпускает TLS-сертификат, как только DNS домена указывает на этот сервер. Запускается cron'ом раз в 10 минут.
set -euo pipefail
IP=93.95.97.179
for d in online-praktikant.ru www.online-praktikant.ru; do
  [[ "$(dig +short A "$d" @8.8.8.8 | tail -1)" == "$IP" ]] || exit 0
done
certbot --nginx --non-interactive --agree-tos --register-unsafely-without-email --redirect \
  -d online-praktikant.ru -d www.online-praktikant.ru
rm -f /etc/cron.d/praktikant-cert
systemctl reload nginx
echo "certificate issued $(date)" >> /var/log/praktikant-cert.log
