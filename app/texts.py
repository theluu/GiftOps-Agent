"""Fixed replies that code sends without the model, in the customer's language."""

import re

WAITING = {
    "en": "Your request is with our team for approval. We will reply here as soon as it is decided.",
    "vi": "Yêu cầu của bạn đang chờ nhân viên duyệt. Chúng tôi sẽ trả lời tại đây ngay khi có kết quả.",
    "de": "Ihre Anfrage wird von unserem Team geprüft. Wir antworten Ihnen hier, sobald sie entschieden ist.",
    "fr": "Votre demande est en cours de validation par notre équipe. Nous vous répondrons ici dès la décision.",
    "es": "Nuestro equipo está revisando su solicitud. Le responderemos aquí en cuanto haya una decisión.",
}
FALLBACK = {
    "en": "I want to get this right, so I have passed your message to a colleague. They will reply by email.",
    "vi": "Để trả lời chính xác, tôi đã chuyển tin nhắn của bạn cho đồng nghiệp. Họ sẽ trả lời qua email.",
    "de": "Damit wir Ihnen richtig helfen, habe ich Ihre Nachricht weitergeleitet. Ein Kollege antwortet Ihnen per E-Mail.",
    "fr": "Pour bien vous aider, j'ai transmis votre message à un collègue. Il vous répondra par e-mail.",
    "es": "Para ayudarle bien, he pasado su mensaje a un compañero. Le responderá por correo electrónico.",
}


def say(texts: dict[str, str], language: str | None, message: str = "") -> str:
    if language is None and re.search(r"[ăđơưĂĐƠƯạ-ỹẠ-Ỹ]", message):
        language = "vi"
    return texts.get(language or "en", texts["en"])
