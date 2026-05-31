from core import BookingRequest


def format_booking_summary(request: BookingRequest) -> str:
    """Резюме заявки для показа клиенту перед подтверждением."""
    lines = [
        "Проверьте данные записи:",
        "",
        f"Имя: {request.name or '-'}",
        f"Телефон: {request.phone or '-'}",
        f"Услуга: {request.service or '-'}",
        f"Дата: {request.preferred_date or '-'}",
        f"Время: {request.preferred_time or '-'}",
        f"Комментарий: {request.comment if request.comment is not None else '-'}",
    ]
    return "\n".join(lines)
