"""Excerpt from services/gateway/main.py (my additions to the course base).
Server-side conversation store: repository pattern with no-op, in-memory and
DynamoDB implementations (fails open), plus history trimming.
"""
import asyncio
import time
from typing import List, Optional

class ConversationRepository:
    enabled = True

    async def load(self, conversation_id: str) -> Optional[dict]:
        """Return {"user_id": str, "messages": [{"role", "content"}, ...]} or None."""
        raise NotImplementedError

    async def save(self, conversation_id: str, user_id: str, messages: List[dict]) -> None:
        raise NotImplementedError


class NoopConversationRepository(ConversationRepository):
    enabled = False

    async def load(self, conversation_id):
        return None

    async def save(self, conversation_id, user_id, messages):
        return None


class InMemoryConversationRepository(ConversationRepository):
    """For local testing only: lost on restart, not shared between tasks."""

    def __init__(self):
        self.items = {}

    async def load(self, conversation_id):
        item = self.items.get(conversation_id)
        return json.loads(json.dumps(item)) if item else None

    async def save(self, conversation_id, user_id, messages):
        self.items[conversation_id] = {"user_id": user_id, "messages": list(messages)}


class DynamoConversationRepository(ConversationRepository):
    """One item per conversation: PK conversation_id, the message list stored as
    a JSON string (so no float/Decimal trouble), and a TTL attribute so old
    conversations delete themselves."""

    def __init__(self, table_name: str, ttl_days: int):
        import boto3  # imported here so a local run without boto3 still works
        from botocore.config import Config

        cfg = Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 2})
        self.table = boto3.resource("dynamodb", config=cfg).Table(table_name)
        self.ttl_s = ttl_days * 86400

    async def load(self, conversation_id):
        def _get():
            return self.table.get_item(Key={"conversation_id": conversation_id}).get("Item")

        item = await asyncio.to_thread(_get)
        if not item:
            return None
        return {"user_id": item["user_id"], "messages": json.loads(item["messages"])}

    async def save(self, conversation_id, user_id, messages):
        now = int(time.time())
        item = {
            "conversation_id": conversation_id,
            "user_id": user_id,
            "messages": json.dumps(messages),
            "updated_at": now,
            "expires_at": now + self.ttl_s,
        }

        def _put():
            self.table.put_item(Item=item)

        await asyncio.to_thread(_put)


def make_conversation_repo(mode: str) -> ConversationRepository:
    if mode == "off":
        return NoopConversationRepository()
    if mode == "memory":
        return InMemoryConversationRepository()
    if mode == "dynamodb":
        if not CONVERSATION_TABLE:
            raise ValueError("CONVERSATION_STORE=dynamodb needs CONVERSATION_TABLE")
        return DynamoConversationRepository(CONVERSATION_TABLE, CONVERSATION_TTL_DAYS)
    raise ValueError("Unknown CONVERSATION_STORE: {}".format(mode))


def trim_history(messages: List[dict]) -> List[dict]:
    """Keep the newest messages that fit the per-slot context budget, and make
    sure the history starts with a user turn."""
    msgs = list(messages[-HISTORY_MAX_MESSAGES:])
    while len(msgs) > 1 and sum(len(m["content"]) for m in msgs) > HISTORY_MAX_CHARS:
        msgs = msgs[1:]
    while msgs and msgs[0]["role"] != "user":
        msgs = msgs[1:]
    return msgs


# ----------------------------------------------------------------------------
# Strategy: safety filtering
