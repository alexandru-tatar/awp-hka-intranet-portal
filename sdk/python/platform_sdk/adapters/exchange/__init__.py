from dataclasses import dataclass
from datetime import datetime

from ...errors import AdapterError
from ..transport import CONTRACT_VIOLATION, Transport


@dataclass(frozen=True)
class Mail:
    sender: str
    subject: str
    received: datetime


class ExchangeClient:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    async def inbox(self) -> list[Mail]:
        try:
            data = await self._transport.get("/exchange/mail/inbox", {"limit": "20"})
            items = data["items"]
            if not isinstance(items, list):
                raise ValueError
            messages = []
            for item in items:
                sender, subject = item["from"], item["subject"]
                received = datetime.fromisoformat(item["received"])
                if not isinstance(sender, str) or not isinstance(subject, str) or received.tzinfo is None:
                    raise ValueError
                messages.append(Mail(sender, subject, received))
            return messages
        except (ValueError, KeyError, TypeError):
            raise AdapterError(502, CONTRACT_VIOLATION, "") from None
