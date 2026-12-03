"""Keep a history of serving modes and return reviewed fallback sites."""

from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain.contracts import PolicyChange

router = APIRouter(tags=["Serving policy"])


def current(conn):
    return conn.execute(
        "SELECT id,mode,rationale,changed_at FROM serving_policies ORDER BY id DESC LIMIT 1"
    ).fetchone()


def fallback_sites(conn, material, event_at):
    """按咨询事件时刻挑选最近一份已生效备用名单（含缓存命中与故障降级路径）。"""
    roster = conn.execute(
        """SELECT points FROM fallback_rosters
            WHERE material=%s AND effective_at <= %s
            ORDER BY effective_at DESC,id DESC LIMIT 1""",
        (material, event_at),
    ).fetchone()
    if roster is None:
        # 尚未发布时序名单时回落到初始静态清单，保证新表上线前的演示可用。
        return [
            row["point_code"] for row in conn.execute(
                "SELECT point_code FROM fallback_rules WHERE material=%s ORDER BY position",
                (material,),
            ).fetchall()
        ]
    return roster["points"]


@router.get("/serving-policy")
def policy(_user=Depends(allow())):
    with transaction() as conn:
        return {"policy": current(conn), "fallback_rosters": conn.execute(
            "SELECT material,effective_at,points,published_at "
            "FROM fallback_rosters ORDER BY material,effective_at DESC,id DESC"
        ).fetchall()}


@router.post("/serving-policy", status_code=201)
def switch_policy(data: PolicyChange, user=Depends(allow("admin"))):
    with transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(773918)")
        return conn.execute(
            """INSERT INTO serving_policies(mode,rationale,changed_by) VALUES (%s,%s,%s)
               RETURNING id,mode,rationale,changed_at""",
            (data.mode.value, data.rationale, user["id"]),
        ).fetchone()
