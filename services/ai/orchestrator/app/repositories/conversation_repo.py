import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation, Message


class ConversationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        tenant_id: uuid.UUID,
        user_id: str,
        title: str | None = None,
        workspace_id: uuid.UUID | None = None,
    ) -> Conversation:
        conversation = Conversation(tenant_id=tenant_id, user_id=user_id, title=title, workspace_id=workspace_id)
        self.session.add(conversation)
        await self.session.flush()
        return conversation

    async def get(self, conversation_id: uuid.UUID) -> Conversation | None:
        return await self.session.get(Conversation, conversation_id)

    async def add_message(
        self,
        conversation_id: uuid.UUID,
        role: str,
        content: dict,
        reasoning_trace: list | None = None,
        tool_calls: list | None = None,
        execution_trace: dict | None = None,
    ) -> Message:
        message = Message(
            conversation_id=conversation_id,
            role=role,
            content=content,
            reasoning_trace=reasoning_trace,
            tool_calls=tool_calls,
            execution_trace=execution_trace,
        )
        self.session.add(message)
        await self.session.flush()
        return message

    async def list_messages(self, conversation_id: uuid.UUID, limit: int = 200) -> list[Message]:
        stmt = (
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at)
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
