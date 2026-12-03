from __future__ import annotations
from fastapi import HTTPException
from app.services.common import now_iso, row_dict


def rules_one(conn):
    row = conn.execute("SELECT * FROM block_rules ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise HTTPException(500, "块规未初始化")
    return row


def media_one(conn):
    row = conn.execute("SELECT * FROM media WHERE active='是' ORDER BY id LIMIT 1").fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM media ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise HTTPException(404, "还没有介质")
    return row


def list_media(conn) -> list[dict]:
    return [row_dict(r) for r in conn.execute("SELECT * FROM media ORDER BY id").fetchall()]


def set_active(conn, media_id: int) -> dict:
    row = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "介质不在")
    conn.execute("UPDATE media SET active='否'")
    conn.execute("UPDATE media SET active='是' WHERE id=?", (media_id,))
    return row_dict(conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone())


def retire_media(conn, media_id: int) -> dict:
    row = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "介质不在")
    inflight = conn.execute(
        "SELECT COUNT(*) AS n FROM map_rows WHERE media_id=? AND align='错位'",
        (media_id,),
    ).fetchone()["n"]
    residual = conn.execute(
        "SELECT COUNT(*) AS n FROM blocks WHERE media_id=? AND kind='残留'",
        (media_id,),
    ).fetchone()["n"]
    if inflight or residual:
        raise HTTPException(409, "还有错位或残留，不能撤卡")
    if row["active"] == "是":
        other = conn.execute(
            "SELECT id FROM media WHERE id<>? ORDER BY id LIMIT 1",
            (media_id,),
        ).fetchone()
        if other is None:
            raise HTTPException(409, "最后一张卡不能撤")
        conn.execute("UPDATE media SET active='否' WHERE id=?", (media_id,))
        conn.execute("UPDATE media SET active='是' WHERE id=?", (other["id"],))
    conn.execute("DELETE FROM verify_proj WHERE media_id=?", (media_id,))
    conn.execute("DELETE FROM erase_jobs WHERE media_id=?", (media_id,))
    conn.execute("DELETE FROM trail_events WHERE media_id=?", (media_id,))
    conn.execute("DELETE FROM io_log WHERE media_id=?", (media_id,))
    conn.execute("DELETE FROM map_rows WHERE media_id=?", (media_id,))
    conn.execute("DELETE FROM blocks WHERE media_id=?", (media_id,))
    conn.execute("DELETE FROM media WHERE id=?", (media_id,))
    return {"id": media_id, "result": "已撤"}


def map_of(conn, media_id: int, lba: int):
    return conn.execute(
        "SELECT * FROM map_rows WHERE media_id=? AND lba=?",
        (media_id, lba),
    ).fetchone()


def block_at(conn, media_id: int, phys_no: int):
    return conn.execute(
        "SELECT * FROM blocks WHERE media_id=? AND phys_no=?",
        (media_id, phys_no),
    ).fetchone()


def pick_spare(conn, media_id: int):
    rules = rules_one(conn)
    order = "ASC" if rules["pick"] == "最小空闲号" else "DESC"
    return conn.execute(
        f"SELECT * FROM blocks WHERE media_id=? AND kind='备用' ORDER BY phys_no {order} LIMIT 1",
        (media_id,),
    ).fetchone()


def _log(conn, media_id: int, op: str, lba: int, phys_no, payload: str, result: str) -> None:
    conn.execute(
        "INSERT INTO io_log(media_id, op, lba, phys_no, payload, result, at) VALUES (?,?,?,?,?,?,?)",
        (media_id, op, lba, phys_no, payload, result, now_iso()),
    )


def _trail(conn, media_id: int, kind: str, lba, from_phys, to_phys, detail: str) -> None:
    conn.execute(
        "INSERT INTO trail_events(media_id, kind, lba, from_phys, to_phys, detail, at) VALUES (?,?,?,?,?,?,?)",
        (media_id, kind, lba, from_phys, to_phys, detail, now_iso()),
    )


def _proj(conn, media_id: int, kind: str, ref_id, projection: str) -> None:
    conn.execute(
        "INSERT INTO verify_proj(media_id, kind, ref_id, projection, at) VALUES (?,?,?,?,?)",
        (media_id, kind, ref_id, projection, now_iso()),
    )


def _queue_erase(conn, media_id: int, phys_no: int) -> None:
    rules = rules_one(conn)
    if rules["scrub"] == "立刻擦":
        conn.execute(
            "UPDATE blocks SET kind='备用', payload='', soft_hits=0, wear=wear+1 WHERE media_id=? AND phys_no=?",
            (media_id, phys_no),
        )
        conn.execute(
            "INSERT INTO erase_jobs(media_id, phys_no, state, at) VALUES (?,?,?,?)",
            (media_id, phys_no, "已擦", now_iso()),
        )
        _trail(conn, media_id, "擦除", None, phys_no, phys_no, "立刻擦")
    else:
        conn.execute(
            "INSERT INTO erase_jobs(media_id, phys_no, state, at) VALUES (?,?,?,?)",
            (media_id, phys_no, "待擦", now_iso()),
        )
        _trail(conn, media_id, "擦除", None, phys_no, None, "入队")


def read_view(conn, lba: int) -> dict:
    media = media_one(conn)
    mapped = map_of(conn, media["id"], lba)
    block = block_at(conn, media["id"], mapped["phys_no"])
    return {
        "media_id": media["id"],
        "lba": lba,
        "phys_no": mapped["phys_no"],
        "generation": mapped["generation"],
        "align": mapped["align"],
        "kind": block["kind"],
        "payload": block["payload"],
        "wear": block["wear"],
        "soft_hits": block["soft_hits"],
    }


def read_lba(conn, lba: int, soft: bool = False) -> dict:
    media = media_one(conn)
    mapped = map_of(conn, media["id"], lba)
    if mapped is None:
        raise HTTPException(404, "逻辑号不在盘上")
    block = block_at(conn, media["id"], mapped["phys_no"])
    if soft and block is not None and block["kind"] != "已坏":
        soft_hits = block["soft_hits"] + 1
        conn.execute("UPDATE blocks SET soft_hits=? WHERE id=?", (soft_hits, block["id"]))
        limit = rules_one(conn)["soft_limit"]
        if soft_hits >= limit:
            conn.execute("UPDATE blocks SET kind='已坏' WHERE id=?", (block["id"],))
            _trail(conn, media["id"], "软错转硬", lba, block["phys_no"], None, f"累计{soft_hits}")
            _log(conn, media["id"], "读", lba, block["phys_no"], block["payload"], "软错转硬")
            return read_view(conn, lba)
        _log(conn, media["id"], "读", lba, block["phys_no"], block["payload"], f"软错{soft_hits}")
        return {**read_view(conn, lba), "soft_hits": soft_hits, "result": "软错"}
    _log(conn, media["id"], "读", lba, mapped["phys_no"], block["payload"] if block else "", "读出")
    return read_view(conn, lba)


def write_lba(conn, lba: int, payload: str, cut: bool) -> dict:
    media = media_one(conn)
    if media["frozen"] == "是" and not cut:
        mapped = map_of(conn, media["id"], lba)
        block = block_at(conn, media["id"], mapped["phys_no"]) if mapped else None
        if block and block["kind"] == "已坏":
            raise HTTPException(409, "映射已冻结，拒迁")
    mapped = map_of(conn, media["id"], lba)
    if mapped is None:
        raise HTTPException(404, "逻辑号不在盘上")
    block = block_at(conn, media["id"], mapped["phys_no"])
    if block is None:
        raise HTTPException(404, "映射指向的物理块不在")
    rules = rules_one(conn)
    wear_force = block["wear"] >= rules["wear_limit"] and block["kind"] == "在用"
    need_move = cut or block["kind"] == "已坏" or wear_force
    if need_move:
        spare = pick_spare(conn, media["id"])
        if spare is None:
            if rules["exhausted"] == "挤掉最大逻辑号" and not cut:
                victim = conn.execute(
                    "SELECT * FROM map_rows WHERE media_id=? ORDER BY lba DESC LIMIT 1",
                    (media["id"],),
                ).fetchone()
                if victim and victim["lba"] != lba:
                    vblock = block_at(conn, media["id"], victim["phys_no"])
                    conn.execute(
                        "UPDATE blocks SET kind='备用', payload='', soft_hits=0 WHERE id=?",
                        (vblock["id"],),
                    )
                    conn.execute("DELETE FROM map_rows WHERE id=?", (victim["id"],))
                    _trail(conn, media["id"], "挤号", victim["lba"], victim["phys_no"], None, "耗尽挤号")
                    spare = pick_spare(conn, media["id"])
            if spare is None:
                _log(conn, media["id"], "写", lba, block["phys_no"], payload, "备块已尽")
                raise HTTPException(409, "备块已尽，映射未改")
        old_phys = block["phys_no"]
        if cut:
            conn.execute("UPDATE blocks SET payload=? WHERE id=?", (payload, block["id"]))
            if block["kind"] == "在用":
                conn.execute("UPDATE blocks SET kind='残留' WHERE id=?", (block["id"],))
            conn.execute(
                "UPDATE blocks SET kind='落空', payload='' WHERE id=?",
                (spare["id"],),
            )
            conn.execute(
                "UPDATE map_rows SET phys_no=?, generation=generation+1, align='错位' WHERE id=?",
                (spare["phys_no"], mapped["id"]),
            )
            _log(conn, media["id"], "写", lba, spare["phys_no"], payload, "半截")
            _trail(conn, media["id"], "半截", lba, old_phys, spare["phys_no"], "映射指空")
            _proj(conn, media["id"], "半截", lba, f"物{old_phys}有字节·物{spare['phys_no']}空")
            if block["kind"] in ("在用", "残留", "已坏"):
                _queue_erase(conn, media["id"], old_phys)
        else:
            conn.execute(
                "UPDATE blocks SET kind='在用', payload=?, wear=wear+1, soft_hits=0 WHERE id=?",
                (payload, spare["id"]),
            )
            if block["kind"] == "在用":
                conn.execute("UPDATE blocks SET kind='残留' WHERE id=?", (block["id"],))
                _queue_erase(conn, media["id"], old_phys)
            elif block["kind"] == "已坏":
                pass
            conn.execute(
                "UPDATE map_rows SET phys_no=?, generation=generation+1, align='对齐' WHERE id=?",
                (spare["phys_no"], mapped["id"]),
            )
            why = "磨损先迁" if wear_force and block["kind"] != "已坏" else "迁写"
            _log(conn, media["id"], "写", lba, spare["phys_no"], payload, why)
            _trail(conn, media["id"], why, lba, old_phys, spare["phys_no"], payload)
            _proj(conn, media["id"], "映射", lba, f"逻{lba}→物{spare['phys_no']}")
    else:
        conn.execute(
            "UPDATE blocks SET kind='在用', payload=?, wear=wear+1 WHERE id=?",
            (payload, block["id"]),
        )
        conn.execute("UPDATE map_rows SET align='对齐' WHERE id=?", (mapped["id"],))
        _log(conn, media["id"], "写", lba, block["phys_no"], payload, "直写")
    return read_view(conn, lba)


def verify_readback(conn, lba: int) -> dict:
    view = read_lba(conn, lba, soft=False)
    media = media_one(conn)
    ok = view["align"] == "对齐" and view["payload"] != ""
    _proj(conn, media["id"], "读回", lba, "通过" if ok else "失败")
    if not ok and view["align"] == "错位":
        return {**view, "verify": "失败"}
    return {**view, "verify": "通过" if ok else "失败"}


def mark_bad(conn, phys_no: int) -> dict:
    media = media_one(conn)
    block = block_at(conn, media["id"], phys_no)
    if block is None:
        raise HTTPException(404, "物理块不在")
    if block["kind"] == "已坏":
        raise HTTPException(409, "这块已经是坏块")
    conn.execute("UPDATE blocks SET kind='已坏' WHERE id=?", (block["id"],))
    _trail(conn, media["id"], "标坏", None, phys_no, None, f"软错{block['soft_hits']}")
    return row_dict(block_at(conn, media["id"], phys_no))


def clear_soft(conn, phys_no: int) -> dict:
    media = media_one(conn)
    block = block_at(conn, media["id"], phys_no)
    if block is None:
        raise HTTPException(404, "物理块不在")
    conn.execute("UPDATE blocks SET soft_hits=0 WHERE id=?", (block["id"],))
    _trail(conn, media["id"], "软错清零", None, phys_no, None, "")
    return row_dict(block_at(conn, media["id"], phys_no))


def set_frozen(conn, frozen: bool) -> dict:
    media = media_one(conn)
    conn.execute(
        "UPDATE media SET frozen=? WHERE id=?",
        ("是" if frozen else "否", media["id"]),
    )
    return row_dict(conn.execute("SELECT * FROM media WHERE id=?", (media["id"],)).fetchone())


def face(conn) -> list[dict]:
    media = media_one(conn)
    blocks = conn.execute(
        "SELECT * FROM blocks WHERE media_id=? ORDER BY phys_no",
        (media["id"],),
    ).fetchall()
    maps = conn.execute(
        "SELECT lba, phys_no, align, generation FROM map_rows WHERE media_id=?",
        (media["id"],),
    ).fetchall()
    by_phys = {m["phys_no"]: m for m in maps}
    out = []
    for block in blocks:
        pointed = by_phys.get(block["phys_no"])
        out.append({
            "phys_no": block["phys_no"],
            "kind": block["kind"],
            "payload": block["payload"],
            "wear": block["wear"],
            "soft_hits": block["soft_hits"],
            "lba": pointed["lba"] if pointed else None,
            "align": pointed["align"] if pointed else "",
            "generation": pointed["generation"] if pointed else None,
        })
    return out


def list_bad(conn) -> list[dict]:
    media = media_one(conn)
    rows = conn.execute(
        "SELECT * FROM blocks WHERE media_id=? AND kind='已坏' ORDER BY phys_no",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def list_spare(conn) -> list[dict]:
    media = media_one(conn)
    rows = conn.execute(
        "SELECT * FROM blocks WHERE media_id=? AND kind IN ('备用','落空') ORDER BY phys_no",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def list_map(conn) -> list[dict]:
    media = media_one(conn)
    rows = conn.execute(
        "SELECT * FROM map_rows WHERE media_id=? ORDER BY lba",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def list_inflight(conn) -> list[dict]:
    media = media_one(conn)
    rows = conn.execute(
        "SELECT * FROM map_rows WHERE media_id=? AND align='错位' ORDER BY lba",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def list_wear(conn) -> list[dict]:
    media = media_one(conn)
    rows = conn.execute(
        "SELECT phys_no, kind, wear, soft_hits, payload FROM blocks WHERE media_id=? ORDER BY wear DESC, phys_no",
        (media["id"],),
    ).fetchall()
    limit = rules_one(conn)["wear_limit"]
    return [{**row_dict(r), "wear_limit": limit} for r in rows]


def list_erase(conn) -> list[dict]:
    media = media_one(conn)
    rows = conn.execute(
        "SELECT * FROM erase_jobs WHERE media_id=? ORDER BY id DESC LIMIT 80",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def _block_of(conn, media_id: int, phys_no: int):
    return conn.execute(
        "SELECT * FROM blocks WHERE media_id=? AND phys_no=?",
        (media_id, phys_no),
    ).fetchone()


def _spare_free_count(conn, media_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) AS n FROM blocks WHERE media_id=? AND kind='备用'",
        (media_id,),
    ).fetchone()["n"]


def _job_of(conn, media_id: int, job_id: int):
    return conn.execute(
        "SELECT * FROM erase_jobs WHERE id=? AND media_id=?",
        (job_id, media_id),
    ).fetchone()


def _job_row_for_phys(conn, media_id: int, phys_no: int):
    return conn.execute(
        "SELECT * FROM erase_jobs WHERE media_id=? AND phys_no=? AND state='待擦' ORDER BY id DESC LIMIT 1",
        (media_id, phys_no),
    ).fetchone()


def cancel_erase(conn, job_id: int) -> dict:
    """取消一条待擦行。听删队：成功后该行从擦除队消失，盘面可仍是残留，
    备块空闲计数不加回，迁迹只记取消事件。守住红线：若盘面已被别路径擦成
    备用（盘面已备用而队列表仍有待擦），取消必须失败并把盘面拉回残留可核态，
    禁止只删队列表假装取消完成。"""
    media = media_one(conn)
    media_id = media["id"]
    now = now_iso()

    # 取取消前态（同一事务内，行态与块态一次抓齐，不隔屏不拖延）
    job = _job_of(conn, media_id, job_id)

    # 无待擦误点：行不存在或已非待擦 → 失败且盘面不动
    if job is None:
        free_pre = _spare_free_count(conn, media_id)
        digest_pre = _face_digest(conn, media_id)
        digest_post = _face_digest(conn, media_id)
        record = {
            "media_id": media_id,
            "job_id": job_id,
            "phys_no": -1,
            "kind": "误取",
            "authority": "听删队",
            "row_state_pre": "无此行",
            "block_kind_pre": "-",
            "block_payload_pre": "",
            "block_wear_pre": 0,
            "spare_free_pre": free_pre,
            "spare_pre_marks": _spare_free_marks(conn, media_id),
            "queue_pre_has": 0,
            "row_state_post": "无此行",
            "queue_post_has": 0,
            "block_kind_post": "-",
            "block_payload_post": "",
            "block_wear_post": 0,
            "spare_free_post": free_pre,
            "spare_post_marks": _spare_free_marks(conn, media_id),
            "spare_free_delta": 0,
            "verdict": "失败",
            "receipt": "失败",
            "mis_target_check": "盘面不动" if digest_pre == digest_post else "盘面变动",
            "same_side": "〇",
            "note": "误点取消：队列表无此行，盘面摘要前后一致" if digest_pre == digest_post else "误点取消：队列表无此行",
            "at": now,
        }
        _insert_cancel_record(conn, record)
        raise HTTPException(409, "没有这条待擦行，取消失败且盘面未动")

    if job["state"] != "待擦":
        free_pre = _spare_free_count(conn, media_id)
        block = _block_of(conn, media_id, job["phys_no"])
        digest_pre = _face_digest(conn, media_id)
        digest_post = _face_digest(conn, media_id)
        record = {
            "media_id": media_id,
            "job_id": job_id,
            "phys_no": job["phys_no"],
            "kind": "误取",
            "authority": "听删队",
            "row_state_pre": job["state"],
            "block_kind_pre": block["kind"] if block else "-",
            "block_payload_pre": block["payload"] if block else "",
            "block_wear_pre": block["wear"] if block else 0,
            "spare_free_pre": free_pre,
            "spare_pre_marks": _spare_free_marks(conn, media_id),
            "queue_pre_has": 1,
            "row_state_post": job["state"],
            "queue_post_has": 1,
            "block_kind_post": block["kind"] if block else "-",
            "block_payload_post": block["payload"] if block else "",
            "block_wear_post": block["wear"] if block else 0,
            "spare_free_post": free_pre,
            "spare_post_marks": _spare_free_marks(conn, media_id),
            "spare_free_delta": 0,
            "verdict": "失败",
            "receipt": "失败",
            "mis_target_check": "盘面不动" if digest_pre == digest_post else "盘面变动",
            "same_side": "〇",
            "note": f"误点取消：该行已{job['state']}，盘面摘要前后一致" if digest_pre == digest_post else f"误点取消：该行已{job['state']}",
            "at": now,
        }
        _insert_cancel_record(conn, record)
        raise HTTPException(409, "这条不是待擦，取消失败")

    phys_no = job["phys_no"]
    block_pre = _block_of(conn, media_id, phys_no)
    block_kind_pre = block_pre["kind"] if block_pre else "-"
    block_payload_pre = block_pre["payload"] if block_pre else ""
    block_wear_pre = block_pre["wear"] if block_pre else 0
    free_pre = _spare_free_count(conn, media_id)
    # 取消前备块空闲拓印：按物理号列出，用于同屏核对与规则对拍
    free_pre_marks = _spare_free_marks(conn, media_id)
    digest_pre = _face_digest(conn, media_id)

    # 红线守卫：盘面已被别路径擦成备用，队列表却还挂着这行待擦
    if block_kind_pre == "备用":
        _trail(conn, media_id, "取消", None, phys_no, None, "盘面已备用，取消失败")
        record = {
            "media_id": media_id,
            "job_id": job_id,
            "phys_no": phys_no,
            "kind": "待擦取消",
            "authority": "听删队",
            "row_state_pre": job["state"],
            "block_kind_pre": block_kind_pre,
            "block_payload_pre": block_payload_pre,
            "block_wear_pre": block_wear_pre,
            "spare_free_pre": free_pre,
            "spare_pre_marks": free_pre_marks,
            "queue_pre_has": 1,
            "row_state_post": job["state"],
            "queue_post_has": 1,
            "block_kind_post": block_kind_pre,
            "block_payload_post": block_payload_pre,
            "block_wear_post": block_wear_pre,
            "spare_free_post": free_pre,
            "spare_post_marks": free_pre_marks,
            "spare_free_delta": 0,
            "verdict": "失败",
            "receipt": "失败",
            "mis_target_check": "盘面已备用，拒绝假取消",
            "same_side": f"队列表有·盘面{block_kind_pre}·不一致",
            "note": "队列表有待擦，但盘面已是备用，取消失败",
            "at": now,
        }
        _insert_cancel_record(conn, record)
        raise HTTPException(409, "盘面已被擦成备用，取消失败（禁止只删队伍假装取消）")

    # 盘面必须残留可核：有块、有内容、且不是已备用。不满足就不删队。
    if block_pre is None or block_payload_pre == "" or block_kind_pre == "备用":
        _trail(conn, media_id, "取消", None, phys_no, None, "盘面不残留可核，取消失败")
        record = {
            "media_id": media_id,
            "job_id": job_id,
            "phys_no": phys_no,
            "kind": "待擦取消",
            "authority": "听删队",
            "row_state_pre": job["state"],
            "block_kind_pre": block_kind_pre,
            "block_payload_pre": block_payload_pre,
            "block_wear_pre": block_wear_pre,
            "spare_free_pre": free_pre,
            "spare_pre_marks": free_pre_marks,
            "queue_pre_has": 1,
            "row_state_post": job["state"],
            "queue_post_has": 1,
            "block_kind_post": block_kind_pre,
            "block_payload_post": block_payload_pre,
            "block_wear_post": block_wear_pre,
            "spare_free_post": free_pre,
            "spare_post_marks": free_pre_marks,
            "spare_free_delta": 0,
            "verdict": "失败",
            "receipt": "失败",
            "mis_target_check": "盘面不残留可核，拒绝假取消",
            "same_side": f"队列表有·盘面{block_kind_pre}·不一致",
            "note": f"盘面{block_kind_pre}·内容{block_payload_pre or '空'}，不构成残留可核，取消未删队",
            "at": now,
        }
        _insert_cancel_record(conn, record)
        raise HTTPException(409, "盘面不构成残留可核，取消失败且队列表未删")

    # 半截水位取消：先落 SAVEPOINT，后续任何异常整笔回退到取消前。
    conn.execute("SAVEPOINT cancel_erase")
    try:
        # 听删队：删掉该待擦行，盘面残留不动。
        conn.execute("DELETE FROM erase_jobs WHERE id=? AND media_id=?", (job_id, media_id))
        # 迁迹记取消事件（取消与听法同侧）。
        _trail(conn, media_id, "取消", None, phys_no, None, f"撤待擦·听删队·盘面{block_kind_pre}")
    except HTTPException:
        raise
    except Exception:
        conn.execute("ROLLBACK TO cancel_erase")
        conn.execute("RELEASE cancel_erase")
        record = {
            "media_id": media_id,
            "job_id": job_id,
            "phys_no": phys_no,
            "kind": "待擦取消",
            "authority": "听删队",
            "row_state_pre": job["state"],
            "block_kind_pre": block_kind_pre,
            "block_payload_pre": block_payload_pre,
            "block_wear_pre": block_wear_pre,
            "spare_free_pre": free_pre,
            "spare_pre_marks": free_pre_marks,
            "queue_pre_has": 1,
            "row_state_post": "待擦",
            "queue_post_has": 1,
            "block_kind_post": block_kind_pre,
            "block_payload_post": block_payload_pre,
            "block_wear_post": block_wear_pre,
            "spare_free_post": free_pre,
            "spare_post_marks": free_pre_marks,
            "spare_free_delta": 0,
            "verdict": "失败",
            "receipt": "失败",
            "mis_target_check": "半截回退",
            "same_side": f"队列表有·盘面{block_kind_pre}",
            "note": "取消半截失败，回退到取消前",
            "at": now_iso(),
        }
        _insert_cancel_record(conn, record)
        raise HTTPException(409, "取消半截失败，已回退到取消前")

    conn.execute("RELEASE cancel_erase")

    # 取消后态：同一事务同一请求内立刻抓齐
    block_post = _block_of(conn, media_id, phys_no)
    free_post = _spare_free_count(conn, media_id)
    free_post_marks = _spare_free_marks(conn, media_id)
    queue_post = _job_row_for_phys(conn, media_id, phys_no)
    digest_post = _face_digest(conn, media_id)
    face_unchanged = digest_pre == digest_post

    # 同号对拍裁决：只支持 删队仍残留 / 盘面必须残留可核 之一
    if block_post is None:
        verdict = "失败"
        receipt = "失败"
        same_side = "盘面块不在"
        note = "取消后同号块不在，无法残留可核"
    elif block_post["kind"] == "备用":
        verdict = "失败"
        receipt = "失败"
        same_side = "盘面备用"
        note = "取消后盘面已备用，与听删队残留可核不符"
    else:
        if queue_post is not None:
            verdict = "失败"
            receipt = "失败"
            same_side = "队列表仍有"
            note = "取消后队列表仍有该号待擦，删队未成"
        else:
            verdict = "成功"
            receipt = "成功"
            same_side = f"删队·盘面{block_post['kind']}可核"
            note = f"听删队成功：该行出队，盘面{block_post['kind']}可核，备块空闲{free_pre}→{free_post}"

    record = {
        "media_id": media_id,
        "job_id": job_id,
        "phys_no": phys_no,
        "kind": "待擦取消",
        "authority": "听删队",
        "row_state_pre": job["state"],
        "block_kind_pre": block_kind_pre,
        "block_payload_pre": block_payload_pre,
        "block_wear_pre": block_wear_pre,
        "spare_free_pre": free_pre,
        "spare_pre_marks": free_pre_marks,
        "queue_pre_has": 1,
        "row_state_post": "已取消" if verdict == "成功" else job["state"],
        "queue_post_has": 1 if queue_post is not None else 0,
        "block_kind_post": block_post["kind"] if block_post else "-",
        "block_payload_post": block_post["payload"] if block_post else "",
        "block_wear_post": block_post["wear"] if block_post else 0,
        "spare_free_post": free_post,
        "spare_post_marks": free_post_marks,
        "spare_free_delta": free_post - free_pre,
        "verdict": verdict,
        "receipt": receipt,
        "mis_target_check": "盘面摘要前后一致" if face_unchanged else "盘面摘要前后不一致",
        "same_side": same_side,
        "note": note,
        "at": now,
    }
    record_id = _insert_cancel_record(conn, record)

    if verdict != "成功":
        raise HTTPException(409, note)

    # 取消后再点执行不得对已取消号假成功：该 job 已从队列表删掉，run_erase 会 404。
    # 副卡待擦不被主卡取消误删：删队与取块都带 media_id。
    return {
        "job_id": job_id,
        "media_id": media_id,
        "phys_no": phys_no,
        "result": "已取消",
        "authority": "听删队",
        "queue_has": False,
        "face_kind": block_post["kind"] if block_post else "-",
        "spare_free_pre": free_pre,
        "spare_free_post": free_post,
        "spare_free_delta": free_post - free_pre,
        "record_id": record_id,
    }


def _face_digest(conn, media_id: int) -> str:
    """盘面摘要：物理号/态/内容/磨损/软错的紧凑拼串，用于同请求前后对拍。"""
    rows = conn.execute(
        "SELECT phys_no, kind, payload, wear, soft_hits FROM blocks WHERE media_id=? ORDER BY phys_no",
        (media_id,),
    ).fetchall()
    return "|".join(f"{r['phys_no']}:{r['kind']}:{r['payload']}:{r['wear']}:{r['soft_hits']}" for r in rows)


def _spare_free_marks(conn, media_id: int) -> str:
    rows = conn.execute(
        "SELECT phys_no FROM blocks WHERE media_id=? AND kind='备用' ORDER BY phys_no",
        (media_id,),
    ).fetchall()
    return ",".join(str(r["phys_no"]) for r in rows)


def _insert_cancel_record(conn, record: dict) -> int:
    cols = [
        "media_id", "job_id", "phys_no", "kind", "authority",
        "row_state_pre", "block_kind_pre", "block_payload_pre", "block_wear_pre",
        "spare_free_pre", "spare_pre_marks", "queue_pre_has",
        "row_state_post", "queue_post_has", "block_kind_post", "block_payload_post",
        "block_wear_post", "spare_free_post", "spare_post_marks", "spare_free_delta",
        "verdict", "receipt", "mis_target_check", "same_side", "note", "at",
    ]
    int_cols = {
        "media_id", "job_id", "phys_no", "queue_pre_has", "queue_post_has",
        "spare_free_pre", "spare_free_post", "spare_free_delta",
        "block_wear_pre", "block_wear_post",
    }
    values = [record.get(c, 0 if c in int_cols else "") for c in cols]
    placeholders = ",".join("?" for _ in cols)
    cur = conn.execute(
        f"INSERT INTO erase_cancels({','.join(cols)}) VALUES ({placeholders})",
        values,
    )
    return cur.lastrowid


def list_cancels(conn) -> list[dict]:
    media = media_one(conn)
    rows = conn.execute(
        "SELECT * FROM erase_cancels WHERE media_id=? ORDER BY id DESC LIMIT 80",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def cancel_pin(conn, job_id: int | None = None) -> dict:
    """取消后再钉：同一请求内刷新抓擦除队与盘面同号，禁止隔屏靠记忆。
    返回四格并排：取消前态来自最近一笔取消记、当前队列表有无、当前盘面态、备块空闲。"""
    media = media_one(conn)
    media_id = media["id"]
    queue = [row_dict(r) for r in conn.execute(
        "SELECT * FROM erase_jobs WHERE media_id=? AND state='待擦' ORDER BY id",
        (media_id,),
    ).fetchall()]
    cancels = [row_dict(r) for r in conn.execute(
        "SELECT * FROM erase_cancels WHERE media_id=? ORDER BY id DESC LIMIT 1",
        (media_id,),
    ).fetchall()]
    last = cancels[0] if cancels else None
    target_phys = None
    if job_id is not None:
        j = _job_of(conn, media_id, job_id)
        target_phys = j["phys_no"] if j else None
    if target_phys is None and last is not None and last["phys_no"] >= 0:
        target_phys = last["phys_no"]
    block = _block_of(conn, media_id, target_phys) if target_phys is not None else None
    block_map = [row_dict(b) for b in conn.execute(
        "SELECT phys_no, kind, payload, wear FROM blocks WHERE media_id=? ORDER BY phys_no",
        (media_id,),
    ).fetchall()]
    spare_free = _spare_free_count(conn, media_id)
    return {
        "media_id": media_id,
        "target_phys": target_phys,
        "cancel_pre": last,
        "queue_pending": queue,
        "queue_has_target": any(q["phys_no"] == target_phys for q in queue) if target_phys is not None else False,
        "face_target": row_dict(block),
        "spare_free": spare_free,
        "spare_free_marks": _spare_free_marks(conn, media_id),
        "blocks": block_map,
        "face_ok": (block["kind"] != "备用") if block is not None else False,
    }


def run_erase(conn, job_id: int) -> dict:
    media = media_one(conn)
    job = conn.execute(
        "SELECT * FROM erase_jobs WHERE id=? AND media_id=?",
        (job_id, media["id"]),
    ).fetchone()
    if job is None:
        raise HTTPException(404, "擦除行不在")
    if job["state"] != "待擦":
        raise HTTPException(409, "不是待擦")
    conn.execute(
        "UPDATE blocks SET kind='备用', payload='', soft_hits=0, wear=wear+1 WHERE media_id=? AND phys_no=?",
        (media["id"], job["phys_no"]),
    )
    conn.execute("UPDATE erase_jobs SET state='已擦', at=? WHERE id=?", (now_iso(), job_id))
    _trail(conn, media["id"], "擦除", None, job["phys_no"], job["phys_no"], "出队擦完")
    return row_dict(conn.execute("SELECT * FROM erase_jobs WHERE id=?", (job_id,)).fetchone())


def list_trail(conn) -> list[dict]:
    media = media_one(conn)
    rows = conn.execute(
        "SELECT * FROM trail_events WHERE media_id=? ORDER BY id DESC LIMIT 80",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def list_verify(conn) -> list[dict]:
    media = media_one(conn)
    rows = conn.execute(
        "SELECT * FROM verify_proj WHERE media_id=? ORDER BY id DESC LIMIT 80",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def refresh_verify(conn) -> list[dict]:
    media = media_one(conn)
    maps = list_map(conn)
    for row in maps:
        block = block_at(conn, media["id"], row["phys_no"])
        payload = block["payload"] if block else ""
        note = f"物{row['phys_no']}·{row['align']}·{payload or '空'}"
        _proj(conn, media["id"], "册面", row["lba"], note)
    # 无映射的残留块也要投影：取消待擦后该号为残留、已出队、无映射，
    # 核读必须能按物理号读到「残留可核」，不得缺失或被画成备用。
    mapped_phys = {row["phys_no"] for row in maps}
    residual = conn.execute(
        "SELECT * FROM blocks WHERE media_id=? AND kind='残留' ORDER BY phys_no",
        (media["id"],),
    ).fetchall()
    for block in residual:
        if block["phys_no"] in mapped_phys:
            continue
        note = f"物{block['phys_no']}·残留·{block['payload'] or '空'}"
        _proj(conn, media["id"], "册面", block["phys_no"], note)
    return list_verify(conn)
