from aiogram import Bot

from core import BookingSession, Settings


class OperatorNotifier:
    def __init__(self, bot: Bot, settings: Settings) -> None:
        self._bot = bot
        self._settings = settings

    async def send_booking(self, session: BookingSession) -> None:
        request = session.request
        lines = [
            "Новая заявка на запись",
            "",
            f"Имя: {request.name}",
            f"Телефон: {request.phone}",
            f"Услуга: {request.service}",
            f"Желаемая дата: {request.preferred_date}",
            f"Желаемое время: {request.preferred_time}",
            f"Комментарий: {request.comment}",
            "Источник: Telegram",
            "Статус: новая заявка",
        ]
        if session.telegram_username:
            lines.extend(["", f"Telegram: @{session.telegram_username} (id: {session.user_id})"])
        else:
            lines.extend(["", f"Telegram user id: {session.user_id}"])
        await self._bot.send_message(self._settings.operator_chat_id, "\n".join(lines))
