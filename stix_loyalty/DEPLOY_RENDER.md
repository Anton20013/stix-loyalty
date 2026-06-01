# Деплой Stix Loyalty на Render

## Что выбрать на Render

- Тип сервиса: Web Service
- Root Directory: `stix_loyalty`
- Build Command: `pip install -r requirements.txt`
- Start Command: `python app.py`
- Instance Type: Free

## Переменные окружения

```text
HOST=0.0.0.0
STIX_DB=/tmp/stix_loyalty.sqlite3
```

`STIX_DB` хранит демонстрационную SQLite-базу во временной папке Render. Для защиты этого достаточно, но после перезапуска бесплатного сервиса данные могут сброситься.

## Адреса после деплоя

Если Render выдаст адрес вида:

```text
https://stix-loyalty.onrender.com
```

то используются страницы:

- Панель сотрудников: `https://stix-loyalty.onrender.com/`
- Регистрация гостя: `https://stix-loyalty.onrender.com/guest`
- QR для комиссии: `https://stix-loyalty.onrender.com/guest-qr`

На защите откройте `/guest-qr` на ноутбуке или проекторе. Комиссия сканирует QR-код телефоном и попадает на регистрацию гостя.

## Демо-доступы

```text
admin / admin123
director / director123
owner / owner123
```

Перед реальным использованием пароли нужно заменить.
