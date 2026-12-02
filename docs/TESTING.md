# Проверки

Настройте переменные среды по [инструкции запуска](SETUP.md), затем выполните в PowerShell.

```powershell
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe manage.py check
.\venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\venv\Scripts\python.exe manage.py test
```

Тесты импорта, дублей, неизвестной доступности, безопасности ссылок и истечения кеша можно запустить отдельно через `.\venv\Scripts\python.exe -m unittest providers.tests`. Тесты кеша используют управляемые часы и имитации адаптеров.

`check` проверяет конфигурацию, а `makemigrations --check --dry-run` выявляет изменения моделей без записи миграций. Для проверки конфигурации развёртывания запустите `check --deploy` с выключенным `DJANGO_DEBUG`. Фактические результаты указаны в [PROGRESS.md](../PROGRESS.md).
