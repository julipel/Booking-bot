import asyncio
import json
import logging
import re

import httpx

from core import AssistantTurn, BookingRequest, Settings, is_valid_phone
from core.schemas import DialogueMessage
from services.assistant.prompts import ASSISTANT_RESPONSE_SCHEMA, BOOKING_ASSISTANT_PROMPT

logger = logging.getLogger(__name__)

RETRYABLE_STATUS_CODES = {408, 409, 429, 500, 502, 503, 504}

GREETING = (
    "Здравствуйте! Я помогу записать вас на консультацию или процедуру. "
    "Можете написать всё одним сообщением или отвечать на вопросы по очереди."
)


class OpenAIBookingAssistant:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = httpx.AsyncClient(
            base_url=settings.openai_base_url,
            timeout=httpx.Timeout(45.0, connect=12.0),
            headers={
                "Authorization": f"Bearer {settings.openai_api_key}",
                "Content-Type": "application/json",
            },
        )

    async def generate_turn(
        self,
        current_request: BookingRequest,
        user_message: str,
        is_new_session: bool,
        conversation_history: list[DialogueMessage],
        last_assistant_message: str | None,
        telegram_first_name: str | None,
        edit_field: str | None = None,
    ) -> AssistantTurn:
        payload = {
            "model": self._settings.openai_model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": BOOKING_ASSISTANT_PROMPT},
                {
                    "role": "user",
                    "content": self._build_user_prompt(
                        current_request=current_request,
                        user_message=user_message,
                        is_new_session=is_new_session,
                        conversation_history=conversation_history,
                        last_assistant_message=last_assistant_message,
                        telegram_first_name=telegram_first_name,
                        edit_field=edit_field,
                    ),
                },
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": ASSISTANT_RESPONSE_SCHEMA,
            },
        }

        try:
            response = await self._post_with_retries(payload)
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            return AssistantTurn.model_validate(json.loads(content))
        except Exception:
            logger.exception("Falling back to local booking turn generation")
            return self._build_fallback_turn(
                current_request=current_request,
                user_message=user_message,
                is_new_session=is_new_session,
                conversation_history=conversation_history,
                last_assistant_message=last_assistant_message,
                telegram_first_name=telegram_first_name,
                edit_field=edit_field,
            )

    async def close(self) -> None:
        await self._client.aclose()

    async def _post_with_retries(self, payload: dict) -> httpx.Response:
        last_error: Exception | None = None

        for attempt in range(1, 4):
            try:
                response = await self._client.post("/chat/completions", json=payload)
                if response.status_code in RETRYABLE_STATUS_CODES:
                    response.raise_for_status()
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                last_error = exc
                status_code = exc.response.status_code
                if status_code not in RETRYABLE_STATUS_CODES or attempt == 3:
                    raise
            except httpx.RequestError as exc:
                last_error = exc
                if attempt == 3:
                    break

            await asyncio.sleep(0.75 * attempt)

        assert last_error is not None
        raise last_error

    @staticmethod
    def _build_user_prompt(
        current_request: BookingRequest,
        user_message: str,
        is_new_session: bool,
        conversation_history: list[DialogueMessage],
        last_assistant_message: str | None,
        telegram_first_name: str | None,
        edit_field: str | None,
    ) -> str:
        request_json = json.dumps(current_request.model_dump(), ensure_ascii=False, indent=2)
        history_json = json.dumps(
            [message.model_dump() for message in conversation_history],
            ensure_ascii=False,
            indent=2,
        )
        first_name = telegram_first_name or "null"
        last_bot_message = last_assistant_message or "null"
        editing = edit_field or "null"

        return (
            f"is_new_session: {str(is_new_session).lower()}\n"
            f"telegram_first_name: {first_name}\n"
            f"edit_field: {editing}\n"
            f"current_request:\n{request_json}\n\n"
            f"conversation_history:\n{history_json}\n\n"
            f"last_assistant_message:\n{last_bot_message}\n\n"
            f"latest_user_message:\n{user_message}"
        )

    def _build_fallback_turn(
        self,
        current_request: BookingRequest,
        user_message: str,
        is_new_session: bool,
        conversation_history: list[DialogueMessage],
        last_assistant_message: str | None,
        telegram_first_name: str | None,
        edit_field: str | None,
    ) -> AssistantTurn:
        message = self._normalize_text(user_message)
        message_lower = message.lower()
        extracted = BookingRequest()
        requested_field = edit_field or self._detect_requested_field(last_assistant_message)

        if self._is_repeat_question_request(message_lower):
            repeated_question = last_assistant_message or "Пока мы не дошли до следующего вопроса."
            return AssistantTurn(
                reply=f"Последний мой вопрос был таким: {repeated_question}",
                extracted_request=extracted,
                ready_to_submit=False,
            )

        if requested_field == "consent":
            consent = self._extract_consent(message_lower)
            if consent is not None:
                extracted.personal_data_consent = consent

        if not current_request.name and self._looks_like_name(message):
            extracted.name = message

        if not current_request.phone:
            phone = self._extract_phone(message)
            if phone:
                extracted.phone = phone

        if requested_field == "name" and not extracted.name and self._looks_like_name(message):
            extracted.name = message
        elif requested_field == "phone" and not extracted.phone:
            extracted.phone = self._extract_phone(message)
        elif requested_field == "service":
            extracted.service = message
        elif requested_field == "preferred_date":
            extracted.preferred_date = message
        elif requested_field == "preferred_time":
            extracted.preferred_time = message
        elif requested_field == "comment":
            extracted.comment = message if message else "нет"

        if not extracted.service and not current_request.service and self._looks_like_service(message_lower):
            extracted.service = message

        if not extracted.preferred_date and not current_request.preferred_date and self._looks_like_date(message_lower):
            extracted.preferred_date = message

        if not extracted.preferred_time and not current_request.preferred_time and self._looks_like_time(message_lower):
            extracted.preferred_time = message

        if (
            not extracted.comment
            and current_request.comment is None
            and requested_field == "comment"
        ):
            extracted.comment = message if message else "нет"

        merged_request = current_request.model_copy(deep=True)
        merged_request.merge(extracted)

        reply = self._build_fallback_reply(
            merged_request=merged_request,
            extracted=extracted,
            is_new_session=is_new_session,
            conversation_history=conversation_history,
            telegram_first_name=telegram_first_name,
        )

        return AssistantTurn(
            reply=reply,
            extracted_request=extracted,
            ready_to_submit=merged_request.is_complete(),
        )

    def _build_fallback_reply(
        self,
        merged_request: BookingRequest,
        extracted: BookingRequest,
        is_new_session: bool,
        conversation_history: list[DialogueMessage],
        telegram_first_name: str | None,
    ) -> str:
        if not conversation_history and is_new_session and not extracted.name and not merged_request.name:
            return GREETING

        if not merged_request.name:
            return "Подскажите, как к вам обращаться?"

        if not merged_request.phone or not is_valid_phone(merged_request.phone):
            return "Оставьте, пожалуйста, номер телефона для связи."

        if not merged_request.service:
            return "На какую консультацию или процедуру хотите записаться?"

        if not merged_request.preferred_date:
            return "На какую дату вам удобно записаться?"

        if not merged_request.preferred_time:
            return "В какое время вам удобно?"

        if merged_request.comment is None:
            return "Есть ли комментарий или пожелания к записи? Если нет — напишите «нет»."

        if not merged_request.personal_data_consent:
            return (
                "Для оформления записи нужно ваше согласие на обработку персональных данных. "
                "Вы согласны?"
            )

        return "Спасибо! Проверяю, всё ли собрано для записи."

    @staticmethod
    def _normalize_text(value: str) -> str:
        return " ".join(value.split()).strip()

    @staticmethod
    def _is_repeat_question_request(message_lower: str) -> bool:
        triggers = [
            "какой был прошлый вопрос",
            "какой был предыдущий вопрос",
            "повтори вопрос",
            "повтори последний вопрос",
            "что ты спрашивал",
            "что вы спрашивали",
        ]
        return any(trigger in message_lower for trigger in triggers)

    @staticmethod
    def _detect_requested_field(last_assistant_message: str | None) -> str | None:
        if not last_assistant_message:
            return None

        message = last_assistant_message.lower()
        if any(phrase in message for phrase in ["как вас зовут", "как к вам обращаться", "полное имя"]):
            return "name"
        if any(phrase in message for phrase in ["телефон", "номер для связи", "номер телефона"]):
            return "phone"
        if any(phrase in message for phrase in ["услуг", "процедур", "консультац", "запис"]):
            return "service"
        if any(phrase in message for phrase in ["дата", "какой день", "на какую дату"]):
            return "preferred_date"
        if any(phrase in message for phrase in ["время", "во сколько", "какое время"]):
            return "preferred_time"
        if any(phrase in message for phrase in ["комментар", "пожелан", "дополнительн"]):
            return "comment"
        if any(phrase in message for phrase in ["соглас", "персональн", "обработк"]):
            return "consent"
        return None

    @staticmethod
    def _looks_like_name(message: str) -> bool:
        lowered = message.lower()
        blockers = [
            "запис",
            "консультац",
            "процедур",
            "телефон",
            "номер",
            "дата",
            "время",
            "соглас",
            "нет",
            "да",
        ]
        if any(blocker in lowered for blocker in blockers):
            return False
        if any(char.isdigit() for char in message):
            return False
        words = [word for word in re.split(r"\s+", message) if word]
        return 1 <= len(words) <= 3

    @staticmethod
    def _extract_phone(message: str) -> str | None:
        if message.startswith("@"):
            return None

        compact = re.sub(r"[^\d+]", "", message)
        digits = re.sub(r"\D", "", compact)
        if len(digits) >= 10:
            return compact
        return None

    @staticmethod
    def _looks_like_service(message_lower: str) -> bool:
        tokens = [
            "консультац",
            "процедур",
            "массаж",
            "осмотр",
            "диагност",
            "чистк",
            "анализ",
            "приём",
            "прием",
        ]
        return any(token in message_lower for token in tokens)

    @staticmethod
    def _looks_like_date(message_lower: str) -> bool:
        tokens = [
            "понедельник",
            "вторник",
            "среда",
            "четверг",
            "пятниц",
            "суббот",
            "воскрес",
            "завтра",
            "послезавтра",
            "сегодня",
            "январ",
            "феврал",
            "март",
            "апрел",
            "мая",
            "июн",
            "июл",
            "август",
            "сентябр",
            "октябр",
            "ноябр",
            "декабр",
            ".",
            "/",
            "числ",
        ]
        return any(token in message_lower for token in tokens) or bool(re.search(r"\d{1,2}[./]\d{1,2}", message_lower))

    @staticmethod
    def _looks_like_time(message_lower: str) -> bool:
        tokens = [":", "утра", "дня", "вечера", "час", "утром", "днём", "днем", "вечером"]
        return any(token in message_lower for token in tokens) or bool(re.search(r"\d{1,2}:\d{2}", message_lower))

    @staticmethod
    def _extract_consent(message_lower: str) -> bool | None:
        negative = [
            "не соглас",
            "не даю",
            "отказыва",
            "нет соглас",
        ]
        if any(phrase in message_lower for phrase in negative):
            return False
        if message_lower.strip() in {"нет", "no"}:
            return False

        positive = ["да", "согласен", "согласна", "согласны", "разрешаю", "подтверждаю", "ok", "ок", "+"]
        if any(token in message_lower for token in positive):
            return True
        return None
