# База данных

`core.ProviderGate` хранит момент следующего допустимого обращения к Nominatim. Один ключ применяется ко всем процессам приложения. Захват выполняется условным обновлением строки. Если процесс остановится до ответа, запись освобождается по истечении короткого срока.

`SearchCounter` хранит число зарезервированных кредитов Tavily за календарный месяц UTC или на поездку. Отдельный суточный ключ хранит попытки Gemini. Поле `PipelineRun.intelligence` хранит ограниченные карточки поиска со ссылками, найденными значениями и временем получения.

`SearchResponse` привязывает к поездке ключ запроса, ограниченный ответ и время истечения. Пустой ответ с действующим сроком означает выполняющийся запрос. Поле `PipelineRun.search_stats` хранит число запросов, резерв и фактический расход из ответов Tavily, число карточек и проверенных полей.

## Запуски конструктора

Операционные счётчики новых API хранятся отдельно от поездок. `SearchCounter` резервирует суточный, месячный или разовый расход. `ProviderGate` ограничивает частоту запросов из нескольких процессов. `ProviderState` хранит число запросов и ошибок, время последнего ответа, причину и срок паузы и известный остаток аккаунта с временем сверки. Эти таблицы содержат только технические показатели.

У `SourceListing` поля `coordinate_source` и `coordinate_precision` относятся к координатам квартиры. `Journey.point_sources` хранит источник и точность для каждой точки маршрута. Точность `city` соответствует центру города в городском маршруте, `building` — проверенному зданию, `exact` — найденному адресу или названному объекту, `selected` — точке пользователя. Пустое значение сохраняется у старых записей, где происхождение не фиксировалось.

`PipelineRun` связывает поездку с одним выполнением конструктора. Поля `started_at` и `finished_at` задают время запуска и окончания, `status` отделяет выполнение, полный и частичный результат и прерывание. В `stages` хранится список сообщений с временем и источником, в `budget` — снимок известной части бюджета, в `housing_search` — ссылка на сохранённое сравнение жилья. Условное ограничение базы допускает один выполняющийся запуск на поездку.

```mermaid
erDiagram
    TRIP ||--o{ PIPELINE_RUN : "запуски"
    TRIP ||--o{ SEARCH_RUN : "поиски жилья"
    SEARCH_RUN o|--o{ PIPELINE_RUN : "ссылка на сравнение"
```

Локальный backend по умолчанию — SQLite в `db.sqlite3`. PostgreSQL выбирается настройкой `TRIPFORGE_DB_ENGINE`. Встроенные миграции Django описывают таблицы административного интерфейса, авторизации, разрешений и сессий.

## Пользователь

`accounts.User` наследует `AbstractUser`. Первая миграция создала таблицу `accounts_user`. Ссылки на пользователя в других приложениях следует объявлять через `settings.AUTH_USER_MODEL`, чтобы Django корректно определял зависимость миграций.

| Поля | Назначение |
| --- | --- |
| `id`, `username` | Первичный ключ и уникальное имя входа |
| `password`, `last_login` | Хеш пароля и время последнего входа |
| `first_name`, `last_name`, `email` | Необязательные поля Django. Публичная форма их не собирает. |
| `is_active`, `is_staff`, `is_superuser`, `date_joined` | Статусы учётной записи, права администратора и дата регистрации |
| `groups`, `user_permissions` | Связи многие-ко-многим с группами и разрешениями Django |

```mermaid
erDiagram
    USER ||--o{ USER_GROUP : joins
    AUTH_GROUP ||--o{ USER_GROUP : includes
    USER ||--o{ USER_PERMISSION : receives
    AUTH_PERMISSION ||--o{ USER_PERMISSION : grants
    USER ||--o{ ADMIN_LOG_ENTRY : acts
    USER {
        bigint id PK
        string username UK
        string password
        datetime date_joined
    }
```

Промежуточные таблицы групп и разрешений создаёт Django.

## Поездки

`Trip` хранит пользовательские исходные параметры времени и расходов. Пробег, расход топлива, цена литра и дневная норма питания сохраняются десятичными числами. Оценки выводятся по актуальному маршруту и настройкам, поэтому после редактирования не требуется запускать повторный веб-поиск. `SourceListing.photo_url` хранит согласованную ссылку. `Deal.valid_from` хранит опубликованную дату начала акции, если она известна.

`Trip.origin` и `Trip.destination` содержат города. Необязательные `origin_point` и `destination_point` содержат конкретные точки, а их подтверждённые или введённые вручную координаты хранятся в `Journey`. Старые строки с городом и учреждением читаются через те же правила разбора. Изменение города или точки в форме очищает соответствующие координаты и ранее рассчитанную линию.

| Модель | Поля и связи |
| --- | --- |
| `Trip` | `title`, `origin`, `destination`, `start_date`, `end_date` описывают поездку. `planned_guests` — размер группы для расчётов. `budget_mode`, `budget` и `housing_budget` задают лимиты в BYN. `transport`, `housing_types`, `max_distance_m`, `interests` задают критерии поиска и планирования. `is_demo` отмечает синтетическую поездку. |
| `TripMember` | FK `trip` и `user`, роль `role`, состояние `status`. Уникальна пара поездка и пользователь. Для поездки допускается один организатор. |
| `Invitation` | UUID `id`, FK `trip`, уникальный `token_hash` и временные метки `expires_at`, `used_at`, `revoked_at`. |
| `Preference` | Связь 1:1 с `membership`, выбранные виды жилья `housing_types`, интересы `interests`, необязательный `personal_budget` в BYN. |

```mermaid
erDiagram
    USER ||--o{ TRIP_MEMBER : joins
    TRIP ||--|{ TRIP_MEMBER : includes
    TRIP ||--o{ INVITATION : issues
    TRIP_MEMBER ||--o| PREFERENCE : sets
```

Членство хранится в промежуточной таблице, потому что сама связь имеет роль и статус. При отзыве доступа меняется статус строки. При удалении поездки связанные строки, приглашения и предпочтения удаляются каскадно. Плановое число гостей задаётся независимо от числа аккаунтов.

## Жильё

В `SourceListing` отдельно хранятся предельное число гостей (`max_guests`), заявленные спальные места (`sleeping_places`), гости в базовом тарифе (`included_guests`) и доплата за дополнительного гостя (`extra_guest_price`). Поле `capacity` показывает, сколько гостей можно разместить по подтверждённым условиям тарифа. `quote_scope` связывает веб-тариф с городом, датами и составом группы.

`HousingIndexEntry` хранит один набор характеристик объекта для организатора. `identity` идентифицирует опубликованный адрес конкретной квартиры или каноническую ссылку. В `facts` у каждого значения есть дата наблюдения, источник и ссылка. Адрес используется до 90 дней, координаты, максимум гостей и спальные места до 30 дней. Тарифы, сборы и доступность хранятся в предложениях поездки. `SearchRun.walking_distances` хранит полученные от HeiGIT пешие расстояния по номеру варианта.

```mermaid
erDiagram
    USER ||--o{ HOUSING_INDEX_ENTRY : "проверенные характеристики"
    TRIP ||--o{ SOURCE_LISTING : "датированные предложения"
    TRIP ||--o{ SEARCH_RUN : "результаты подбора"
    SEARCH_RUN ||--o{ ACCOMMODATION_PLAN : "выбранный вариант"
```

| Модель | Поля и связи |
| --- | --- |
| `SourceListing` | FK `trip`, поля нормализованного [предложения](API.md), поисковый ключ `city_key`. URL уникален в поездке. Если источник даёт ID, пара `source`, `external_id` также уникальна в поездке. |
| `SearchRun` | FK `trip`, время `created_at`, критерии `criteria`, варианты `plans`, диагностика `source_diagnostics`, справочные объекты `source_references` и признаки ограничений `demo`, `limited`, `timed_out`. |
| `AccommodationPlan` | Связь 1:1 с `trip`, FK на `run`, индекс варианта, `total`, `diameter_m` по прямой, `walking_max_m` при расчёте пешком, `saved_at`, флаги цены, происхождения и доступности. |
| `PlanItem` | FK `plan`, назначенные гости `guests`, стоимость `cost` и `snapshot` с ценой, ссылкой и происхождением записи. |

```mermaid
erDiagram
    TRIP ||--o{ SOURCE_LISTING : owns
    TRIP ||--o{ SEARCH_RUN : starts
    TRIP ||--o| ACCOMMODATION_PLAN : selects
    SEARCH_RUN ||--o| ACCOMMODATION_PLAN : snapshots
    ACCOMMODATION_PLAN ||--|{ PLAN_ITEM : contains
```

Одна строка `SourceListing` представляет известное предложение. Привязка к поездке изолирует импорты участников разных групп. История расчёта хранит те цены, по которым применялись ограничения. Обновление цены источника не пересчитывает сохранённый план.

## Маршрут и развлечения

| Модель | Поля и связи |
| --- | --- |
| `Journey` | 1:1 с `Trip`. Координаты отправления и назначения, вводимые вручную время отправления и прибытия, ссылка на расписание, заметки и JSON-снимок `route`. |
| `Place` | FK `trip`. Название, категория, адрес, координаты, часы открытия, продолжительность, оценка стоимости для группы, источник и ID. |
| `Deal` | FK `trip`, название и URL Slivki, цена, срок, условия. URL уникален в поездке. |
| `ItineraryDay` | FK `trip`, уникальная дата в поездке, окно времени, бюджет, снимок маршрута `route`. |
| `ItineraryStop` | FK `day` и `place`. Начало и продолжительность посещения. Одно место добавляется в день один раз. |

```mermaid
erDiagram
    TRIP ||--o| JOURNEY : links
    TRIP ||--o{ PLACE : lists
    TRIP ||--o{ DEAL : lists
    TRIP ||--o{ ITINERARY_DAY : schedules
    ITINERARY_DAY ||--o{ ITINERARY_STOP : contains
    PLACE ||--o{ ITINERARY_STOP : appears
```

## Финансы и голосования

| Модель | Поля и связи |
| --- | --- |
| `BudgetLine` | FK `trip`, уникальная в поездке категория, плановая сумма `amount` |
| `Expense` | Плательщик `payer` через `TripMember`, сумма, категория, дата и описание |
| `ExpenseShare` | FK `expense` и `member`, уникальная в расходе доля участника, сумма |
| `Poll` | FK `trip`, вопрос, срок и отметка ручного завершения |
| `PollOption` | FK `poll` и подпись варианта |
| `Vote` | FK `poll`, `option`, `member`. Уникальна пара опрос и участник. |
| `Notification` | FK `member`, текст события, время создания, чтения, последней попытки и успешной отправки в Telegram |

```mermaid
erDiagram
    TRIP ||--o{ BUDGET_LINE : plans
    TRIP_MEMBER ||--o{ EXPENSE : pays
    EXPENSE ||--|{ EXPENSE_SHARE : splits
    TRIP_MEMBER ||--o{ EXPENSE_SHARE : shares
    TRIP ||--o{ POLL : opens
    POLL ||--|{ POLL_OPTION : offers
    POLL_OPTION ||--o{ VOTE : receives
    POLL ||--o{ VOTE : records
    TRIP_MEMBER ||--o{ VOTE : casts
    TRIP_MEMBER ||--o{ NOTIFICATION : receives
```

## Привязка Telegram

`TelegramLink` хранит один Telegram ID на пользователя и время подтверждения. Поля `password_reset_requested_at` и `password_reset_pending` задают время последнего запроса и указывают, ожидает ли он доставки. `TelegramLinkCode` хранит UUID, FK 1:1 на пользователя, хеш, срок и отметку использования кода привязки. Обе записи каскадно удаляются вместе с пользователем.

```mermaid
erDiagram
    USER ||--o| TELEGRAM_LINK : binds
    USER ||--o| TELEGRAM_LINK_CODE : receives
```
