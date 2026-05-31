# incoming_lids

Telegram-бот для записи клиентов на консультацию или процедуру.

Бот:

- общается с клиентом в чате;
- собирает обязательные поля по одному или извлекает их из свободного текста через LLM;
- показывает резюме и запрашивает подтверждение;
- проверяет согласие на обработку персональных данных;
- отправляет заявку в Telegram-чат администраторов.

## Что собирает ассистент

- имя клиента;
- телефон;
- услуга / процедура;
- желаемая дата;
- желаемое время;
- комментарий;
- согласие на обработку персональных данных.

## Структура проекта

```text
incoming_lids/
├── bot/
│   ├── handlers/
│   │   ├── __init__.py
│   │   └── booking.py
│   ├── utils/
│   │   ├── __init__.py
│   │   └── formatter.py
│   ├── __init__.py
│   └── main.py
├── core/
│   ├── __init__.py
│   ├── config.py
│   ├── logging.py
│   └── schemas.py
├── services/
│   ├── assistant/
│   │   ├── __init__.py
│   │   ├── openai_booking_assistant.py
│   │   └── prompts.py
│   ├── storage/
│   │   ├── __init__.py
│   │   └── session_repository.py
│   ├── telegram/
│   │   ├── __init__.py
│   │   └── operator_notifier.py
│   ├── __init__.py
│   └── workflow.py
├── .env.example
├── .gitignore
├── main.py
└── requirements.txt
```

## Как работает

1. Клиент пишет боту (`/start` или свободный текст).
2. Бот сохраняет сессию в памяти.
3. `OpenAIBookingAssistant` получает текущую заявку, историю и новое сообщение.
4. Модель возвращает JSON: ответ клиенту, извлечённые поля, признак готовности.
5. Когда все поля и согласие собраны, бот показывает резюме и спрашивает подтверждение.
6. После «да» заявка уходит в чат администраторов.
7. Клиент может исправить конкретное поле перед отправкой.

## Переменные окружения

```env
TELEGRAM_BOT_TOKEN=your_telegram_bot_token
OPERATOR_CHAT_ID=-1001234567890
OPENAI_API_KEY=your_openai_api_key
OPENAI_MODEL=gpt-4.1-mini
OPENAI_BASE_URL=https://api.openai.com/v1
LOG_LEVEL=INFO
```

## Запуск

```powershell
cd incoming_lids
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
Copy-Item .env.example .env
# заполните .env
python main.py
```

## Команды бота

- `/start` — начать запись заново
- `/reset` — сбросить текущий диалог

## Важно

- Сессии хранятся в памяти процесса. После перезапуска бота история сбрасывается.
- Телефон валидируется: минимум 10 цифр, поддерживаются форматы `+7`, `8` и международные номера.
- Без согласия на обработку персональных данных заявка не отправляется.
- Для прода лучше добавить постоянное хранилище, retry/backoff и аудит сообщений.
