# Запуск на Windows

Проверенное окружение проекта — Python 3.11.9 и Django 5.2.20. Откройте корень проекта в PyCharm и выберите существующий интерпретатор `venv\Scripts\python.exe`. Если на другом компьютере окружения ещё нет, создайте его через `py -3.11 -m venv venv` после установки Python 3.11.9.

```powershell
.\venv\Scripts\python.exe --version
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -m django --version
$env:DJANGO_SECRET_KEY = (& .\venv\Scripts\python.exe -c 'from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())')
$env:DJANGO_DEBUG = '1'
.\venv\Scripts\python.exe manage.py check
.\venv\Scripts\python.exe manage.py migrate
.\venv\Scripts\python.exe manage.py runserver
```

Переменные PowerShell действуют в текущем сеансе. При запуске через PyCharm укажите те же переменные в конфигурации запуска. `.env.example` служит перечнем имён, текущая конфигурация читает переменные процесса. `DJANGO_ALLOWED_HOSTS` принимает список хостов через запятую, по умолчанию разрешены локальные хосты.

Откройте `http://127.0.0.1:8000/` и зарегистрируйтесь через форму. Для доступа к `/admin/` создайте отдельную учётную запись командой `.\venv\Scripts\python.exe manage.py createsuperuser`.

Для проверки поездки создайте её в разделе «Мои поездки». Скопируйте ссылку приглашения на странице поездки и откройте её в отдельном профиле браузера со вторым зарегистрированным пользователем. После входа нажмите «Присоединиться». Сеансы двух браузерных профилей позволяют одновременно проверить права организатора и участника.

## Search Lab

```powershell
.\venv\Scripts\python.exe -m providers import providers/fixtures/housing_demo.csv --demo
.\venv\Scripts\python.exe -m providers query Минск 2027-01-02 2027-01-04 5
```

Первая команда показывает демонстрационные записи в JSON. Вторая печатает запрос и ссылки для ручного поиска. Собственные файлы CSV или JSON передавайте без `--demo`. Формат полей указан в [API.md](API.md).

Для демонстрации подбора создайте поездку в Минск на две ночи для пяти человек с бюджетом жилья 400 BYN и пределом 300 м. Откройте «Жильё», импортируйте `providers/fixtures/housing_demo.csv` и установите флажок поиска по демоданным. В результате будет вариант 2 + 3 места за 371,00 BYN известных затрат. У второго объекта сборы неизвестны.

`TRIPFORGE_MAX_LODGINGS` задаёт лимит числа объектов от 1 до 6. Для поиска координат по адресу настройте `HEIGIT_API_KEY` через переменную среды. Формы ввода координат вручную доступны без ключа.
