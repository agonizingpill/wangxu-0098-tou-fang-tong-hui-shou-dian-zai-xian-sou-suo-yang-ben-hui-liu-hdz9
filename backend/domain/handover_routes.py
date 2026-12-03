"""玻璃转收交接单的创建、复核、发布与生效安排查询。"""

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime

from core.access import allow
from core.db import transaction
from core.errors import DomainError
from domain.contracts import HandoverInput, HandoverReview
from domain.handovers import (
    create_handover,
    effective_arrangement,
    get_handover,
    list_handovers,
    publish_handover,
    record_publish_failure,
    review_handover,
)

router = APIRouter(prefix="/glass-handovers", tags=["Glass handovers"])


@router.post("", status_code=201)
def create(data: HandoverInput, user=Depends(allow("admin"))):
    with transaction() as conn:
        return create_handover(conn, data, user["id"])


@router.get("")
def index(_user=Depends(allow())):
    with transaction() as conn:
        return {"handovers": list_handovers(conn)}


@router.get("/effective")
def effective(at: AwareDatetime, _user=Depends(allow())):
    with transaction() as conn:
        return effective_arrangement(conn, at)


@router.get("/{handover_id}")
def detail(handover_id: int, _user=Depends(allow())):
    with transaction() as conn:
        return get_handover(conn, handover_id)


@router.post("/{handover_id}/review")
def review(handover_id: int, data: HandoverReview, user=Depends(allow("admin"))):
    with transaction() as conn:
        return review_handover(conn, handover_id, data, user["id"])


@router.post("/{handover_id}/publish", status_code=200)
def publish(handover_id: int, user=Depends(allow("admin"))):
    # 发布事务一旦失败整体回滚，旧版规则原样保留；失败原因登记在原单上，原单可重试。
    try:
        with transaction() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            return publish_handover(conn, handover_id, user["id"])
    except DomainError as exc:
        try:
            with transaction() as note_conn:
                record_publish_failure(note_conn, handover_id, exc.detail)
        except Exception:
            pass
        raise
