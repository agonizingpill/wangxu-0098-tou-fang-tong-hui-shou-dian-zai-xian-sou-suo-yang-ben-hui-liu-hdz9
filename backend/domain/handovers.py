"""玻璃转收交接单：复核、补录失效、原子发布与按咨询时刻生效。

旧点停收、新点接手与玻璃备用名单在同一个交接时刻写入；发布在单事务内完成，
任何一步失败整体回滚，线上仍保留旧版规则，原交接单可再次重试。
"""

from core.errors import DomainError

PUBLISH_LOCK = 773919
GLASS = "glass"


def _points(conn, codes):
    if not codes:
        return {}
    return {
        row["code"]: row
        for row in conn.execute(
            "SELECT code,name,district,grid_x,grid_y FROM drop_points WHERE code = ANY(%s)",
            (sorted(set(codes)),),
        ).fetchall()
    }


def _latest_revision(conn, code, at):
    return conn.execute(
        """SELECT id,materials,opens,closes,intake_score,active,effective_at
             FROM drop_revisions
            WHERE point_code=%s AND effective_at <= %s
            ORDER BY effective_at DESC,id DESC LIMIT 1""",
        (code, at),
    ).fetchone()


def list_handovers(conn):
    return conn.execute(
        """SELECT id,title,handover_at,status,backup_list,reject_reason,
                  invalidated_reason,invalidated_at,publish_error,published_at,
                  reviewed_by,reviewed_at,created_by,created_at
             FROM glass_handovers ORDER BY id DESC"""
    ).fetchall()


def get_handover(conn, handover_id):
    header = conn.execute(
        """SELECT id,title,handover_at,status,backup_list,reject_reason,
                  invalidated_reason,invalidated_at,publish_error,published_at,
                  reviewed_by,reviewed_at,created_by,created_at
             FROM glass_handovers WHERE id=%s""",
        (handover_id,),
    ).fetchone()
    if header is None:
        raise DomainError(404, "未找到玻璃转收交接单")
    points = conn.execute(
        """SELECT role,point_code,materials,opens,closes,intake_score,active
             FROM glass_handover_points WHERE handover_id=%s ORDER BY role,point_code""",
        (handover_id,),
    ).fetchall()
    return {"handover": header, "points": points}


def create_handover(conn, data, actor):
    handover = conn.execute(
        """INSERT INTO glass_handovers(title,handover_at,backup_list,created_by)
           VALUES (%s,%s,%s,%s)
           RETURNING id,title,handover_at,status,backup_list,created_by,created_at""",
        (data.title, data.handover_at, data.backup_list, actor),
    ).fetchone()
    for code in data.outgoing_points:
        conn.execute(
            """INSERT INTO glass_handover_points(handover_id,role,point_code)
               VALUES (%s,'outgoing',%s)""",
            (handover["id"], code),
        )
    for item in data.incoming_points:
        conn.execute(
            """INSERT INTO glass_handover_points
                  (handover_id,role,point_code,materials,opens,closes,intake_score,active)
               VALUES (%s,'incoming',%s,%s,%s,%s,%s,%s)""",
            (
                handover["id"], item.point_code,
                sorted(material.value for material in item.materials),
                item.opens, item.closes, item.intake_score, item.active,
            ),
        )
    return get_handover(conn, handover["id"])


def invalidate_reviews_for_revision(conn, point_code, effective_at, exclude_id=None):
    """点位规则补录后，受影响的已复核交接单复核失效，等待重新复核。

    仅命中“已复核（reviewed）”单：待复核单本就要重新校验；已发布单的历史
    不可推翻。交接时刻早于补录生效时间的单不受这条新规则影响。exclude_id
    用于发布时排除正在发布的当前单自身。
    """
    rows = conn.execute(
        """SELECT h.id,h.handover_at FROM glass_handovers h
            WHERE h.status='reviewed' AND h.handover_at >= %s
                  AND h.id IS DISTINCT FROM %s
                  AND EXISTS (
                      SELECT 1 FROM glass_handover_points p
                       WHERE p.handover_id=h.id AND p.point_code=%s)""",
        (effective_at, exclude_id, point_code),
    ).fetchall()
    for row in rows:
        conn.execute(
            """UPDATE glass_handovers
                  SET status='invalidated',
                      invalidated_reason=%s,invalidated_at=now()
                WHERE id=%s""",
            (
                f"点位 {point_code} 在交接时刻前补录了生效于 {effective_at.isoformat()} 的规则，复核失效",
                row["id"],
            ),
        )
    return [row["id"] for row in rows]


def _active_handovers_overlapping(conn, handover_at, codes, exclude_id=None):
    return conn.execute(
        """SELECT h.id FROM glass_handovers h
            WHERE h.handover_at=%s AND h.status IN ('pending_review','reviewed','invalidated')
                  AND h.id IS DISTINCT FROM %s
                  AND EXISTS (
                      SELECT 1 FROM glass_handover_points p
                       WHERE p.handover_id=h.id AND p.point_code = ANY(%s))""",
        (handover_at, exclude_id, codes),
    ).fetchall()


def _validate_for_review(conn, handover_id):
    detail = get_handover(conn, handover_id)
    header, points = detail["handover"], detail["points"]
    outgoing = [row["point_code"] for row in points if row["role"] == "outgoing"]
    incoming = [row for row in points if row["role"] == "incoming"]
    incoming_codes = [row["point_code"] for row in incoming]
    known = _points(conn, outgoing + incoming_codes)
    missing = sorted((set(outgoing) | set(incoming_codes)) - set(known))
    if missing:
        raise DomainError(409, f"交接单引用了不存在的点位: {','.join(missing)}")

    # 停收点在交接时刻必须确实仍在接收玻璃，否则“旧点停收”无从谈起。
    for code in outgoing:
        revision = _latest_revision(conn, code, header["handover_at"])
        if revision is None:
            raise DomainError(409, f"停收点 {code} 在交接时刻前没有可用规则版本")
        if not revision["active"] or GLASS not in revision["materials"]:
            raise DomainError(409, f"停收点 {code} 在交接时刻已不接收玻璃")

    # 同一交接时刻不能与另一张进行中的交接单争夺同一点位。
    if _active_handovers_overlapping(
        conn, header["handover_at"], outgoing + incoming_codes, handover_id
    ):
        raise DomainError(409, "同一交接时刻已有进行中的交接单使用了相关点位")

    # 发布将写入与交接时刻同刻的修订/备用名单，同刻既存版本会让原子发布无法完成。
    conflict_codes = [
        row["point_code"] for row in conn.execute(
            "SELECT point_code FROM drop_revisions WHERE effective_at=%s AND point_code = ANY(%s)",
            (header["handover_at"], outgoing + incoming_codes),
        ).fetchall()
    ]
    if conflict_codes:
        raise DomainError(409, f"交接时刻已存在点位修订: {','.join(sorted(conflict_codes))}")
    if conn.execute(
        "SELECT 1 FROM fallback_rosters WHERE material=%s AND effective_at=%s",
        (GLASS, header["handover_at"]),
    ).fetchone():
        raise DomainError(409, "交接时刻已存在玻璃备用名单版本")
    return detail


def review_handover(conn, handover_id, data, actor):
    header = conn.execute(
        "SELECT status FROM glass_handovers WHERE id=%s FOR UPDATE", (handover_id,),
    ).fetchone()
    if header is None:
        raise DomainError(404, "未找到玻璃转收交接单")
    if header["status"] == "published":
        raise DomainError(409, "交接单已发布，不能再复核")
    if data.action.value == "reject":
        reason = (data.reason or "").strip()
        if len(reason) < 2:
            raise DomainError(422, "驳回须填写至少两个字的退回原因")
        return conn.execute(
            """UPDATE glass_handovers
                  SET status='rejected',reject_reason=%s,
                      invalidated_reason=NULL,invalidated_at=NULL,publish_error=NULL,
                      reviewed_by=%s,reviewed_at=now()
                WHERE id=%s
            RETURNING id,title,handover_at,status,reject_reason,reviewed_by,reviewed_at""",
            (reason, actor, handover_id),
        ).fetchone()

    # 复核通过：先跑完整校验，再置为 reviewed，等待发布。
    _validate_for_review(conn, handover_id)
    return conn.execute(
        """UPDATE glass_handovers
              SET status='reviewed',reject_reason=NULL,
                  invalidated_reason=NULL,invalidated_at=NULL,publish_error=NULL,
                  reviewed_by=%s,reviewed_at=now()
            WHERE id=%s
        RETURNING id,title,handover_at,status,reviewed_by,reviewed_at""",
        (actor, handover_id),
    ).fetchone()


def publish_handover(conn, handover_id, actor):
    """原子发布：旧点停收、新点接手、备用名单在同一刻一次切换。

    调用方运行在 REPEATABLE READ 事务中；本函数内任何 DomainError 都会让整个
    事务回滚，线上继续保留旧版规则。
    """
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (PUBLISH_LOCK,))
    header = conn.execute(
        "SELECT * FROM glass_handovers WHERE id=%s FOR UPDATE", (handover_id,),
    ).fetchone()
    if header is None:
        raise DomainError(404, "未找到玻璃转收交接单")
    if header["status"] != "reviewed":
        raise DomainError(409, "只有复核通过的交接单才能发布")

    # 复核之后可能又有补录或其他变更，发布前按当前数据再校验一次。
    detail = _validate_for_review(conn, handover_id)
    at = header["handover_at"]

    for point in detail["points"]:
        code = point["point_code"]
        if point["role"] == "outgoing":
            current = _latest_revision(conn, code, at)
            kept = [material for material in current["materials"] if material != GLASS]
            conn.execute(
                """INSERT INTO drop_revisions
                      (point_code,effective_at,materials,opens,closes,intake_score,active,published_by)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    code, at,
                    # 移除玻璃后没有其他物料：规则数组至少保留一个元素，整体置为停用。
                    kept or current["materials"],
                    current["opens"], current["closes"], current["intake_score"],
                    bool(kept) and current["active"], actor,
                ),
            )
        else:
            conn.execute(
                """INSERT INTO drop_revisions
                      (point_code,effective_at,materials,opens,closes,intake_score,active,published_by)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    code, at, point["materials"], point["opens"], point["closes"],
                    point["intake_score"], point["active"], actor,
                ),
            )

    conn.execute(
        """INSERT INTO fallback_rosters(material,effective_at,points,published_by)
           VALUES (%s,%s,%s,%s)""",
        (GLASS, at, header["backup_list"], actor),
    )

    # 本批修订同样可能让其他已复核交接单的复核失效，但不影响当前发布单自身。
    for point in detail["points"]:
        invalidate_reviews_for_revision(conn, point["point_code"], at, handover_id)

    return conn.execute(
        """UPDATE glass_handovers
              SET status='published',published_at=now(),publish_error=NULL
            WHERE id=%s
        RETURNING id,title,handover_at,status,backup_list,published_at""",
        (handover_id,),
    ).fetchone()


def record_publish_failure(conn, handover_id, reason):
    conn.execute(
        "UPDATE glass_handovers SET publish_error=%s WHERE id=%s AND status='reviewed'",
        (reason[:300], handover_id),
    )


def effective_arrangement(conn, at):
    """按咨询时刻返回生效中的玻璃交接安排；无生效单时给出最近单的退回原因。"""
    published = conn.execute(
        """SELECT id,title,handover_at,status,backup_list,published_at
             FROM glass_handovers
            WHERE status='published' AND handover_at <= %s
            ORDER BY handover_at DESC,id DESC LIMIT 1""",
        (at,),
    ).fetchone()
    if published is None:
        latest = conn.execute(
            """SELECT id,title,handover_at,status,reject_reason,
                      invalidated_reason,publish_error
                 FROM glass_handovers
                WHERE handover_at <= %s
                ORDER BY handover_at DESC,id DESC LIMIT 1""",
            (at,),
        ).fetchone()
        reason = "该咨询时刻没有已发布的玻璃转收安排"
        if latest is not None:
            reason = (
                latest["reject_reason"] or latest["invalidated_reason"]
                or latest["publish_error"]
                or f"最近交接单（#{latest['id']}）状态为 {latest['status']}，尚未发布"
            )
        return {"at": at, "effective": False, "reason": reason, "latest_handover_id":
                latest["id"] if latest else None}

    detail = get_handover(conn, published["id"])
    return {
        "at": at, "effective": True, "handover": published,
        "outgoing_points": [
            row["point_code"] for row in detail["points"] if row["role"] == "outgoing"
        ],
        "incoming_points": [
            row["point_code"] for row in detail["points"] if row["role"] == "incoming"
        ],
        "backup_list": published["backup_list"],
    }
