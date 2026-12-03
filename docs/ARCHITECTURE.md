# Архитектура

## TripForge Intelligence

```mermaid
flowchart LR
    U["Описание поездки"] --> G["Gemini с JSON Schema"]
    G --> F["Форма подтверждения Django"]
    F --> P["TripForge Pipeline"]
    P --> T["Tavily Search"]
    T --> X["Gemini и проверка фрагментов в Python"]
    T -->|При отказе Gemini| E["Разбор по правилам"]
    X --> N["Нормализованные предложения поездки"]
    E --> N
    I["Проверенные характеристики Housing Index"] --> N
    R["Предыдущие свежие тарифы этой поездки"] -->|Продолжить поиск| N
    N --> H["TripForge Engine"]
    H --> S["Сравнение, расписание и карточка поездки"]
```

Форма описания даёт предварительное заполнение. Сохраняет поездку обычная форма Django. В конструкторе данные поиска идут в существующие сервисы жилья и расписания, поэтому правила подбора одинаковы для импорта и автоматического поиска.

Долговременный индекс ограничен разрешёнными характеристиками объектов. Цены и доступность привязаны к поездке и истекают независимо от характеристик объекта. При продолжении поиска свежие предложения объединяются до пересчёта. Это позволяет учитывать квартиры, найденные в разных запусках.

## Автоматическое формирование поездки

Организатор отправляет форму создания или нажимает кнопку в существующей поездке. Сервис `trips/pipeline.py` передаёт координаты, найденное жильё и места в существующие сервисы. Это сохраняет одинаковые правила расчёта при ручной работе и при запуске конструктора.

```mermaid
flowchart TD
    A["Форма поездки"] --> B["Оркестратор trips.pipeline"]
    B --> C["HeiGIT и справочник городов"]
    C --> D["Overpass: жильё и места"]
    D -->|Нет результата| E["Снимок GeoNames"]
    D --> F["Нормализация и TripForge Engine"]
    E --> F
    C --> G["Маршрут HeiGIT"]
    F --> H["Расписание, бюджет и сохранение"]
    G --> H
    H --> I["Карточка поездки и уведомления участников"]
    I --> J["Запущенный Telegram-бот"]
```

Сетевые запросы выполняются до транзакции записи. Когда запросы завершились, сервис проверяет, совпадают ли параметры поездки с первоначальными, и сохраняет черновик. Отдельная запись запуска содержит обработанные этапы, поэтому интерфейс может показать предупреждения даже при частичном результате.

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
