# База данных

Локальный backend настроен на SQLite, файл `db.sqlite3`. Встроенные миграции Django описывают таблицы административного интерфейса, авторизации, разрешений и сессий.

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

Промежуточные таблицы групп и разрешений создаёт Django. Модели поездок появятся на этапе 3.
