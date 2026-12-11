# Развёртывание без Docker

## Бесплатный хостинг для защиты

- **Render Free + Neon**. Веб-сервис для Django с HTTPS и сборкой из GitHub. После 15 минут без входящих запросов экземпляр засыпает. Следующее открытие может занять около минуты. Для PostgreSQL можно подключить действующую базу Neon. [Ограничения Render Free](https://render.com/docs/free) · [Django на Render](https://render.com/docs/deploy-django)
- **Railway Free / Full Trial + Neon**. Бесплатный вариант без карты. На Free приложение засыпает при простое. Подтверждённый Full Trial даёт полноценный исходящий доступ для PostgreSQL и внешних API. На Limited Trial этот доступ ограничен. [Тарифы и верификация Railway](https://docs.railway.com/pricing/free-plan)
- **Koyeb Free + Neon**. Один бесплатный веб-экземпляр с 512 МБ памяти, доступен Франкфурт. Приложение засыпает после часа без запросов. При регистрации площадка требует проверку карты. [Экземпляры Koyeb](https://www.koyeb.com/docs/reference/instances) · [Условия регистрации Koyeb](https://www.koyeb.com/docs/faqs/pricing)

Для первого развёртывания выбран кандидат Render. Бот может работать отдельным процессом на ноутбуке, используя ту же базу Neon, что и сайт. Для проверки базы достаточно сначала сверить ветку, состояние вычислительного узла и остаток квоты в Neon. Затем следует проверить TLS-соединение и состояние миграций, без их применения. После развёртывания выполните диагностику внешних API именно с хостинга и проведите контрольное формирование поездки. [Тарифы Neon](https://neon.com/docs/introduction/plans)

Для Neon перенесите поля из окна подключения в `POSTGRES_HOST`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` и `POSTGRES_PORT`. Если в строке подключения указаны `sslmode=require` и `channel_binding=require`, установите `POSTGRES_SSLMODE=require` и `POSTGRES_CHANNEL_BINDING=require`. Храните пароль в секретах хостинга или локальном `.env`. Параметр `TRIPFORGE_DB_ENGINE=postgresql` переключает Django на PostgreSQL. Применение миграций создаёт схему, для переноса данных из существующей SQLite потребуется отдельный шаг.

## Опубликовать сайт и оставить окно оператора на ноутбуке

Подключите веб-сервис и команду `run_tripforge_operator` к одной ветке и базе PostgreSQL. В обеих конфигурациях задайте `TRIPFORGE_OPERATOR_REFINEMENT_ENABLED=1`. При открытом окне сайт ставит запросы посетителей в общую очередь, а процесс на ноутбуке использует настроенные у него API для предварительного маршрута, жилья и мест. Работа с операторским ответом идёт параллельно. Для расчёта при закрытом окне нужны ключи провайдеров и на веб-сервере: обычный конструктор выполнит запрос сам.

Посетитель вводит собственные параметры по публичному адресу сайта. Запрос и результат хранятся в общей базе, поэтому проверяющему достаточно браузера. Для приёмки создайте поездку с публичного адреса, проверьте её появление в окне и результат на той же странице. Затем закройте окно и проверьте, что конструктор всё ещё обращается к настроенным источникам.

## Установка на собственном сервере

Целевой вариант для Linux — Python 3.11.9, PostgreSQL, Gunicorn, Nginx и systemd. Создайте отдельного системного пользователя `tripforge` и роль PostgreSQL с доступом к своей базе. База и Gunicorn работают на внутреннем интерфейсе. Имя HTTPS-домена и сертификат задаются на сервере.

Клонируйте закрытый репозиторий в `/srv/tripforge`. Под пользователем приложения из этого каталога выполните:

```bash
python3.11 -m venv venv
venv/bin/python -m pip install -r requirements.txt
venv/bin/python -m pip check
```

Для нового сервера создайте `.env` по `.env.example` с правами 0600. Задайте случайный `DJANGO_SECRET_KEY`, `DJANGO_DEBUG=0`, `DJANGO_ALLOWED_HOSTS` с доменом и `DJANGO_CSRF_TRUSTED_ORIGINS` с его HTTPS-адресом. Настройте `TRIPFORGE_DB_ENGINE=postgresql` и `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`. Веб-процесс и бот читают один файл конфигурации. Включите `DJANGO_TRUST_PROXY_SSL_HEADER=1` после настройки перезаписи заголовка на доверенном TLS-прокси. Включайте HSTS после проверки TLS, а поддомены и preload только после проверки всего домена.

```bash
venv/bin/python manage.py check --deploy --fail-level WARNING
venv/bin/python manage.py migrate --noinput
venv/bin/python manage.py migrate --check
venv/bin/python manage.py collectstatic --noinput
venv/bin/python manage.py createsuperuser
```

Создавайте администратора один раз. Перед обновлением действующего экземпляра сохраните резервную копию PostgreSQL и проверьте восстановление на отдельной базе.

## Службы

Пример `tripforge-web.service`:

```ini
[Unit]
Description=TripForge web
After=network-online.target

[Service]
Type=simple
User=tripforge
WorkingDirectory=/srv/tripforge
ExecStart=/srv/tripforge/venv/bin/gunicorn config.wsgi:application --bind 127.0.0.1:8000 --workers 3 --timeout 150
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

При настроенном токене создайте отдельную службу `tripforge-bot.service` с тем же каталогом и пользователем. Для неё задайте `ExecStart=/srv/tripforge/venv/bin/python manage.py run_tripforge_bot`. На одном токене запускается только один процесс polling. После переключения со старого хоста подтвердите команды в личном чате.

Скрипт `entrypoint.sh` применяет миграции, собирает статику и запускает только Gunicorn. По умолчанию он слушает порт 8000, а хостинг может задать `PORT`. Бот запускается отдельно командой `python manage.py run_tripforge_bot`. Сайт остаётся доступен, пока бот остановлен или его токен недействителен. Для отправки кодов восстановления и отвязки Telegram требуется действующий токен хотя бы у одного настроенного процесса приложения.

## Обратный прокси

Используйте HTTPS и перенаправление HTTP на HTTPS. В TLS-блоке Nginx установите лимит тела 2 МиБ и таймаут чтения 160 секунд для формирования поездки. Настройте ограничения частоты запросов по IP на `/accounts/login/`, `/accounts/register/`, `/admin/login/` и `/api/v1/`. Отдельно ограничьте число одновременных запросов формирования. DRF дополнительно учитывает запросы пользователя в пределах процесса.

```nginx
location / {
    client_max_body_size 2m;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_read_timeout 160s;
    proxy_pass http://127.0.0.1:8000;
}
```

Формат журналов доступа должен исключать URI, строку запроса, Referer и cookie, чтобы не сохранять ссылки приглашений и переходы по ним. Ограничьте исходящие соединения настроенными API. После запуска проверьте HTTPS, вход, статику, карту, создание тестовой поездки, бюджет и бот по необходимости. Только после проверки целевого хоста переключайте основной адрес. [Контроль Django](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/) · [Развёртывание Gunicorn](https://docs.gunicorn.org/en/stable/deploy.html)
