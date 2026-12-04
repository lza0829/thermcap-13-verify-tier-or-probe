from __future__ import annotations
import sqlite3
from app.services.common import TIERS, now

# 两听法：一次只听一种，真源互斥
MODE_TIER = "听档位"
MODE_TEMP = "听探温"
MODES = (MODE_TIER, MODE_TEMP)
DEFAULT_MODE = MODE_TIER

# 投影结论（固定口径，真源格只允许出现这两种结论之一）
CONCL_OK = "全速可写"
CONCL_BLOCK = "限写挡全速"

# 档位 -> 该档名对应的可写/限写结论（听档位真源）
TIER_WRITABLE = {
    "全速": True,
    "降频": False,
    "只读": False,
    "停写": False,
}


def active_board_id(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT id FROM boards WHERE active='是' LIMIT 1").fetchone()
    if not row:
        raise RuntimeError("无活动板芯")
    return int(row["id"])


def get_tier(conn: sqlite3.Connection, board_id: int) -> str:
    row = conn.execute("SELECT tier FROM tier_state WHERE board_id=?", (board_id,)).fetchone()
    return row["tier"] if row else "全速"


def get_budget(conn: sqlite3.Connection, board_id: int) -> tuple[int, int]:
    row = conn.execute(
        "SELECT points_left, points_cap FROM budget WHERE board_id=?", (board_id,)
    ).fetchone()
    return (int(row["points_left"]), int(row["points_cap"])) if row else (0, 0)


def get_rules(conn: sqlite3.Connection) -> sqlite3.Row:
    return conn.execute("SELECT * FROM rules WHERE id=1").fetchone()


def full_speed_threshold(conn: sqlite3.Connection) -> float:
    # 全速允许阈 = 降档阈（温度回落到降档阈以下才允许回全速）
    rules = get_rules(conn)
    return float(rules["down_celsius"]) if rules else 45.0


def up_threshold(conn: sqlite3.Connection) -> float:
    rules = get_rules(conn)
    return float(rules["up_celsius"]) if rules else 70.0


def get_listen_mode(conn: sqlite3.Connection, board_id: int) -> str:
    row = conn.execute(
        "SELECT value FROM store_kv WHERE board_id=? AND key='听法'", (board_id,)
    ).fetchone()
    mode = row["value"] if row else DEFAULT_MODE
    return mode if mode in MODES else DEFAULT_MODE


def set_listen_mode(conn: sqlite3.Connection, board_id: int, mode: str) -> str:
    if mode not in MODES:
        raise ValueError("未知听法")
    conn.execute(
        "INSERT INTO store_kv(board_id, key, value) VALUES (?,?,?) "
        "ON CONFLICT(board_id, key) DO UPDATE SET value=excluded.value",
        (board_id, "听法", mode),
    )
    return mode


def max_probe_c(conn: sqlite3.Connection, board_id: int) -> float:
    row = conn.execute(
        "SELECT MAX(celsius) AS c FROM probes WHERE board_id=? AND alive='是'",
        (board_id,),
    ).fetchone()
    return float(row["c"] or 0.0)


def add_event(conn: sqlite3.Connection, board_id: int, kind: str, detail: str = "") -> None:
    conn.execute(
        "INSERT INTO events(board_id, kind, detail, at) VALUES (?,?,?,?)",
        (board_id, kind, detail, now()),
    )


def set_tier(conn: sqlite3.Connection, board_id: int, tier: str, detail: str) -> None:
    if tier not in TIERS:
        raise ValueError("未知档位")
    conn.execute(
        "INSERT INTO tier_state(board_id, tier, at) VALUES (?,?,?) "
        "ON CONFLICT(board_id) DO UPDATE SET tier=excluded.tier, at=excluded.at",
        (board_id, tier, now()),
    )
    add_event(conn, board_id, "改档", f"{tier}|{detail}")


# ---- 两听法：各自只认一个真源，结论互斥，不允许互相翻案 ----

def project_by_tier(tier: str) -> tuple[bool, str]:
    """听档位限写态：只跟当前档名，探温再低/再高都不得单独翻结论。"""
    writable = TIER_WRITABLE.get(tier, False)
    return writable, (CONCL_OK if writable else CONCL_BLOCK)


def project_by_temp(max_c: float, full_speed_down: float) -> tuple[bool, str]:
    """听探温相对全速阈：只看最高温与全速允许阈（降档阈）的可核关系。"""
    writable = max_c < full_speed_down
    return writable, (CONCL_OK if writable else CONCL_BLOCK)


def build_projections(conn: sqlite3.Connection, board_id: int) -> list[dict]:
    """同时算两听法，但一次只听当前所选那一种；两听法各自独立、口径固定。"""
    tier = get_tier(conn, board_id)
    max_c = max_probe_c(conn, board_id)
    down = full_speed_threshold(conn)
    up = up_threshold(conn)
    mode = get_listen_mode(conn, board_id)

    ok_tier, concl_tier = project_by_tier(tier)
    ok_temp, concl_temp = project_by_temp(max_c, down)

    # 真源格只放“真源依据 + 结论”，预算余量、冷却剩余秒、风扇强风一律不进真源格。
    proj_tier = f"听档位|档名={tier}|结论={concl_tier}"
    proj_temp = f"听探温|最高温={max_c:.1f}|全速阈={down:.1f}|结论={concl_temp}"

    return [
        {
            "kind": MODE_TIER,
            "active": mode == MODE_TIER,
            "writable": ok_tier,
            "conclusion": concl_tier,
            "projection": proj_tier,
        },
        {
            "kind": MODE_TEMP,
            "active": mode == MODE_TEMP,
            "writable": ok_temp,
            "conclusion": concl_temp,
            "projection": proj_temp,
        },
    ]


def current_projection(conn: sqlite3.Connection, board_id: int) -> dict:
    """当前所选听法那一格——许写对拍只认它，帧间不得翻听。"""
    mode = get_listen_mode(conn, board_id)
    for p in build_projections(conn, board_id):
        if p["kind"] == mode:
            return p
    raise RuntimeError("听法无对应投影")


def refresh_verify(conn: sqlite3.Connection, board_id: int) -> None:
    """落库两行投影，行数恒定（每板各一听法一行），副芯不被主芯档温打架带走。"""
    ts = now()
    conn.execute("DELETE FROM verify_proj WHERE board_id=?", (board_id,))
    for p in build_projections(conn, board_id):
        conn.execute(
            "INSERT INTO verify_proj(board_id, kind, projection, at) VALUES (?,?,?,?)",
            (board_id, p["kind"], p["projection"], ts),
        )


def maybe_auto_tier(conn: sqlite3.Connection, board_id: int) -> None:
    rules = get_rules(conn)
    if rules and rules["frozen"] == "是":
        return
    c = max_probe_c(conn, board_id)
    cur = get_tier(conn, board_id)
    up = float(rules["up_celsius"])
    down = float(rules["down_celsius"])
    # simple ladder by temperature
    if c >= up + 15 and cur != "停写":
        set_tier(conn, board_id, "停写", f"高温{c:.1f}")
    elif c >= up + 5 and cur in ("全速", "降频"):
        set_tier(conn, board_id, "只读", f"高温{c:.1f}")
    elif c >= up and cur == "全速":
        set_tier(conn, board_id, "降频", f"过阈{c:.1f}")
    elif c <= down and cur != "全速":
        cool = conn.execute(
            "SELECT remain_sec FROM cool_state WHERE board_id=?", (board_id,)
        ).fetchone()
        if cool and int(cool["remain_sec"]) <= 0:
            set_tier(conn, board_id, "全速", f"冷却后{c:.1f}")
