"""擦除页「取消待擦」对拍测试。

听法：听删队。取消成功后该行从擦除队消失，盘面可仍是残留，
备块空闲计数不加回，迁迹只记取消事件。
红线：队列表空且盘面已备用却称取消成功——禁止。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    import app.config as config
    import app.db as dbmod
    import app.seed as seed
    import app.main as main

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "sparemap.db")
    monkeypatch.setattr(dbmod, "DB_PATH", tmp_path / "sparemap.db")
    # 重新初始化 schema 并播种
    with dbmod.db() as conn:
        dbmod.init_schema(conn)
    seed.seed_if_empty()
    return TestClient(main.app)


def qlist(c):
    return c.get("/api/擦除").json()


def cancels(c):
    return c.get("/api/擦除/取消记").json()


def face(c):
    return {b["phys_no"]: b for b in c.get("/api/盘面").json()}


def pend_phys(c):
    return [r["phys_no"] for r in qlist(c) if r["state"] == "待擦"]


def make_pending(c, lba=0):
    """写一次半截制造残留 + 入队擦，返回待擦 job。"""
    c.post("/api/读写/半截", json={"lba": lba, "payload": "新字节"})
    jobs = [r for r in qlist(c) if r["state"] == "待擦"]
    assert jobs, "应产生一条待擦"
    return jobs[0]


def test_cancel_with_pending_deletes_queue_keeps_face_residual(client):
    c = client
    job = make_pending(c, lba=0)
    phys = job["phys_no"]
    face_pre = face(c)[phys]
    assert face_pre["kind"] == "残留" and face_pre["payload"], "取消前盘面应是残留有内容"
    spare_pre = sum(1 for b in face(c).values() if b["kind"] == "备用")

    r = c.post("/api/擦除/取消", json={"job_id": job["id"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["result"] == "已取消"

    # 听删队：该行从擦除队消失
    assert job["id"] not in [j["id"] for j in qlist(c)]
    assert phys not in pend_phys(c), "同号不应还挂在待擦"
    # 盘面仍是残留可核
    post = face(c)[phys]
    assert post["kind"] == "残留", "取消后盘面应仍残留"
    assert post["payload"] == face_pre["payload"], "残留内容不得被清"
    # 备块空闲不加回
    spare_post = sum(1 for b in face(c).values() if b["kind"] == "备用")
    assert spare_post == spare_pre, "备块空闲不得因取消加回"

    # 迁迹记取消事件
    trail = c.get("/api/迁迹").json()
    assert any(t["kind"] == "取消" for t in trail), "迁迹应记取消事件"


def test_cancel_without_pending_fails_and_face_untouched(client):
    c = client
    # 清掉所有待擦：先执行一条再造一条再撤。简单起见：用一个不存在的 job id
    face_pre = face(c)
    job_id = 99999
    r = c.post("/api/擦除/取消", json={"job_id": job_id})
    assert r.status_code == 409
    assert "没有这条待擦行" in r.text
    assert face(c) == face_pre, "误点取消盘面不得动"
    rec = cancels(c)[0]
    assert rec["kind"] == "误取" and rec["verdict"] == "失败"
    assert rec["mis_target_check"] == "盘面不动"


def test_cancel_then_execute_cancelled_job_not_fake_success(client):
    c = client
    job = make_pending(c, lba=1)
    r = c.post("/api/擦除/取消", json={"job_id": job["id"]})
    assert r.status_code == 200
    # 取消后再点执行：已取消号不得假成功
    r2 = c.post("/api/擦除/执行", json={"job_id": job["id"]})
    assert r2.status_code == 404, "已取消号执行应 404，不得假成功"


def test_non_pending_cancel_fails(client):
    c = client
    # 执行一条待擦成为已擦，再对它点取消
    job = make_pending(c, lba=2)
    c.post("/api/擦除/执行", json={"job_id": job["id"]})
    face_pre = face(c)
    r = c.post("/api/擦除/取消", json={"job_id": job["id"]})
    assert r.status_code == 409
    assert face(c) == face_pre


def test_side_card_pending_not_deleted_by_main_cancel(client):
    c = client
    # 到副卡造一条待擦，切回主卡，再取消不存在的 job —— 不应误删副卡
    media = c.get("/api/介质").json()
    main_id = [m["id"] for m in media if m["active"] == "是"][0]
    side = [m for m in media if m["id"] != main_id][0]
    c.post("/api/介质/切换", json={"media_id": side["id"]})
    make_pending(c, lba=0)  # 副卡待擦
    side_pending = pend_phys(c)
    assert side_pending
    c.post("/api/介质/切换", json={"media_id": main_id})
    # 主卡取消不存在号，副卡队列不应变
    r = c.post("/api/擦除/取消", json={"job_id": 1})
    assert r.status_code in (409, 404)
    c.post("/api/介质/切换", json={"media_id": side["id"]})
    assert pend_phys(c) == side_pending, "副卡待擦不得被主卡取消误删"


def test_cancel_record_has_three_grid(client):
    c = client
    job = make_pending(c, lba=0)
    r = c.post("/api/擦除/取消", json={"job_id": job["id"]})
    assert r.status_code == 200
    rec = cancels(c)[0]
    # 取消联调总核四格并排：取消前行态、取消后队列表有无、取消后盘面态、备块空闲
    assert rec["row_state_pre"] == "待擦"
    assert rec["queue_post_has"] == 0, "取消后队列表应在"
    assert rec["block_kind_post"] == "残留"
    assert rec["spare_free_delta"] == 0, "备块空闲差应为〇"
    # 三件旁证可同时支撑删队或盘面可核
    assert rec["verdict"] == "成功" and rec["same_side"].startswith("删队")

    # 核读刷新不得把已取消画成已擦备用成功
    c.post("/api/核读/刷新", json={})
    verify = c.get("/api/核读").json()
    target = job["phys_no"]
    proj = [v for v in verify if f"物{target}" in v["projection"]]
    assert proj, "核读应能按物理号读到已取消号"
    assert any("残留" in v["projection"] for v in proj), "核读不得把已取消画成备用"
    assert not any("备用" in v["projection"] for v in proj), "已取消号核读不得显示备用"
    # 已取消号仍应是残留，不该在核读里表现为备用
    assert face(c)[target]["kind"] == "残留"


def test_cancel_pin_same_request_reads_queue_and_face(client):
    c = client
    job = make_pending(c, lba=0)
    c.post("/api/擦除/取消", json={"job_id": job["id"]})
    pin = c.get("/api/擦除/取消对拍").json()
    assert pin["queue_has_target"] is False, "对拍：队列表无该号"
    assert pin["face_target"]["kind"] == "残留", "对拍：盘面仍残留"
    assert pin["face_ok"] is True


def test_cancel_record_readable_after_restart(client, tmp_path, monkeypatch):
    c = client
    job = make_pending(c, lba=0)
    c.post("/api/擦除/取消", json={"job_id": job["id"]})
    n_before = len(cancels(c))
    assert n_before >= 1
    # 新建 client（同库文件）重开读取消记
    from fastapi.testclient import TestClient
    import app.main as main
    c2 = TestClient(main.app)
    recs = c2.get("/api/擦除/取消记").json()
    assert len(recs) >= n_before


def test_consecutive_cancels_second_not_flipped(client):
    """连续取消两条待擦，第二条不得翻听（仍听删队）。"""
    c = client
    job1 = make_pending(c, lba=0)
    r1 = c.post("/api/擦除/取消", json={"job_id": job1["id"]})
    assert r1.status_code == 200 and r1.json()["authority"] == "听删队"
    job2 = make_pending(c, lba=1)
    r2 = c.post("/api/擦除/取消", json={"job_id": job2["id"]})
    assert r2.status_code == 200 and r2.json()["authority"] == "听删队"
    recs = cancels(c)
    assert recs[0]["authority"] == "听删队" and recs[1]["authority"] == "听删队"


def test_red_line_face_already_spare_while_queue_pending(client):
    """红线：盘面已被别路径擦成备用，队列表却仍挂着待擦。
    取消必须失败，且不得只删队列表假装完成。"""
    c = client
    job = make_pending(c, lba=0)
    phys = job["phys_no"]
    # 绕过 API 直接把盘面块改成备用（模拟别路径已擦）
    import app.db as dbmod
    with dbmod.db() as conn:
        conn.execute(
            "UPDATE blocks SET kind='备用', payload='', soft_hits=0 WHERE phys_no=?",
            (phys,),
        )
    face_pre = face(c)[phys]
    assert face_pre["kind"] == "备用"
    r = c.post("/api/擦除/取消", json={"job_id": job["id"]})
    assert r.status_code == 409, "盘面已备用时取消必须失败"
    # 队列表不得被删（不允许只删队假装取消）
    assert phys in pend_phys(c), "红线情形下队列表必须仍在"
    rec = cancels(c)[0]
    assert rec["verdict"] == "失败"
    assert rec["queue_post_has"] == 1
    assert rec["block_kind_post"] == "备用"
    assert "不一致" in rec["same_side"] or "拒绝" in rec["mis_target_check"]


def test_half_cut_cancel_rolls_back_to_pre(client, monkeypatch):
    """取消半截失败：整笔回退到取消前（行态、块态、备块水位同回）。"""
    c = client
    job = make_pending(c, lba=0)
    phys = job["phys_no"]
    face_pre = face(c)[phys]
    spare_pre = sum(1 for b in face(c).values() if b["kind"] == "备用")
    queue_ids_pre = [j["id"] for j in qlist(c)]

    import app.services.remap as remap
    real_trail = remap._trail
    calls = {"n": 0}

    def boom(*a, **k):
        calls["n"] += 1
        raise RuntimeError("模拟半截失败")

    monkeypatch.setattr(remap, "_trail", boom)
    r = c.post("/api/擦除/取消", json={"job_id": job["id"]})
    assert r.status_code == 409, r.text
    monkeypatch.setattr(remap, "_trail", real_trail)

    # 回退到取消前：行还在、块态不变、备块水位不变
    assert [j["id"] for j in qlist(c)] == queue_ids_pre, "半截回退后队列表应回取消前"
    assert phys in pend_phys(c)
    assert face(c)[phys] == face_pre, "半截回退后盘面应回取消前"
    assert sum(1 for b in face(c).values() if b["kind"] == "备用") == spare_pre
    rec = cancels(c)[0]
    assert rec["verdict"] == "失败" and rec["mis_target_check"] == "半截回退"


def test_page_has_cancel_button_and_ordered_sections():
    """缺取消钮时对拍先红：擦除页必须有取消钮，且页序擦除/盘面/备块/迁迹/核读，
    中途不得插入执行钮冒充取消。"""
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "Erase.jsx"
    text = src.read_text(encoding="utf-8")
    assert "取消" in text, "擦除页缺取消钮——对拍应先红"
    assert 'onClick={() => cancel(r.id)}' in text, "取消钮未绑定 cancel"
    assert 'onClick={() => run(r.id)}' in text, "执行钮应存在且与取消分开"
    # 页序：擦除队 → 盘面 → 备块 → 迁迹 → 核读
    order = [
        text.index("擦除队"),
        text.index("盘面（同号）"),
        text.index("备块空闲拓印"),
        text.index("迁迹·取消事件"),
        text.index("核读（同号）"),
    ]
    assert order == sorted(order), "同屏段序应为：擦除队/盘面/备块/迁迹/核读"


def test_cancelled_job_id_never_reused(client):
    """取消删行后，新待擦不得复用被删 id；否则取消后再点执行会假成功。"""
    c = client
    j1 = make_pending(c, lba=0)
    old_id = j1["id"]
    assert c.post("/api/擦除/取消", json={"job_id": old_id}).status_code == 200
    j2 = make_pending(c, lba=1)
    assert j2["id"] != old_id, "新行不得复用被取消的 id"
    # 再点执行旧 id 必须 404
    r = c.post("/api/擦除/执行", json={"job_id": old_id})
    assert r.status_code == 404
