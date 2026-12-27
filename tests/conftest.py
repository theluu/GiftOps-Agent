import pytest
import pytest_asyncio

from evals import sandbox

MCP = sandbox.start("giftops_test", 8092)

from app import db, rag, seed  # noqa: E402
from app.llm import LLM, NoKey  # noqa: E402
from app.service import Service  # noqa: E402


def pytest_unconfigure():
    MCP.terminate()


class ScriptedLLM(LLM):
    """Plays back replies per purpose. Everything around the model is the real code."""

    langfuse = None

    def __init__(self):
        self.script: dict[str, list] = {}
        self.sent: list = []

    async def _invoke(self, tier, messages, tools, schema, config):
        purpose = config["run_name"]
        self.sent.append((purpose, tier, messages, tools))
        if purpose == "route" and not self.script.get("route"):
            reply = schema(intent="other", complexity="complex", language="en")
        else:
            reply = self.script[purpose].pop(0)
        from langchain_core.messages import AIMessage

        usage = {"input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100, "input_token_details": {"cache_read": 400}}
        if schema:
            return {"raw": AIMessage("", usage_metadata=usage), "parsed": reply}
        return reply.model_copy(update={"usage_metadata": usage})

    def judges(self):
        return ["anthropic"] if "judge" in self.script else []

    async def _judge(self, provider, user):
        self.sent.append(("judge", provider, user, None))
        reply = self.script["judge"].pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply, (1000, 0, 50)

    async def embed(self, texts):
        raise NoKey


@pytest_asyncio.fixture(scope="session", autouse=True)
async def database():
    async with db.pool:
        await db.migrate()
        await rag.ingest(ScriptedLLM())
        yield


@pytest_asyncio.fixture
async def svc():
    await seed.seed()
    await db.rows("TRUNCATE agent.approvals, agent.turns, agent.llm_calls, agent.handoffs, agent.memories")
    s = Service(ScriptedLLM())
    await s.start()
    return s


@pytest.fixture
def llm(svc):
    return svc.llm
