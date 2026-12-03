from __future__ import annotations
from pydantic import BaseModel, Field
from fastapi import APIRouter, HTTPException
from app.db import connect, db
from app.services.remap import cancel_erase, cancel_pin, list_cancels, list_erase, run_erase

router = APIRouter()


class EraseIn(BaseModel):
    job_id: int = Field(ge=1)


@router.get("/擦除")
def erase_list():
    with db() as conn:
        return list_erase(conn)


@router.post("/擦除/执行")
def erase_run(body: EraseIn):
    with db() as conn:
        return run_erase(conn, body.job_id)


@router.post("/擦除/取消")
def erase_cancel(body: EraseIn):
    # 取消记必须落库：失败回执也要可读（进程重开后仍可核），
    # 所以这里自行掌控事务，HTTPException 时提交已写入的取消记而非回滚。
    conn = connect()
    try:
        result = cancel_erase(conn, body.job_id)
        conn.commit()
        return result
    except HTTPException:
        conn.commit()
        raise
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@router.get("/擦除/取消记")
def erase_cancels():
    with db() as conn:
        return list_cancels(conn)


@router.get("/擦除/取消对拍")
def erase_cancel_pin(job_id: int | None = None):
    # 同一请求内抓擦除队与盘面同号，禁止隔屏靠记忆。
    with db() as conn:
        return cancel_pin(conn, job_id)
