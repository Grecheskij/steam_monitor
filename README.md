# Steam Card ROI Monitor

Находит игры и бандлы в Steam, которые окупаются (или почти окупаются) через продажу карточек на торговой площадке.

## Как это работает

1. Собирает игры со скидкой из Steam Store API (с фильтром "есть карточки")
2. Для каждой игры парсит количество карточек с SteamDB
3. Запрашивает средние цены карточек с рынка Steam
4. Считает ROI = (дропы × цена карточки × 0.87) / цена игры × 100%

## Установка и запуск

### Локально

```bash
# Клонируй или скачай папку
cd steam_monitor

# Создай виртуальное окружение
python -m venv venv
source venv/bin/activate   # Linux/Mac
venv\Scripts\activate      # Windows

# Установи зависимости
pip install -r requirements.txt

# Запусти
python app.py
```

Открой http://localhost:5000 в браузере.

---

### Бесплатный хостинг — Railway

1. Зарегистрируйся на https://railway.app
2. Создай новый проект → "Deploy from GitHub repo"
3. Добавь файл `Procfile` в корень:
   ```
   web: python app.py
   ```
4. В `app.py` измени последнюю строку:
   ```python
   app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
   ```
5. Задеплой — Railway даст тебе URL вида `https://xxx.railway.app`

Бесплатный план Railway: 5$/месяц в кредитах (обычно хватает на hobby-проект).

---

### Бесплатный хостинг — Render

1. Зарегистрируйся на https://render.com
2. New → Web Service → подключи GitHub репо
3. Build Command: `pip install -r requirements.txt`
4. Start Command: `python app.py`
5. Бесплатный план "Free" — сервис засыпает после 15 мин неактивности

---

## Структура проекта

```
steam_monitor/
├── app.py            # Flask сервер, API эндпоинты
├── scraper.py        # Сборщик данных Steam API + SteamDB
├── requirements.txt
├── data/
│   └── games_cache.json   # Кэш результатов (создаётся автоматически)
└── templates/
    └── index.html    # Фронтенд
```

## API эндпоинты

| Метод | URL | Описание |
|-------|-----|----------|
| GET | `/` | Главная страница |
| GET | `/api/games` | Список игр (фильтры: type, sort, min_roi) |
| POST | `/api/refresh` | Запустить сбор свежих данных |
| GET | `/api/stats` | Общая статистика |
| GET | `/api/game/<appid>` | Детали конкретной игры |

## Важные замечания

- **Rate limits**: Steam API и SteamDB ограничивают запросы. Первый сбор занимает 1–3 минуты.
- **SteamDB парсинг**: SteamDB не имеет публичного API, данные парсятся через HTTP. Используй разумно.
- **Дропы**: Игрок получает примерно половину набора карточек (округлено вверх).
- **Комиссия Steam**: 13% с каждой продажи карточки учтено в расчёте.
- **Цены**: Все цены в USD.

## Расширение проекта

- Добавить уведомления в Telegram когда появляется игра с ROI > 90%
- Хранить историю цен карточек (SQLite вместо JSON)
- Добавить Humble Bundle / Fanatical через их сайты
- Добавить фильтр по жанрам и тегам
