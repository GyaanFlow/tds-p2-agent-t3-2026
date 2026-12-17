#!/bin/sh
# HTTP probe only for the bot role; worker roles are healthy while their process runs (the platform restarts it if it exits).
[ "${APP_ROLE:-bot}" != "bot" ] && exit 0
exec python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/healthz',timeout=4)"
