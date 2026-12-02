# Проверки

Настройте переменные среды по [инструкции запуска](SETUP.md), затем выполните в PowerShell.

```powershell
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe manage.py check
.\venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\venv\Scripts\python.exe manage.py test
```

Тесты импорта, дублей, неизвестной доступности, безопасности ссылок и истечения кеша можно запустить отдельно через `.\venv\Scripts\python.exe -m unittest providers.tests`. Тесты кеша используют управляемые часы и имитации адаптеров.

Тесты `manage.py test accounts core` проверяют регистрацию, хеширование пароля, вход и выход, валидацию, CSRF, защиту профиля и HTTP-перенаправление. Django создаёт тестовую SQLite-базу для классов `TestCase`. Команда `manage.py migrate --check` проверяет, применены ли миграции к локальной базе.

`manage.py test trips` проверяет CRUD организатора, изоляцию чужой поездки, ввод бюджета и дат, одноразовое приглашение, истечение, отзыв доступа и редактирование собственных предпочтений.

`check` проверяет конфигурацию, а `makemigrations --check --dry-run` выявляет изменения моделей без записи миграций. Для проверки конфигурации развёртывания запустите `check --deploy` с выключенным `DJANGO_DEBUG`. Фактические результаты указаны в [PROGRESS.md](../PROGRESS.md).
