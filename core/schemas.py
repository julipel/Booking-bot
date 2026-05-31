import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

MessageRole = Literal["user", "assistant"]

# Минимум 10 цифр; для РФ допускаются форматы +7..., 8..., 7...
_PHONE_DIGITS_RE = re.compile(r"\d")


def normalize_phone(value: str) -> str:
    """Приводит телефон к виду +7XXXXXXXXXX или оставляет международный формат с +."""
    compact = re.sub(r"[^\d+]", "", value.strip())
    digits = re.sub(r"\D", "", compact)
    if len(digits) == 11 and digits[0] in ("7", "8"):
        return f"+7{digits[1:]}"
    if len(digits) == 10:
        return f"+7{digits}"
    if compact.startswith("+") and len(digits) >= 10:
        return f"+{digits}"
    return compact


def is_valid_phone(value: str | None) -> bool:
    if not value:
        return False
    digits = _PHONE_DIGITS_RE.findall(value)
    return len(digits) >= 10


class BookingRequest(BaseModel):
    """Структурированная заявка на запись на консультацию или процедуру."""

    name: str | None = None
    phone: str | None = None
    service: str | None = None
    preferred_date: str | None = None
    preferred_time: str | None = None
    comment: str | None = None
    personal_data_consent: bool = False

    @field_validator("name", "service", "preferred_date", "preferred_time", "comment")
    @classmethod
    def clean_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split()).strip()
        return cleaned or None

    @field_validator("phone")
    @classmethod
    def clean_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split()).strip()
        if not cleaned:
            return None
        if cleaned.startswith("@"):
            return None
        return normalize_phone(cleaned) if is_valid_phone(cleaned) else cleaned

    def merge(self, other: "BookingRequest") -> None:
        for field_name, value in other.model_dump().items():
            if field_name == "personal_data_consent":
                if value is True:
                    self.personal_data_consent = True
                continue
            if value not in (None, ""):
                setattr(self, field_name, value)

    def is_data_complete(self) -> bool:
        """Все поля записи заполнены (кроме согласия на обработку ПД)."""
        return all(
            [
                self.name,
                self.phone and is_valid_phone(self.phone),
                self.service,
                self.preferred_date,
                self.preferred_time,
                self.comment is not None,
            ]
        )

    def is_complete(self) -> bool:
        """Готовность к показу резюме и подтверждению."""
        return self.is_data_complete() and self.personal_data_consent


class DialogueMessage(BaseModel):
    role: MessageRole
    text: str = Field(min_length=1)

    @field_validator("text")
    @classmethod
    def clean_text(cls, value: str) -> str:
        cleaned = " ".join(value.split()).strip()
        if not cleaned:
            raise ValueError("Dialogue message cannot be empty")
        return cleaned


class AssistantTurn(BaseModel):
    reply: str = Field(min_length=1)
    extracted_request: BookingRequest = Field(default_factory=BookingRequest)
    ready_to_submit: bool = False


class BookingSession(BaseModel):
    user_id: int
    chat_id: int
    telegram_username: str | None = None
    telegram_first_name: str | None = None
    started: bool = False
    submitted: bool = False
    request: BookingRequest = Field(default_factory=BookingRequest)
    history: list[DialogueMessage] = Field(default_factory=list)
    # Бизнес-логика записи: резюме показано, ждём подтверждения клиента
    confirmation_pending: bool = False
    # Поле, которое клиент хочет исправить
    edit_field: str | None = None

    def add_user_message(self, text: str) -> None:
        self._append_history("user", text)

    def add_assistant_message(self, text: str) -> None:
        self._append_history("assistant", text)

    def recent_history(self, limit: int = 8) -> list[DialogueMessage]:
        return list(self.history[-limit:])

    @property
    def last_assistant_message(self) -> str | None:
        for message in reversed(self.history):
            if message.role == "assistant":
                return message.text
        return None

    def reset(self) -> None:
        self.started = False
        self.submitted = False
        self.request = BookingRequest()
        self.history = []
        self.confirmation_pending = False
        self.edit_field = None

    def _append_history(self, role: MessageRole, text: str) -> None:
        self.history.append(DialogueMessage(role=role, text=text))
        if len(self.history) > 20:
            self.history = self.history[-20:]
