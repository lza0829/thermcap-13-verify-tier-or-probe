"""烫核投影两听法端到端核验。

页序固定：每个打架场景都按 档位/探温对读 -> 烫核 -> 许写 推进，
预算、冷却、风扇、烫迹一律不得插进真源判定。

用法（在 backend 目录）：
  THERMCAP_DB=/tmp/tc_e2e.db python -I e2e_check.py
重启复读子模式：
  python -I e2e_check.py --restart-read
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DB_PATH = os.environ["THERMCAP_DB"]

# ---- 重启复读子进程模式：只回读五格，不做任何写操作 ----
if "--restart-read" in sys.argv:
    from fastapi.testclient import TestClient
    from app.main import app

    c = TestClient(app)
    out = {
        "档位": c.get("/api/档位").json()["档位"],
        "最高": c.get("/api/探温").json()["最高"],
        "全速阈": c.get("/api/烫核").json()["全速阈旁读"],
        "投影原文": c.get("/api/烫核").json()["当前真源"]["投影原文"],
        "寅回执": next(
            r["result"]
            for r in c.get("/api/许写").json()["回执"]
            if r["payload"] == "烫核寅"
        ),
    }
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0)

# ---- 主流程：全新库 ----
if os.path.exists(DB_PATH):
    os.remove(DB_PATH)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.db import init_schema, connect  # noqa: E402
from app.services import thermal as th  # noqa: E402

cli = TestClient(app)
FAILURES: list[str] = []
PASSED = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASSED
    if cond:
        PASSED += 1
        print(f"  [绿] {name}")
    else:
        FAILURES.append(f"{name} :: {detail}")
        print(f"  [红] {name}  {detail}")


def get(path: str):
    r = cli.get("/api" + path)
    assert r.status_code == 200, r.text
    return r.json()


def post(path: str, body: dict | None = None, expect: int = 200):
    r = cli.post("/api" + path, json=body or {})
    assert r.status_code == expect, r.text
    return r.json() if r.status_code == 200 else r.json()


def set_mode(mode: str):
    return post("/烫核/听法", {"mode": mode})


def set_temp(t: float):
    return post("/负载/设温", {"celsius": t})


def set_tier(t: str):
    return post("/档位/手动", {"tier": t})


def switch_board(bid: int):
    return post("/板芯/切换", {"board_id": bid})


def verify_clean_text(proj_rows: list[dict], where: str) -> None:
    forbidden = ["预算", "冷却", "秒", "强风", "风扇", "急冷", "remain", "fan"]
    for row in proj_rows:
        for tok in forbidden:
            check(
                f"{where} 真源格禁写[{tok}]",
                tok not in row["projection"],
                row["projection"],
            )


print("== 场景0：缺页/缺最高温先红 ==")
v = get("/烫核")
check("烫核页存在且有投影", isinstance(v.get("投影"), list) and len(v["投影"]) == 2)
check("探温最高温可读", isinstance(get("/探温").get("最高"), (int, float)))

# 主芯（板1）全程主战场
switch_board(1)
post("/预算/重置")

print("== 场景1：档降频且温已回（听档位=限写，听探温=可写） ==")
post("/负载/加压")  # 抬温并把冷却钟顶到 20，防止低温被自动回全速
set_temp(40.0)      # 40 < 全速阈45，温已回全速区间
set_tier("降频")     # 档名仍降频 -> 档温打架
# 页序：先档位与探温对读
d_tier, d_probe = get("/档位"), get("/探温")
check("1 档名=降频", d_tier["档位"] == "降频", d_tier["档位"])
check("1 最高温=40.0 已回全速区间", abs(d_probe["最高"] - 40.0) < 1e-9, str(d_probe["最高"]))
v = get("/烫核")
check("1 全速阈旁读=45.0", abs(v["全速阈旁读"] - 45.0) < 1e-9, str(v["全速阈旁读"]))
check("1 升档阈旁读=70.0", abs(v["升档阈旁读"] - 70.0) < 1e-9, str(v["升档阈旁读"]))
row_tier = next(p for p in v["两听"] if p["kind"] == "听档位")
row_temp = next(p for p in v["两听"] if p["kind"] == "听探温")
check("1 听档位->限写挡全速（温度回落不得翻案）",
      row_tier["conclusion"] == th.CONCL_BLOCK and row_tier["writable"] is False,
      str(row_tier))
check("1 听探温->全速可写（档名降频不得翻案）",
      row_temp["conclusion"] == th.CONCL_OK and row_temp["writable"] is True,
      str(row_temp))
verify_clean_text(v["投影"], "场景1")
# 再烫核：先听档位，许写必须失败
set_mode("听档位")
w = post("/许写", {"payload": "烫核寅-档位侧"})
check("1 听档位侧许写拒（温已回也不放行）",
      w["结果"].startswith("失败") and th.CONCL_BLOCK in w["结果"], str(w))
check("1 回执可反推真源=限写挡全速", w["投影结论"] == th.CONCL_BLOCK, str(w))
# 切听探温，同样打架态，许写必须成功
set_mode("听探温")
w = post("/许写", {"payload": "烫核寅-探温侧"})
check("1 听探温侧许写成功（档名降频也不拦）",
      w["结果"] == "成功" and w["投影结论"] == th.CONCL_OK, str(w))

print("== 场景2：档全速且温已过（听档位=可写，听探温=限写） ==")
set_temp(80.0)       # 80 >= 升档阈70，自动推到只读
set_tier("全速")      # 手动拉回全速，档名与高温打架
d_tier, d_probe = get("/档位"), get("/探温")
check("2 档名=全速", d_tier["档位"] == "全速", d_tier["档位"])
check("2 最高温=80.0 已过升档阈", abs(d_probe["最高"] - 80.0) < 1e-9, str(d_probe["最高"]))
v = get("/烫核")
row_tier = next(p for p in v["两听"] if p["kind"] == "听档位")
row_temp = next(p for p in v["两听"] if p["kind"] == "听探温")
check("2 听档位->全速可写（高温不得翻档名的案）",
      row_tier["conclusion"] == th.CONCL_OK and row_tier["writable"] is True, str(row_tier))
check("2 听探温->限写挡全速（档名全速不得翻温度的案）",
      row_temp["conclusion"] == th.CONCL_BLOCK and row_temp["writable"] is False, str(row_temp))
set_mode("听档位")
w = post("/许写", {"payload": "烫核寅-高温档位侧"})
check("2 听档位侧高温仍放行", w["结果"] == "成功", str(w))
set_mode("听探温")
w = post("/许写", {"payload": "烫核寅-高温探温侧"})
check("2 听探温侧高温拒写", w["结果"].startswith("失败") and th.CONCL_BLOCK in w["结果"], str(w))
check("2 回执反推真源=限写挡全速", w["投影结论"] == th.CONCL_BLOCK, str(w))

print("== 场景3：急冷强风/冷却秒不得进真源，不得翻听档位结论 ==")
set_mode("听档位")
before = get("/烫核")["当前真源"]["投影原文"]
fc = post("/急冷")
check("3 风扇=强风、剩余秒归零", fc["冷却"]["fan"] == "强风" and fc["冷却"]["remain_sec"] == 0, str(fc["冷却"]))
v = get("/烫核")
check("3 听档位结论只跟档名，强风不翻案", v["当前真源"]["投影原文"] == before,
      f"{before} != {v['当前真源']['投影原文']}")
verify_clean_text(v["投影"], "场景3")

print("== 场景4：半截改档失败，投影与档名同回，烫迹事件行不替真源 ==")
set_temp(72.0)
set_tier("降频")
hf = post("/半烫/开始", {"payload": "半13-掐改档"})
check("4 半烫在途已建", hf["state"] == "在途", str(hf))
post("/温规", {"frozen": "是"})
denied = cli.post("/api/档位/手动", json={"tier": "全速"})
check("4 冻结下手动改档被拒(400)", denied.status_code == 400, denied.text)
check("4 档名仍=降频（失败改档不算完成）", get("/档位")["档位"] == "降频")
v = get("/烫核")
check("4 听档位投影仍与档名同回=限写挡全速",
      v["当前真源"]["听法"] == "听档位" and v["当前真源"]["结论"] == th.CONCL_BLOCK, str(v["当前真源"]))
kinds = {p["kind"] for p in v["投影"]}
event_kinds = {e["kind"] for e in get("/烫迹")["事件"]}
check("4 听法格只有两听法，烫迹事件种类不混入",
      kinds == {"听档位", "听探温"} and kinds.isdisjoint(event_kinds), f"{kinds} vs {event_kinds}")
post("/温规", {"frozen": "否"})
fin = post("/半烫/收口", {"id": hf["id"], "success": False})
check("4 半烫回退收口", fin["状态"] == "回退", str(fin))

print("== 场景5：齐温13甲，档名与最高温一致时两听不得无故打架 ==")
# 齐温高：降频 + 72℃ 过阈，两边都该限写
set_temp(72.0)
set_tier("降频")
v = get("/烫核")
concl = {p["kind"]: p["conclusion"] for p in v["两听"]}
check("5 齐温高 两听同=限写挡全速",
      concl["听档位"] == concl["听探温"] == th.CONCL_BLOCK, str(concl))
# 齐温低：全速 + 40℃ 回区，两边都该可写
set_temp(40.0)
set_tier("全速")
v = get("/烫核")
concl = {p["kind"]: p["conclusion"] for p in v["两听"]}
check("5 齐温低 两听同=全速可写",
      concl["听档位"] == concl["听探温"] == th.CONCL_OK, str(concl))
# 载荷长度可与旁证串区分
p_a, p_b = "烫核寅", "齐温13甲"
check("5 烫核寅与齐温13甲载荷长度不同可区分",
      len(p_a) != len(p_b), f"{len(p_a)} vs {len(p_b)}")
set_mode("听探温")
post("/许写", {"payload": p_a})
post("/许写", {"payload": p_b})
logs = {r["payload"]: r for r in get("/许写")["回执"]}
check("5 两条载荷在回执中各自可辨", p_a in logs and p_b in logs and logs[p_a]["id"] != logs[p_b]["id"])

print("== 场景6：副芯烫核行不被主芯打架带走，行数前后差记〇 ==")
switch_board(2)
v2_before = get("/烫核")
check("6 副芯恒两行投影", len(v2_before["投影"]) == 2, str(len(v2_before["投影"])))
check("6 副芯档=全速、温41℃，两听皆全速可写",
      all(p["conclusion"] == th.CONCL_OK for p in v2_before["两听"]), str(v2_before["两听"]))
switch_board(1)  # 主芯仍处于打架/齐温态
get("/烫核")
switch_board(2)
v2_after = get("/烫核")
check("6 副芯行数前后差=0", len(v2_after["投影"]) == len(v2_before["投影"]) == 2)
check("6 副芯投影原文未被主芯带走",
      [p["projection"] for p in v2_after["投影"]] == [p["projection"] for p in v2_before["投影"]])
switch_board(1)

print("== 场景7：连续三帧不翻听，真源结论帧间恒定 ==")
for mode in ("听探温", "听档位"):
    set_mode(mode)
    frames = [get("/烫核")["当前真源"] for _ in range(3)]
    check(f"7 {mode} 三帧听法不翻", all(f["听法"] == mode for f in frames))
    check(f"7 {mode} 三帧投影原文一致", len({f["投影原文"] for f in frames}) == 1, str(frames))
    check(f"7 刷新后仍只两行", all(len(get('/烫核')['投影']) == 2 for _ in range(2)))

print("== 场景8：预算余量不得进真源格、不得对温规扣点 ==")
set_mode("听探温")  # 当前 40℃ 全速可写
v_full = get("/烫核")["当前真源"]
for _ in range(20):  # 打空 100 点（每次扣 5）
    post("/许写", {"payload": "耗预算"})
w = post("/许写", {"payload": "再写一笔"})
check("8 投影可写但预算空 -> 预算不足失败", w["结果"] == "失败:预算不足", str(w))
v_empty = get("/烫核")["当前真源"]
check("8 预算空前后投影结论不变（预算不扣温规）",
      v_full["结论"] == v_empty["结论"] == th.CONCL_OK
      and v_full["投影原文"] == v_empty["投影原文"],
      f"{v_full} vs {v_empty}")
verify_clean_text(get("/烫核")["投影"], "场景8")
post("/预算/重置")

print("== 场景9：进程重开五格仍可读 ==")
five = {
    "档位": get("/档位")["档位"],
    "最高": get("/探温")["最高"],
    "全速阈": get("/烫核")["全速阈旁读"],
    "投影原文": get("/烫核")["当前真源"]["投影原文"],
}
import subprocess

back = subprocess.run(
    [sys.executable, "-I", "e2e_check.py", "--restart-read"],
    cwd="/workspace/backend", env={**os.environ}, capture_output=True, text=True,
)
check("9 重启子进程正常退出", back.returncode == 0, back.stderr)
reopened = json.loads(back.stdout)
check("9 档名一致", reopened["档位"] == five["档位"], str(reopened))
check("9 最高温一致", abs(reopened["最高"] - five["最高"]) < 1e-9, str(reopened))
check("9 全速阈一致", abs(reopened["全速阈"] - five["全速阈"]) < 1e-9, str(reopened))
check("9 投影原文一致", reopened["投影原文"] == five["投影原文"], str(reopened))
yin = next(r for r in get("/许写")["回执"] if r["payload"] == "烫核寅")
check("9 烫核寅成败回执可读且带所见投影", bool(yin["proj_seen"]), str(yin))
check("9 重启读到寅回执与库一致", reopened["寅回执"] == yin["result"], str(reopened))

print("== 场景10：旧库缺 proj_seen 列，迁移幂等可读 ==")
legacy = DB_PATH + ".legacy"
if os.path.exists(legacy):
    os.remove(legacy)
lc = sqlite3.connect(legacy)
lc.executescript(
    """
    CREATE TABLE boards(id INTEGER PRIMARY KEY, name TEXT, active TEXT);
    INSERT INTO boards VALUES (1, '主芯', '是');
    CREATE TABLE write_log(
      id INTEGER PRIMARY KEY, board_id INTEGER, payload TEXT, result TEXT,
      tier_seen TEXT, budget_after INTEGER, at TEXT
    );
    INSERT INTO write_log VALUES (1, 1, '旧账', '成功', '全速', 95, '2026-01-01T00:00:00Z');
    """
)
lc.commit()
lc.close()
old = sqlite3.connect(legacy)
old.row_factory = sqlite3.Row
init_schema(old)
cols = {r["name"] for r in old.execute("PRAGMA table_info(write_log)").fetchall()}
check("10 迁移补齐 proj_seen 列", "proj_seen" in cols, str(cols))
row = old.execute("SELECT payload, proj_seen FROM write_log WHERE id=1").fetchone()
check("10 旧行迁移后可读且投影列默认空", (row["payload"], row["proj_seen"]) == ("旧账", ""), str(tuple(row)))
old.close()
os.remove(legacy)

print()
print(f"通过 {PASSED} 项，失败 {len(FAILURES)} 项")
if FAILURES:
    print("红线/缺陷清单：")
    for f in FAILURES:
        print("  -", f)
    sys.exit(1)
print("全部核验通过。")
