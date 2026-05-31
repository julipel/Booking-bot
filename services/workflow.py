import logging

from core import BookingSession, is_valid_phone
from bot.utils.formatter import format_booking_summary
from services.assistant import OpenAIBookingAssistant
from services.telegram import OperatorNotifier

logger = logging.getLogger(__name__)

FINAL_CLIENT_MESSAGE = (
    "Спасибо! Ваша заявка на запись отправлена администратору. "
    "Мы свяжемся с вами для подтверждения."
)

CONSENT_REQUIRED_MESSAGE = (
    "Без согласия на обработку персональных данных мы не можем оформить запись. "
    "Если передумаете — напишите «да», и мы продолжим."
)

INVALID_PHONE_MESSAGE = (
    "Указан некорректный номер телефона. "
    "Пожалуйста, отправьте номер в формате +7XXXXXXXXXX или 8XXXXXXXXXX."
)

CONFIRMATION_PROMPT = "Всё верно? Отправить заявку администратору?"

EDIT_FIELD_PROMPTS = {
    "name": "Как вас зовут?",
    "phone": "Укажите, пожалуйста, новый номер телефона.",
    "service": "На какую услугу или процедуру хотите записаться?",
    "preferred_date": "На какую дату вам удобно?",
    "preferred_time": "В какое время вам удобно?",
    "comment": "Напишите комментарий или «нет», если пожеланий нет.",
}

FIELD_ALIASES: dict[str, list[str]] = {
    "name": ["имя", "фio", "фио", "зовут"],
    "phone": ["телефон", "номер", "тел"],
    "service": ["услуг", "процедур", "консультац"],
    "preferred_date": ["дата", "день", "число"],
    "preferred_time": ["время", "час"],
    "comment": ["комментар", "пожелан"],
}


class BookingWorkflowService:
    def __init__(
        self,
        assistant: OpenAIBookingAssistant,
        notifier: OperatorNotifier,
    ) -> None:
        self._assistant = assistant
        self._notifier = notifier

    async def process_message(self, session: BookingSession, message_text: str) -> str:
        if session.submitted:
            session.reset()

        # Этап подтверждения: клиент видел резюме и отвечает да/нет или правит поле
        if session.confirmation_pending:
            return await self._handle_confirmation(session, message_text)

        history_before_turn = session.recent_history()
        is_new_session = not history_before_turn and not session.started

        turn = await self._assistant.generate_turn(
            current_request=session.request,
            user_message=message_text,
            is_new_session=is_new_session,
            conversation_history=history_before_turn,
            last_assistant_message=session.last_assistant_message,
            telegram_first_name=session.telegram_first_name,
            edit_field=session.edit_field,
        )

        session.add_user_message(message_text)
        session.request.merge(turn.extracted_request)
        session.started = True

        # Режим исправления конкретного поля
        if session.edit_field:
            self._apply_edit_field(session, message_text)
            session.edit_field = None

        # Отказ от согласия на обработку ПД — заявку не отправляем
        if (
            self._is_consent_context(session)
            and self._is_consent_refusal(message_text)
            and not session.request.personal_data_consent
        ):
            reply = CONSENT_REQUIRED_MESSAGE
            session.add_assistant_message(reply)
            return reply

        # Невалидный телефон — просим исправить
        if session.request.phone and not is_valid_phone(session.request.phone):
            reply = INVALID_PHONE_MESSAGE
            session.add_assistant_message(reply)
            return reply

        # Все поля собраны — показываем резюме и запрашиваем подтверждение
        if session.request.is_complete():
            return self._enter_confirmation(session)

        session.add_assistant_message(turn.reply)
        return turn.reply

    async def _handle_confirmation(self, session: BookingSession, message_text: str) -> str:
        session.add_user_message(message_text)
        message_lower = message_text.lower().strip()

        if self._is_confirm_yes(message_lower):
            if not session.request.personal_data_consent:
                reply = CONSENT_REQUIRED_MESSAGE
                session.confirmation_pending = False
                session.add_assistant_message(reply)
                return reply

            if not is_valid_phone(session.request.phone):
                session.confirmation_pending = False
                reply = INVALID_PHONE_MESSAGE
                session.add_assistant_message(reply)
                return reply

            await self._notifier.send_booking(session)
            session.submitted = True
            session.confirmation_pending = False
            session.add_assistant_message(FINAL_CLIENT_MESSAGE)
            logger.info("Booking request submitted for user_id=%s", session.user_id)
            return FINAL_CLIENT_MESSAGE

        edit_field = self._detect_edit_field(message_lower)
        if edit_field or self._is_confirm_no(message_lower) or self._is_edit_request(message_lower):
            if edit_field:
                self._clear_field(session, edit_field)
                session.confirmation_pending = False
                session.edit_field = edit_field
                reply = EDIT_FIELD_PROMPTS[edit_field]
                session.add_assistant_message(reply)
                return reply

            reply = (
                "Что именно нужно исправить? "
                "Напишите: имя, телефон, услуга, дата, время или комментарий."
            )
            session.add_assistant_message(reply)
            return reply

        # Клиент мог сразу прислать новое значение поля
        turn = await self._assistant.generate_turn(
            current_request=session.request,
            user_message=message_text,
            is_new_session=False,
            conversation_history=session.recent_history(limit=8),
            last_assistant_message=session.last_assistant_message,
            telegram_first_name=session.telegram_first_name,
        )
        session.request.merge(turn.extracted_request)

        if session.request.is_complete():
            return self._enter_confirmation(session)

        session.confirmation_pending = False
        session.add_assistant_message(turn.reply)
        return turn.reply

    def _enter_confirmation(self, session: BookingSession) -> str:
        summary = format_booking_summary(session.request)
        reply = f"{summary}\n\n{CONFIRMATION_PROMPT}"
        session.confirmation_pending = True
        session.add_assistant_message(reply)
        return reply

    def _apply_edit_field(self, session: BookingSession, message_text: str) -> None:
        field = session.edit_field
        if not field or field not in EDIT_FIELD_PROMPTS:
            return

        value = " ".join(message_text.split()).strip()
        if field == "comment" and not value:
            value = "нет"
        if field == "phone":
            if is_valid_phone(value):
                from core.schemas import normalize_phone

                session.request.phone = normalize_phone(value)
            else:
                session.request.phone = value
        elif field == "name":
            session.request.name = value
        elif field == "service":
            session.request.service = value
        elif field == "preferred_date":
            session.request.preferred_date = value
        elif field == "preferred_time":
            session.request.preferred_time = value
        elif field == "comment":
            session.request.comment = value

    @staticmethod
    def _clear_field(session: BookingSession, field: str) -> None:
        if field == "personal_data_consent":
            session.request.personal_data_consent = False
            return
        if field == "comment":
            session.request.comment = None
            return
        setattr(session.request, field, None)

    @staticmethod
    def _detect_edit_field(message_lower: str) -> str | None:
        for field, aliases in FIELD_ALIASES.items():
            if any(alias in message_lower for alias in aliases):
                return field
        return None

    @staticmethod
    def _is_confirm_yes(message_lower: str) -> bool:
        tokens = [
            "да",
            "верно",
            "всё верно",
            "все верно",
            "отправ",
            "подтверж",
            "ok",
            "ок",
            "ага",
            "угу",
        ]
        return any(token in message_lower for token in tokens) and "не " not in message_lower

    @staticmethod
    def _is_confirm_no(message_lower: str) -> bool:
        return message_lower in {"нет", "не", "неа"} or "не верно" in message_lower or "ошиб" in message_lower

    @staticmethod
    def _is_edit_request(message_lower: str) -> bool:
        return any(token in message_lower for token in ["исправ", "измен", "помен", "другой", "другая"])

    @staticmethod
    def _is_consent_context(session: BookingSession) -> bool:
        last = session.last_assistant_message
        if not last:
            return False
        lower = last.lower()
        return any(token in lower for token in ["соглас", "персональн", "обработк"])

    @staticmethod
    def _is_consent_refusal(message_text: str) -> bool:
        message_lower = message_text.lower().strip()
        return message_lower in {"нет", "no"} or "не соглас" in message_lower or "отказыва" in message_lower

    async def close(self) -> None:
        await self._assistant.close()
