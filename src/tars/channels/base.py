from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class InboundMessage:
    channel: str
    sender_id: str
    text: str
    attachments: list[str]


@dataclass
class OutboundMessage:
    text: str
    reply_to: str | None = None


class ChannelAdapter(ABC):
    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def send(self, chat_id: str, message: OutboundMessage) -> None: ...
