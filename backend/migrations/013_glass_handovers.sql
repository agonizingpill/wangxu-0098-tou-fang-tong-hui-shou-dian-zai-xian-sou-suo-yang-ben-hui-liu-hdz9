-- 玻璃转收交接单：旧点停收与新点接手在同一交接时刻原子切换，备用名单同步生效。

CREATE TABLE glass_handovers (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title text NOT NULL CHECK (char_length(title) BETWEEN 2 AND 120),
    handover_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'pending_review' CHECK (
        status IN ('pending_review','reviewed','invalidated','rejected','published')
    ),
    backup_list text[] NOT NULL CHECK (cardinality(backup_list) BETWEEN 1 AND 10),
    reject_reason text,
    invalidated_reason text,
    invalidated_at timestamptz,
    publish_error text,
    published_at timestamptz,
    created_by bigint NOT NULL REFERENCES users(id),
    reviewed_by bigint REFERENCES users(id),
    reviewed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- 仅 rejected 状态能携带退回原因（双向蕴含，普通行两侧均为假）。
    CHECK ((status = 'rejected' AND reject_reason IS NOT NULL)
           OR (status <> 'rejected' AND reject_reason IS NULL)),
    CHECK ((status = 'invalidated' AND invalidated_reason IS NOT NULL AND invalidated_at IS NOT NULL)
           OR (status <> 'invalidated' AND invalidated_reason IS NULL AND invalidated_at IS NULL))
);
CREATE INDEX glass_handovers_effective ON glass_handovers(status, handover_at DESC);

-- 同一点位在一张交接单中只能出现一次：天然阻止其同时充当停收点与接手点。
CREATE TABLE glass_handover_points (
    handover_id bigint NOT NULL REFERENCES glass_handovers(id) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('outgoing','incoming')),
    point_code text NOT NULL REFERENCES drop_points(code),
    materials text[],
    opens smallint CHECK (opens IS NULL OR opens BETWEEN 0 AND 1439),
    closes smallint CHECK (closes IS NULL OR closes BETWEEN 1 AND 1440),
    intake_score smallint CHECK (intake_score IS NULL OR intake_score BETWEEN 0 AND 100),
    active boolean,
    PRIMARY KEY (handover_id, point_code),
    UNIQUE (handover_id, point_code, role),
    CHECK (
        (
            role = 'outgoing'
            AND materials IS NULL AND opens IS NULL AND closes IS NULL
            AND intake_score IS NULL AND active IS NULL
        )
        OR
        (
            role = 'incoming'
            AND materials IS NOT NULL AND cardinality(materials) >= 1
            AND materials <@ ARRAY['glass','paper','fabric','metal']::text[]
            AND 'glass' = ANY(materials)
            AND opens IS NOT NULL AND closes IS NOT NULL AND opens < closes
            AND intake_score IS NOT NULL AND active IS NOT NULL
        )
    )
);
CREATE INDEX glass_handover_points_code ON glass_handover_points(point_code);

-- 备用名单按时序版本化：检索按咨询事件时刻挑选最近一份，替代静态 fallback_rules。
CREATE TABLE fallback_rosters (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    material text NOT NULL CHECK (material IN ('glass','paper','fabric','metal')),
    effective_at timestamptz NOT NULL,
    points text[] NOT NULL CHECK (cardinality(points) BETWEEN 1 AND 10),
    published_by bigint REFERENCES users(id),
    published_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (material, effective_at)
);
CREATE INDEX fallback_rosters_lookup ON fallback_rosters(material, effective_at DESC, id DESC);
