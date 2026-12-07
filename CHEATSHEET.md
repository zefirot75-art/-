# Шпаргалка серверов (Амстердам = мозг+веб, Новосибирск = на пенсию)
Правила: вставлять ПО ОДНОЙ СТРОКЕ; journal в UTC (телефон +3); grep после ПОСЛЕДНЕЙ загрузки (jsdelivr кэш);
коды: 403=защита жива, 502=бэкенд мёртв, 400=форма посылки, 28=маршрут глух.

## Деплой кода (Амстердам)
curl -fsSL -o /opt/salonbot/bot.py 'https://cdn.jsdelivr.net/gh/zefirot75-art/-@main/bot.py'   # скачать свежий код
grep -c TG_BOT /opt/salonbot/bot.py        # >0 = новая версия доехала
systemctl restart salonbot                 # применить
journalctl -u salonbot -n 30 --no-pager    # ошибки/трейсы
ss -tlnp | grep 8080                       # слушатель MAX-вебхука

## Конфиг и служба (Амстердам)
nano /opt/salonbot/.env                    # правка секретов (Ctrl+O, Enter, Ctrl+X)
grep -c '=' /opt/salonbot/.env             # число параметров
systemctl status salonbot --no-pager | head -5
systemctl enable salonbot                  # автостарт

## HTTPS (Амстердам)
certbot certificates                       # карточка домена и срок
certbot --nginx -d 24salonbot.ru.net       # выпуск/перевыпуск (email, Y, 2)
nginx -t && systemctl reload nginx         # проверка и применение конфига

## Подписка MAX (Амстердам)
set -a; . /opt/salonbot/.env; set +a       # загрузить секреты в shell
curl -sS -X POST "https://platform-api2.max.ru/subscriptions" -H "Authorization: ${MAX_BOT_TOKEN}" -H "Content-Type: application/json" -d "{\"url\": \"https://24salonbot.ru.net/max/webhook\", \"update_types\": [\"message_created\", \"bot_started\"], \"secret\": \"${MAX_WEBHOOK_SECRET}\"}"   # ждём success:true

## Карта связности (Амстердам)
curl -sS -o /dev/null -w '%{http_code}\n' -m 10 https://api.telegram.org/
curl -sS -o /dev/null -w '%{http_code}\n' -m 10 https://platform-api2.max.ru/
curl -sS -o /dev/null -w '%{http_code}\n' -m 10 https://api.mistral.ai/v1/models
curl -sS -o /dev/null -w '%{http_code}\n' -m 10 https://dikidi.net/

## База (Амстердам, локально)
PGPASSWORD='ПАРОЛЬ' psql -h 127.0.0.1 -U salon -d salonbot -c "select count(*) from leads;"
sudo -u postgres psql -c "\l"              # список баз

## Тесты с компьютера (PowerShell)
curl.exe -sS -o NUL -w "%{http_code}" -X POST https://24salonbot.ru.net/max/webhook -d "{}"   # 403
# браузер: https://24salonbot.ru.net (замочек); ping может молчать (ICMP закрыт) — не диагноз

## Новосибирск (пенсия)
systemctl disable --now salonbot dbtunnel nginx   # погасить всё; сервер удалить в панели после недели стабильности AMS

## Будущее: перенос базы в cloud.ru (когда грант)
# на AMS: pg_dump "postgresql://salon:ПАРОЛЬ@127.0.0.1:5432/salonbot" -Fc -f /tmp/salon.dump
# на cloud.ru-ВМ: pg_restore -d salonbot /tmp/salon.dump ; затем DATABASE_URL в .env на РФ-хост
