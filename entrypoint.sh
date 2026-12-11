#!/bin/sh
set -e

# Применяем миграции к PostgreSQL (Neon) и собираем статику
python manage.py migrate --noinput
python manage.py collectstatic --noinput

# Запускаем веб-сервер Django в фоновом режиме
gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 2 &

# Запускаем вашего Telegram-бота в основном процессе
exec python manage.py run_tripforge_bot
