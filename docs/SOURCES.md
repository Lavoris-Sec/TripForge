# Источники Search Lab

## Уточнение карточек и координат

- Tavily Search Basic и Advanced расходуют соответственно 1 и 2 кредита. Официальный Extract возвращает Markdown или очищенный текст. Для Basic стоимость составляет 1 кредит за 5 успешных извлечений, для Advanced — 2. TripForge использует Basic Extract и запрашивает до 5 известных публичных URL за вызов. Поле `usage.credits` может быть равно 0, пока у поставщика не накопилось 5 успешных извлечений. [Search](https://docs.tavily.com/documentation/api-reference/endpoint/search) · [Extract](https://docs.tavily.com/documentation/api-reference/endpoint/extract)
- Если Tavily передал явный блок JSON-LD, приложение читает тип объекта, улицу, вместимость и координаты из его метаданных. Extract не гарантирует выдачу исходного HTML и JSON-LD. Неизвестные данные остаются пустыми.
- Photon — резерв по точному адресу. Публичный экземпляр komoot допускает небольшое число запросов. Приложение сверяет город, улицу, номер дома и страну. Данные основаны на OpenStreetMap. Публичный Nominatim для этого резерва не подключён. [Условия использования Photon](https://github.com/komoot/photon#demo-server) · [Политика публичного Nominatim](https://operations.osmfoundation.org/policies/nominatim/)
- Для предварительной оценки ставки в RUB применяется текущий опубликованный курс НБРБ. Цена источника и пересчёт показываются отдельно. [Официальный ответ НБРБ](https://api.nbrb.by/exrates/rates/RUB?parammode=2)

## TripForge Intelligence на 03.12.2026

| Провайдер | Использование |
| --- | --- |
| Tavily Researcher | Официальный Search Basic, один кредит на запрос при бесплатной квоте в 1 000 кредитов. Основной запрос работает по всему вебу, дополнительные запросы уточняют тематику и домены. Из ответов используются заголовки, ссылки, время получения, дата публикации при наличии и ограниченные доказательные фрагменты. [Search API](https://docs.tavily.com/documentation/api-reference/endpoint/search) · [Тарифы](https://www.tavily.com/pricing) · [Условия хранения](https://help.tavily.com/articles/1612400809-storing-caching-retaining-output) |
| Gemini Developer API | Для `gemini-3.1-flash-lite` подтверждены бесплатные текстовые запросы, Structured Outputs и успешный живой вызов. В документации также заявлены бесплатный текстовый режим и Structured Outputs для `gemini-3.5-flash-lite`. В TripForge настроена проверенная модель 3.1. Поисковые инструменты Gemini не включены. [Поддержка 3.1](https://ai.google.dev/gemini-api/docs/models/gemini-3.1-flash-lite) · [Поддержка 3.5](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite) · [Тарифы](https://ai.google.dev/gemini-api/docs/pricing) |

Tavily допускает хранение и кеширование выдачи с соблюдением прав первоисточника. TripForge кеширует ограниченные результаты на десять минут в пределах одной поездки. Данные страницы поступают только через видимые поля Search API. Для отображения сохраняются ссылки, извлечённые поля и короткие фрагменты. Поисковый сниппет может быть старше времени запроса. Для Gemini Free Tier Google предусматривает использование данных для улучшения сервиса. [Данные и условия Tavily](https://help.tavily.com/articles/4716869118-attribution-third-party-content-rights) · [Условия Gemini](https://ai.google.dev/gemini-api/terms)

Проверка официальных страниц выполнена 3 декабря 2026 года. Таблица отражает поля, которые можно встретить в пользовательском интерфейсе. Доступность полей через API проверяется отдельно.

| Источник и официальные страницы | Поля для ручной проверки | Статус автоматического доступа и лимиты |
| --- | --- | --- |
| Kufar ([поиск недвижимости](https://helpcenter.kufar.by/knowledge_base/item/275477), [изменения соглашения](https://helpcenter.kufar.by/knowledge_base/item/374656?sid=78868)) | Тип объекта, город, цена, ссылка | Разрешённый API чтения объявлений и лимиты не подтверждены. Страница полного соглашения недоступна инструменту просмотра. |
| Realt ([каталог](https://realt.by/), [соглашение](https://realt.by/agreement/)) | Тип, адрес, цена, ссылка | Соглашение описывает MLS для профессиональных участников. Права доступа TripForge, API и квоты не подтверждены. |
| Slivki ([каталог](https://www.slivki.by/), [соглашение](https://www.slivki.by/polzovatelskoe-soglashenie-slivki)) | Цена акции, размер скидки, город, условия | API и квоты не подтверждены. Ручной импорт скидок предусмотрен на этапе развлечений. |
| Nochy ([каталог](https://nochy.by/)) | Город, тип жилья, цена, ссылка | Публичный каталог найден. API, разрешение на автоматический сбор и квоты не подтверждены. |
| Google ([справка AI Mode](https://support.google.com/websearch/answer/16011537?hl=en)) | Ссылки для самостоятельной проверки | Подтверждён пользовательский интерфейс. Разрешённый API для этого сценария и квоты не подтверждены. |

Живые тесты API требуют официального интерфейса и разрешения на чтение. В текущем этапе проверены публичные страницы документации. Приложение генерирует ссылку на обычный Google Search и текст, который пользователь может вставить в AI Mode. Данные из первоисточника пользователь переносит в CSV или JSON самостоятельно. Вместимость и сборы остаются пустыми, если достоверных данных нет. Записи ручного импорта получают статус доступности `unknown`.

## Карты и геоданные

| Источник | Поля и ограничения | Статус на 03.12.2026 |
| --- | --- | --- |
| [HeiGIT](https://ask.openrouteservice.org/t/deprecating-api-openrouteservice-org-in-favour-of-api-heigit-org/7912), [Directions](https://giscience.github.io/openrouteservice/api-reference/endpoints/directions/requests-and-return-types) и [Matrix](https://giscience.github.io/openrouteservice/api-reference/endpoints/matrix/) | Точки, геометрия, метры и секунды. Приложение отправляет максимум 25 точек на маршрут и 6 объектов в пешеходную матрицу. Квота зависит от плана владельца ключа. | Контракты и сценарии отказа проверены с mock. Живые вызовы ожидают ключа. |
| [Overpass](https://dev.overpass-api.de/overpass-doc/en/preface/commons.html) | ID, название, категория, координаты места. Не более 30 объектов в пределах 3 км на запрос TripForge. Кеш на час и пауза 60 секунд между внешними запросами в одном процессе. | Две попытки из локальной среды не получили данные. Контрольная попытка HTTPX завершилась без HTTP-ответа. Сохранение и дедупликация проверены с mock. |
| [Тайлы OpenStreetMap](https://operations.osmfoundation.org/policies/tiles/) и [Leaflet 1.9.4](https://leafletjs.com/examples-v1/quick-start/) | Тайлы загружаются браузером для отображаемой области. Есть атрибуция, список точек доступен отдельно. | Подключение реализовано. Тесты Django проверяют данные для карты. |

## Повторная проверка для Search Lab v0.3 — 03.12.2026

| Источник | Наблюдение и принятое ограничение |
| --- | --- |
| Kufar | `robots.txt` вернул 200 и допускает корневой URL. Главная вернула 302, переход не выполнен. [Текущая публикация Kufar о соглашении](https://helpcenter.kufar.by/knowledge_base/item/387541). Автор [kufar_api](https://github.com/Irasstar/kufar_api) прямо указывает, что использует непубличный API. [Kulinych/kufar](https://github.com/Kulinych/kufar) — сторонний проект парсинга. Публичный разрешённый контракт чтения, квоты и разрешение на сохранение объявлений не подтверждены. |
| Realt | `robots.txt` и главная вернули 200, в главной найден Next.js JSON. [Соглашение](https://realt.by/agreement/) описывает MLS для профессиональных участников. Публичные права на автоматизированное чтение с этим проектом не подтверждены. |
| Nochy | `robots.txt` и [главная](https://nochy.by/) вернули 200. Найден JSON-LD в HTML; разрешение на автоматизированное использование полей, лимиты и API не подтверждены. |
| Slivki | `robots.txt` и [главная](https://www.slivki.by/) вернули 200. В первых 512 КиБ HTML не найден JSON-LD. Текст [соглашения](https://www.slivki.by/polzovatelskoe-soglashenie-slivki) в ходе повторной проверки недоступен инструменту просмотра. Автоматический импорт не подтверждён, ручная форма сохраняется. |
| DayRent и Rentatut | У DayRent `robots.txt` вернул 404. [DayRent](https://www.dayrent.by/RU/page/pravila-polzovanija) и [Rentatut](https://www.rentatut.by/docs/terms-conditions) публикуют условия пользовательских сервисов. Разрешённый API извлечения объявлений не подтверждён. |
| Brave | Реализован опциональный [официальный Web Search](https://api-dashboard.search.brave.com/documentation/services/web-search). Ссылки отображаются в одном ответе. [Стандартные условия](https://api-dashboard.search.brave.com/documentation/resources/terms-of-service) ограничивают кеширование и сохранение, поэтому выдача остаётся вне базы. Ключ и подтверждённый тариф отсутствуют. |
| Overpass | [Private.coffee](https://overpass.private.coffee/) явно разрешает программный доступ и просит уведомлять перед высокой нагрузкой. Малый GET по центру Минска вернул HTTP 200 и 2 объекта музеев. FOSSGIS не вернул HTTP-ответ. Расширенные запросы жилья и последующий малый запрос гостиниц завершились таймаутом. Подтверждённость ограничена успешно выполненным узким запросом. |
| GeoNames | Из [BY.zip](https://download.geonames.org/export/dump/BY.zip) подготовлены 151 населённый пункт и 257 объектов, из них 51 гостиница. Лицензия [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Оставлены населённые пункты с населением от 5000 и административные центры первых уровней. Сохранены варианты названий городов и категории объектов, координаты округлены до 5 знаков. SHA-256 исходного архива `3ea11885922c8f7625ccfdcc9155333922aac1e3671ec0a7ac821215ddac4df6`. Это датированный снимок справочных данных. Он не подтверждает актуальность, цены, часы работы или доступность. |

Разрешение в `robots.txt` относится к обходу конкретных страниц. Наличие метаданных или стороннего клиента не подтверждает права на извлечение и хранение коммерческих объявлений. Сторонние проекты только прочитаны.

## Поиск партнёрского API для автоматического конструктора

- У Kufar, Realt, Nochy и Slivki общедоступный документированный API для этого сценария по-прежнему не подтверждён. Правила из предыдущего исследования сохраняются.
- Островок публикует Affiliate API для [поиска по координатам](https://docs-api.ostrovok.ru/docs/affiliate-api/hotel-search/search-by-geo-coordinates/) и [чтения карточки](https://docs-api.ostrovok.ru/docs/affiliate-api/static-content/retrieve-hotel-content/). В [каталоге Минска](https://ostrovok.ru/hotel/belarus/belarus_minsk_vicinity/apartamenty/) есть апартаменты. [Регистрация партнёров](https://ostrovok.ru/affiliate/) и [получение ключей](https://help.b2b.ostrovok.ru/ru/articles/9330513) требуют заявки. Параметры будущего подключения TripForge — `OSTROVOK_KEY_ID`, `OSTROVOK_API_KEY`. Условия показа оценок, сохранения снимков цен и доступ к тарифам из TripForge подлежат проверке с партнёром. HTML-каталог не используется приложением.
- Booking.com документирует [поиск доступных объектов](https://developers.booking.com/demand/docs/accommodations/search-for-available-properties) с партнёрским доступом. [Документация](https://developers.booking.com/demand/docs/migration-guide/v3/migration-faqs) рекомендует не кешировать цены и доступность, поэтому контракт конструктора с сохранением снимка нельзя переносить на этот API без отдельного решения.
- Overpass повторно проверен малым запросом музеев по Минску. Private.coffee вернул ответ, который адаптер не смог прочитать. FOSSGIS вернул HTTP 502. Для одного запуска конструктора жильё и места запрашиваются вместе в пределах 1,5 км по 30 объектов каждого класса. При отказе используется GeoNames.
