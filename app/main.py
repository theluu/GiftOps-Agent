import logging
import secrets
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import db, judge, rag, seed, shop
from .config import ROOT, settings
from .harness import memory
from .llm import NoKey
from .service import Busy, Conflict, Service

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
service = Service()


@asynccontextmanager
async def lifespan(_: FastAPI):
    async with db.pool:
        await db.migrate()
        if not await db.one("SELECT 1 AS x FROM shop.orders LIMIT 1"):
            await seed.seed()
        logging.getLogger("giftops").info("Knowledge base: %s", await rag.ingest(service.llm))
        await service.start()
        yield
        if service.llm.langfuse:
            service.llm.langfuse.flush()


app = FastAPI(title="GiftOps Agent", lifespan=lifespan)


def _error(status: int, text: str):
    async def handler(_: Request, e: Exception):
        return JSONResponse({"detail": text or str(e)}, status)
    return handler


app.add_exception_handler(NoKey, _error(503, ""))
app.add_exception_handler(Busy, _error(409, "Đang xử lý tin nhắn trước"))
app.add_exception_handler(Conflict, _error(409, "Yêu cầu này đã được xử lý"))
app.add_exception_handler(KeyError, _error(404, "Không tìm thấy"))
app.add_exception_handler(shop.ShopRule, _error(404, ""))
app.add_exception_handler(shop.ShopDown, _error(503, ""))


def staff_only(x_staff_key: Annotated[str, Header()] = ""):
    if not secrets.compare_digest(x_staff_key.encode(), settings.staff_key.get_secret_value().encode()):
        raise HTTPException(401, "Sai mã nhân viên")


staff = APIRouter(prefix="/api/staff", dependencies=[Depends(staff_only)])


class SessionIn(BaseModel):
    order_id: str = Field(max_length=12)
    email: str = Field(max_length=200)


class ChatIn(BaseModel):
    thread_id: str = Field(max_length=64)
    message: str = Field(min_length=1, max_length=2000)


class DecisionIn(BaseModel):
    approve: bool
    by: str = Field(min_length=1, max_length=60)
    note: str = Field("", max_length=300)


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(ROOT / "app" / "static" / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/health")
async def health():
    await db.one("SELECT 1 AS x")
    return {"ok": True, "shop": settings.shop_backend, "openai_key": bool(settings.openai_api_key.get_secret_value()), "langfuse": bool(service.llm.langfuse),
            "judge": [judge.model_of(p) for p in service.llm.judges()]}


@app.post("/api/sessions")
async def open_session(body: SessionIn):
    return {"thread_id": await service.open_thread(body.order_id, body.email)}


@app.post("/api/chat")
async def chat(body: ChatIn):
    r = await service.chat(body.thread_id, body.message)
    return r | {"approval": None}  # Internal details stay with the staff.


@app.get("/api/threads/{thread_id}")
async def thread(thread_id: str):
    return await service.transcript(thread_id)


@app.get("/api/threads/{thread_id}/order")
async def thread_order(thread_id: str):
    return await service.order_view(thread_id)


@staff.get("/approvals")
async def approvals():
    return await db.rows(
        "SELECT a.*, (SELECT question FROM agent.turns t WHERE t.thread_id=a.thread_id AND question IS NOT NULL ORDER BY id DESC LIMIT 1) AS message"
        " FROM agent.approvals a ORDER BY status='pending' DESC, created_at DESC LIMIT 50")


@staff.post("/approvals/{approval_id}")
async def decide(approval_id: str, body: DecisionIn):
    return await service.decide(approval_id, body.approve, body.by, body.note)


@staff.get("/handoffs")
async def handoffs():
    return await db.rows("SELECT h.*, t.order_id, t.email FROM agent.handoffs h JOIN agent.threads t ON t.id=h.thread_id"
                         " ORDER BY h.id DESC LIMIT 50")


@staff.get("/traces")
async def traces():
    return await service.traces()


@staff.get("/risk")
async def risk():
    return await service.risk()


@staff.get("/preflight")
async def preflight_report():
    return await service.preflight_report()


@staff.post("/preflight")
async def preflight_run():
    return await service.run_preflight()


@staff.get("/metrics")
async def metrics():
    return await service.metrics()


@staff.delete("/memory/{email}")
async def forget(email: str):
    await memory.forget(email)
    return {"ok": True}


app.include_router(staff)
