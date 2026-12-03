"""Install a fictional river district acceptance network and fallback orders."""


def seed(conn):
    for row in (
        ("RIVER", "河埠分类角", "纱河片区", 10, 10),
        ("CANAL", "运河再生亭", "纱河片区", 12, 12),
        ("RING", "环桥代收站", "河环片区", 15, 14),
        ("DEPOT", "东库纸品站", "河环片区", 11, 10),
        ("NIGHT", "夜值互助点", "纱河片区", 11, 11),
    ):
        conn.execute(
            """INSERT INTO drop_points(code,name,district,grid_x,grid_y)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            row,
        )
    for code, materials, opens, closes, score, active in (
        ("RIVER", ["glass", "paper"], 480, 1080, 81, True),
        ("CANAL", ["glass", "fabric"], 540, 1140, 64, True),
        ("RING", ["glass", "metal"], 480, 960, 73, True),
        ("DEPOT", ["paper"], 480, 1140, 60, True),
        ("NIGHT", ["glass"], 1080, 1380, 90, True),
    ):
        conn.execute(
            """INSERT INTO drop_revisions(point_code,effective_at,materials,opens,closes,intake_score,active)
               VALUES (%s,'2026-12-01T00:00:00+08:00',%s,%s,%s,%s,%s)
               ON CONFLICT (point_code,effective_at) DO NOTHING""",
            (code, materials, opens, closes, score, active),
        )
    for row in (
        ("glass", 1, "CANAL"),
        ("glass", 2, "RING"),
        ("paper", 1, "DEPOT"),
        ("fabric", 1, "CANAL"),
        ("metal", 1, "RING"),
    ):
        conn.execute(
            """INSERT INTO fallback_rules(material,position,point_code)
               VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
            row,
        )
    # 时序备用名单初版，口径与静态 fallback_rules 保持一致。
    initial_rosters = (
        ("glass", ["CANAL", "RING"]),
        ("paper", ["DEPOT"]),
        ("fabric", ["CANAL"]),
        ("metal", ["RING"]),
    )
    for material, points in initial_rosters:
        conn.execute(
            """INSERT INTO fallback_rosters(material,effective_at,points)
               VALUES (%s,'2026-12-01T00:00:00+08:00',%s)
               ON CONFLICT (material,effective_at) DO NOTHING""",
            (material, points),
        )
    # 一张待复核的玻璃转收交接演示单：河埠分类角停收，夜值互助点按新窗口接手。
    conn.execute(
        """INSERT INTO glass_handovers(title,handover_at,backup_list,created_by)
           SELECT '河埠玻璃夜间转收夜值点','2026-12-20T20:00:00+08:00',
                  ARRAY['NIGHT']::text[],u.id
             FROM users u WHERE u.username='admin'
               AND NOT EXISTS (SELECT 1 FROM glass_handovers)""",
    )
    demo_handover = conn.execute(
        "SELECT id FROM glass_handovers ORDER BY id LIMIT 1"
    ).fetchone()
    if demo_handover is not None:
        conn.execute(
            """INSERT INTO glass_handover_points(handover_id,role,point_code)
               SELECT %s,'outgoing','RIVER'
                WHERE NOT EXISTS (
                    SELECT 1 FROM glass_handover_points
                     WHERE handover_id=%s AND point_code='RIVER')""",
            (demo_handover["id"], demo_handover["id"]),
        )
        conn.execute(
            """INSERT INTO glass_handover_points
                  (handover_id,role,point_code,materials,opens,closes,intake_score,active)
               SELECT %s,'incoming','NIGHT',ARRAY['glass']::text[],1080,1380,90,true
                WHERE NOT EXISTS (
                    SELECT 1 FROM glass_handover_points
                     WHERE handover_id=%s AND point_code='NIGHT')""",
            (demo_handover["id"], demo_handover["id"]),
        )
    conn.execute("SELECT pg_advisory_xact_lock(773918)")
    conn.execute(
        """INSERT INTO serving_policies(mode,rationale)
           SELECT 'primary','初版启用附近投放点检索'
           WHERE NOT EXISTS (SELECT 1 FROM serving_policies)""",
    )
