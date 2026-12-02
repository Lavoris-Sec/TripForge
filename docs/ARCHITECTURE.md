# Архитектура

Django 5.2.20 принимает HTTP-запросы и сопоставляет URL с представлением. Настройки находятся в `config`. Представления `core` и `accounts` формируют HTML на сервере.

```mermaid
flowchart LR
    Browser["Браузер"] --> Middleware["Django middleware"]
    Middleware --> Urls["config.urls"]
    Urls --> Admin["Django Admin"]
    Urls --> Account["Представления accounts"]
    Urls --> Home["Главная core"]
    Account --> Form["Формы Django"]
    Account --> Templates["Шаблоны HTML"]
    Home --> Templates
    Urls --> Trips["Представления trips"]
    Trips --> Access["Проверки членства и операции trips.services"]
    Access --> ORM
    Trips --> Templates
    Urls --> Housing["Представления accommodations"]
    Housing --> Access
    Housing --> Import
    Housing --> Engine["TripForge Engine"]
    Housing --> Discovery["Overpass, GeoNames, ссылки Brave"]
    Discovery --> Import
    Engine --> Contract
    Housing --> ORM
    Housing --> Geo["Кеш и геокодирование HeiGIT"]
    Urls --> Itinerary["Представления itineraries"]
    Itinerary --> Access
    Itinerary --> Geo
    Itinerary --> Overpass["Overpass API"]
    Itinerary --> ORM
    Itinerary --> Leaflet["Leaflet и тайлы OSM в браузере"]
    Urls --> Collaboration["Представления collaboration"]
    Collaboration --> Access
    Collaboration --> Finance["Чистые расчёты"]
    Collaboration --> ORM
    Urls --> API["JSON API v1"]
    API --> Access
    API --> Collaboration
    Telegram["Telegram Bot API"] --> Bot["Процесс Aiogram"]
    Bot --> Access
    Bot --> Collaboration
    Bot --> ORM
    Form --> ORM
    Admin --> ORM["Django ORM"]
    ORM --> Database[("SQLite или PostgreSQL")]
    CLI["Search Lab CLI"] --> Import["Импорт CSV / JSON"]
    CLI --> Query["Резервный поисковый запрос"]
    Import --> Contract["Нормализованное предложение"]
    Service["Сервис адаптеров"] --> Contract
```

| Пакет | Назначение |
| --- | --- |
| `accounts` | Пользователь, регистрация, сеанс и профиль |
| `trips` | Поездки, членство, приглашения и предпочтения |
| `accommodations` | Импорт, предложения, геокодирование и подбор комбинаций жилья |
| `core` | Главная страница и общие элементы |
| `providers` | Контракт и нормализация предложений, кеш и терминальный Search Lab |
| `itineraries` | Маршрут, места и акции, план по дням |
| `collaboration` | Плановый бюджет, расходы, расчёт переводов, голосования и уведомления |
| `api` | Сериализаторы, аутентификация сеанса, пагинация и JSON-представления |
| `telegram_bot` | Привязка Telegram, команды и доставка уведомлений |

Форма регистрации проверяет имя и пароль, сохраняет пользователя и перенаправляет браузер на страницу входа. Это шаблон Post/Redirect/Get. Обновление страницы после успешной операции повторяет GET.

В локальном Compose Gunicorn обрабатывает запросы Django, WhiteNoise отдаёт собранные статические файлы, PostgreSQL хранит данные. Aiogram работает отдельным процессом и использует ту же базу. В разработке `runserver` и SQLite позволяют обойтись одним процессом.
