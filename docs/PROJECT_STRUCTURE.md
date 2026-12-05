# Структура проекта

- `providers/tavily.py` — поисковые запросы, расход кредитов и кеш результатов.
- `providers/exa.py`, `providers/serper.py` — дополнительные веб-поисковики с общим контрактом результата.
- `providers/firecrawl.py` — извлечение текста отдельной разрешённой страницы и получение фактического остатка кредитов.
- `providers/geoapify.py`, `providers/locationiq.py` — резервные адреса, подсказки, места и маршруты.
- `providers/billing.py`, `core/admin.py`, `core/management/commands/provider_balance.py` — резервирование квот, панель администрирования и обновление остатка Firecrawl.
- `trips/test_provider_fallbacks.py` — тесты поискового резерва, геокодирования, квот и формирования черновика.
- `providers/gemini.py` и `providers/prompts.py` — клиент Gemini, системные инструкции и JSON Schema.
- `providers/evidence.py` — проверка подтверждающих фрагментов и нормализация данных для расчёта.
- `providers/dadata.py` и `trips/static/trips/address_suggestions.js` — серверный шлюз DaData и выбор подсказки в форме.
- `providers/nominatim.py` и `providers/fallback.py` — проверка точек через разрешённый геокодер и бюджет резервных попыток.
- `providers/manual_reserve.py` и `trips/reserve_views.py` — ручной импорт по первоисточникам и точечное обновление часов работы.
- `trips/intelligence.py` — сценарии разбора описания и веб-поиска из конструктора.
- `itineraries/planning.py` — события дороги и проживания, интервалы для планировщика и оценки топлива и питания.
- `accommodations/presentation.py`, `providers/names.py`, `providers/photos.py` — подготовка карточек и проверка разрешённых ссылок на фото.
- `core/templatetags/journey_units.py` — форматирование метров и секунд для интерфейса.

- `trips/pipeline.py` — оркестратор формирования черновика и сохранения этапов.
- `trips/test_pipeline.py` — интеграционные тесты HTTP-формы, подбора, частичного результата и прав доступа.
- `trips/templates/trips/pipeline_status.html` — фрагмент для карточки поездки и обновлений состояния.
- `trips/migrations/0003_pipelinerun.py` — таблица запусков конструктора.

| Путь | Назначение |
| --- | --- |
| `manage.py` | Точка входа для проверок, тестов, миграций и локального сервера |
| `config/settings.py` | Конфигурация Django и чтение переменных среды |
| `config/urls.py` | Корневая таблица URL, подключает администрирование, аккаунты и главную |
| `config/asgi.py`, `config/wsgi.py` | Точки входа для соответствующих серверов приложений |
| `accounts/`, `accommodations/`, `core/`, `trips/` | Каркасы приложений Django |
| `apps.py` в приложениях | Класс конфигурации приложения |
| `models.py`, `views.py`, `admin.py`, `tests.py` в приложениях | Модели, представления, регистрация моделей в админке и тесты |
| `migrations/__init__.py` в приложениях | Объявляет пакет для будущих миграций |
| `accounts/migrations/0001_initial.py` | Первая миграция пользовательской модели |
| `accounts/forms.py`, `accounts/urls.py` | Форма регистрации и маршруты аккаунта |
| `core/urls.py` | Маршрут главной страницы |
| `templates/base.html` | Общий каркас страниц, навигация и сообщения |
| `accounts/templates/accounts/` | Шаблоны регистрации, входа и профиля |
| `core/templates/core/home.html`, `core/static/core/site.css` | Главная страница и общие стили |
| `core/static/core/forms.js`, `core/static/core/braslav-lakes.jpg`, `core/static/core/favicon.png` | Состояние отправки форм, иллюстрация на главной и значок вкладки |
| `core/demo.py`, `core/management/commands/seed_tripforge_demo.py` | Приватный учебный сценарий для существующего аккаунта |
| `trips/urls.py`, `trips/forms.py`, `trips/services.py` | Маршруты, формы поездки и предпочтений, проверки членства и операции с приглашениями |
| `trips/migrations/0001_initial.py` | Первая схема поездок, участников, приглашений и предпочтений |
| `trips/templates/trips/` | Список, детали, создание и редактирование, подтверждение удаления, принятие приглашения и предпочтения |
| `__init__.py` | Объявляет каталог пакетом Python |
| `main.py` | Исходный пустой файл, сохранённый из локального проекта |
| `requirements.txt` | Закреплённые версии зависимостей Python |
| `providers/contracts.py`, `providers/search.py` | Модели обмена между адаптерами, поиск, кеш и резервный запрос |
| `providers/imports.py`, `providers/__main__.py` | Проверка ручного импорта и вход в Search Lab через `python -m providers` |
| `providers/fixtures/housing_demo.csv`, `providers/tests.py` | Демонстрационные предложения и тесты Search Lab |
| `providers/http.py`, `providers/heigit.py` | HTTPX-транспорт, геокодирование и маршрутизация через HeiGIT |
| `accommodations/engine.py` | Чистый алгоритм расчёта и сравнения комбинаций |
| `accommodations/forms.py`, `accommodations/urls.py`, `accommodations/services.py` | Формы загрузки и координат, маршруты, запись предложений и снимков подбора |
| `accommodations/housing_index.py` | Правила хранения характеристик, сроков актуальности веб-тарифов, повторного использования и дедупликации |
| `accommodations/migrations/0001_initial.py` | Первая схема хранения предложений, запусков и плана |
| `accommodations/templates/accommodations/` | Список жилья, импорт, результаты и подтверждение координат |
| `providers/overpass.py` | Импорт мест из Overpass |
| `providers/brave.py`, `providers/cities.py`, `providers/geonames.py`, `providers/data/` | Поисковые ссылки Brave, центры городов и датированные справочные объекты GeoNames |
| `core/form_fields.py`, `config/environment.py` | Общие календарные поля и загрузка локальных настроек |
| `core/management/commands/probe_tripforge_service.py` | Проверка одного внешнего сервиса без вывода секретов |
| `itineraries/models.py`, `itineraries/migrations/` | Точки маршрута, места, акции и план дня, миграция схемы |
| `itineraries/forms.py`, `itineraries/views.py`, `itineraries/urls.py` | Проверяемые формы и маршруты для просмотра и редактирования |
| `itineraries/services.py`, `itineraries/scheduling.py` | Проверка интервалов, подготовка координат и распределение посещений |
| `itineraries/tests.py`, `itineraries/static/itineraries/map.js`, `itineraries/templates/itineraries/` | Тесты, карта Leaflet и HTML страниц |
| `collaboration/models.py`, `collaboration/migrations/` | План, расходы, доли, опросы и уведомления |
| `collaboration/calculations.py`, `collaboration/services.py` | Расчёты и операции записи, общие для сайта и клиентов |
| `collaboration/forms.py`, `collaboration/views.py`, `collaboration/urls.py`, `collaboration/notification_urls.py` | Формы, представления и адреса бюджета, расходов, опросов и уведомлений |
| `collaboration/tests.py`, `collaboration/templates/collaboration/`, `templates/pagination.html` | Тесты, страницы и общий блок переходов между страницами |
| `api/serializers.py`, `api/views.py`, `api/urls.py`, `api/tests.py` | Валидация JSON, сериализация моделей, доступ по объектам и тесты |
| `telegram_bot/models.py`, `telegram_bot/linking.py`, `telegram_bot/migrations/` | Одноразовые коды, привязка и её схема |
| `telegram_bot/bot.py`, `telegram_bot/commands.py`, `telegram_bot/delivery.py` | Обработчики Aiogram, общие операции Django, очередь отправки |
| `telegram_bot/views.py`, `telegram_bot/urls.py`, `telegram_bot/templates/` | Страница привязки и POST-операции профиля |
| `telegram_bot/management/commands/run_tripforge_bot.py`, `telegram_bot/tests.py` | Запуск отдельного процесса и тесты |
| `Dockerfile`, `compose.yaml`, `.dockerignore` | Образ приложения, локальный запуск с PostgreSQL и исключения из контекста сборки |
| `.github/workflows/test.yml` | CI для Windows и Linux с SQLite и системным PostgreSQL |
| `.env.example` | Список переменных конфигурации с пустыми значениями |
| `.gitignore` | Исключения Git для локального окружения, секретов и файлов сборки |
| `venv/`, `.idea/` | Локальные файлы интерпретатора и PyCharm |
| `docs/` | Документация для установки, изучения и защиты |
| `README.md`, `AGENTS.md`, `CODEX_START.md` | Обзор, правила работы и стартовое задание |
| `PROJECT_SPEC.md`, `DECISIONS.md`, `ROADMAP.md`, `PROGRESS.md` | Требования, решения, порядок реализации и журнал проверок |

## Иллюстрация на главной

`core/static/core/braslav-lakes.jpg` создан через встроенный ImageGen и сохранён как JPEG для сайта. Сцена иллюстрирует ландшафт региона. Текст запроса к генератору приведён для воспроизводимости.

> Photorealistic horizontal editorial travel photograph for the TripForge landing page. High viewpoint above a quiet lake in Belarus's Braslav region, dark pine trees on the near shore, winding blue water between low forested islands, soft golden early-evening light and realistic detail. A wide cinematic landscape with the central landscape readable in a 3:2 crop. No landmarks requiring exact identification, no people, no text, no logos, no watermark.
