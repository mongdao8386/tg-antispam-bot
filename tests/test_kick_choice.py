"""Admin xoá tay một người còn ở nhiều nhóm: hỏi xoá thêm ở nhóm nào.

Ca quan trọng:
  * người đó còn ở nhóm khác -> bot HỎI (nhắn riêng người vừa xoá, không được
    thì hỏi trong kênh manual logs), chưa xoá gì cả;
  * danh sách chỉ có nhóm họ ĐANG ở, tick sẵn hết; bỏ tick = giữ lại;
  * tick hết = y như trước (xoá ở mọi nhóm, kể cả xoá phòng trước);
    bỏ tick vài nhóm = chỉ mời ra ở nhóm còn tick, nhóm bỏ tick không đụng;
  * không ai bấm thì hết giờ làm theo ô đang tick; bấm tick thì gia hạn;
  * bấm hai lần / bấm trùng lúc hết giờ chỉ chạy MỘT lần;
  * người lạ không bấm được; bot khởi động lại giữa chừng vẫn còn câu hỏi;
  * không còn ở nhóm nào khác / công tắc tắt / lệnh /ban -> xoá ngay như cũ.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from telegram.constants import ChatMemberStatus as S
from telegram.constants import ChatType
from telegram.error import BadRequest, Forbidden

from antispam_bot import bot as B
from antispam_bot import control
from antispam_bot import kick_choice as K
from antispam_bot import log_channels as L
from antispam_bot.config import Config
from antispam_bot.storage import Storage

BOT_ID = 4242
OWNER = 1
ADMIN, ADMIN2 = 50, 51
SPAM = 777
A, C, D, E = -100111, -100222, -100333, -100444
LOG, MAN = -100900, -100902


# --- Phần thuần ---------------------------------------------------------------

def _cho(**kw):
    kw.setdefault("nhom", [(C, "Nhóm C"), (D, "Nhóm D")])
    kw.setdefault("chon", {C, D})
    return K.Cho(
        token="ab12cd34", chat_id=A, chat_title="Nhóm A", uid=SPAM, name="Khách <Vip>",
        username="khach", admin_id=ADMIN, admin_name="Admin Tèo", how="ban",
        han=time.time() + 60, **kw,
    )


def _nut(kb):
    return [b for hang in kb.inline_keyboard for b in hang]


def test_nut_bam_doc_ghi():
    assert K.doc_nut(K.ma_nut("ab12", K.TICK, C)) == ("ab12", K.TICK, C)
    assert K.doc_nut(K.ma_nut("ab12", K.XOA)) == ("ab12", K.XOA, None)
    assert K.doc_nut(K.ma_nut("ab12", K.THOI)) == ("ab12", K.THOI, None)
    for xau in ("xt:ab12:t", "xt:ab12:t:abc", "xt::ok", "xt:ab12:ok:1", "gio:ab12:ok",
                "xt:ab12:xx", ""):
        assert K.doc_nut(xau) is None


def test_ban_phim_tick_het_roi_bo_tick():
    c = _cho()
    nut = _nut(K.ban_phim(c))
    assert [b.text for b in nut] == ["✅ Nhóm C", "✅ Nhóm D", "🔨 Xoá ở mọi nhóm",
                                     "✋ Không xoá thêm"]
    assert all(len(b.callback_data) <= 64 for b in nut)
    assert "mời ra" not in K.cau_hoi(c) and "xoá ở mọi nhóm" in K.cau_hoi(c)
    assert "Khách &lt;Vip&gt;" in K.cau_hoi(c), "tên phải được escape"

    assert c.dao(D) and not c.dao(E), "nhóm ngoài danh sách thì không đổi"
    assert [b.text for b in _nut(K.ban_phim(c))] == [
        "✅ Nhóm C", "⬜ Nhóm D — giữ lại", "🔨 Xoá ở 1 nhóm đã tick", "✋ Không xoá thêm"]
    assert "mời ra" in K.cau_hoi(c) and c.giu() == ["Nhóm D"]

    c.dao(C)
    assert [b.text for b in _nut(K.ban_phim(c))][-1:] == ["✋ Không xoá thêm"]
    assert len(_nut(K.ban_phim(c))) == 3, "bỏ tick hết thì không còn nút xoá"


def test_ten_nhom_dai_bi_cat():
    c = _cho(nhom=[(C, "X" * 100)], chon=set())
    assert len(_nut(K.ban_phim(c))[0].text) < 64


def test_luu_va_doc_lai():
    c = _cho(tin=[(ADMIN, 9)])
    c.dao(D)
    lai = K.doc(K.ghi({c.token: c}))
    assert lai == {c.token: c}
    assert K.doc(None) == {} and K.doc("rác") == {} and K.doc('{"x": {"uid": 1}}') == {}


# --- Đầu-cuối với bot giả ---------------------------------------------------

class _Bot:
    def __init__(self):
        self.id = BOT_ID
        self.username = "chongspam_bot"
        self.admins = {g: {ADMIN, ADMIN2} for g in (A, C, D, E)}
        # Nhóm mà người bị xoá còn đang ở.
        self.co_mat: set[int] = {C, D}
        self.loi_member: set[int] = set()
        self.loi_gui: set[int] = set()
        self.da_ban: list[tuple[int, int]] = []
        self.da_go: list[tuple[int, int]] = []
        self.gui: list[tuple[int, str, object]] = []
        self.sua: list[tuple[int, int, str, object]] = []
        self._mid = 0

    async def get_chat_member(self, chat_id, user_id):
        if chat_id in self.loi_member:
            raise BadRequest("Chat not found")
        if chat_id in self.co_mat:
            return SimpleNamespace(status=S.MEMBER)
        return SimpleNamespace(status=S.LEFT)

    async def ban_chat_member(self, chat_id, user_id, **_):
        self.da_ban.append((chat_id, user_id))
        self.co_mat.discard(chat_id)

    async def unban_chat_member(self, chat_id, user_id, **_):
        self.da_go.append((chat_id, user_id))

    async def get_chat_administrators(self, chat_id):
        return [SimpleNamespace(user=SimpleNamespace(id=i, username=None))
                for i in self.admins.get(chat_id, set())]

    async def get_chat(self, chat_id):
        return SimpleNamespace(title=f"Nhóm {chat_id}")

    async def send_message(self, chat_id, text, reply_markup=None, **_):
        if chat_id in self.loi_gui:
            raise Forbidden("bot can't initiate conversation with a user")
        self._mid += 1
        self.gui.append((chat_id, text, reply_markup))
        return SimpleNamespace(message_id=self._mid)

    async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None, **_):
        self.sua.append((chat_id, message_id, text, reply_markup))


class _Job:
    def __init__(self, callback, name, when, data):
        self.callback, self.name, self.when, self.data, self.removed = callback, name, when, data, False

    def schedule_removal(self):
        self.removed = True


class _JobQueue:
    def __init__(self):
        self.jobs: list[_Job] = []

    def get_jobs_by_name(self, name):
        return [j for j in self.jobs if j.name == name and not j.removed]

    def run_once(self, callback, when, data=None, name=None, **_):
        self.jobs.append(_Job(callback, name, when, data))

    def run_repeating(self, *a, **k):
        pass

    def run_daily(self, *a, **k):
        pass


@pytest.fixture(autouse=True)
def _don_bo_nho():
    B._vua_xoa_tay.clear()
    B._vua_ban.clear()
    yield
    B._vua_xoa_tay.clear()
    B._vua_ban.clear()


def _moi_truong(**cfg_kw):
    cfg_kw.setdefault("log_chat_id", LOG)
    cfg_kw.setdefault("manual_log_chat_id", MAN)
    cfg = Config(token="x", owner_ids={OWNER}, **cfg_kw)
    db = Storage(Path(tempfile.mkdtemp()) / "thu.db")
    db._set_setting("home_group", f"{A},{C},{D},{E}")
    bot = _Bot()
    context = SimpleNamespace(
        application=SimpleNamespace(bot_data={"cfg": cfg, "db": db}),
        bot=bot, job_queue=_JobQueue(), args=[], job=None,
    )
    return context, bot, db


def _xoa(context, chat=A, actor=ADMIN, new=S.BANNED):
    """Admin xoá tay SPAM ở nhóm `chat` trong Telegram."""
    upd = SimpleNamespace(chat_member=SimpleNamespace(
        chat=SimpleNamespace(id=chat, type=ChatType.SUPERGROUP, title=f"Nhóm {chat}"),
        old_chat_member=SimpleNamespace(status=S.MEMBER, is_member=True),
        new_chat_member=SimpleNamespace(status=new, user=SimpleNamespace(
            id=SPAM, is_bot=False, full_name="Khách Quen", username="khach")),
        from_user=SimpleNamespace(id=actor, is_bot=actor == L.ANONYMOUS_ADMIN,
                                  full_name="Admin Tèo", username=None),
    ))
    asyncio.run(B.on_chat_member(upd, context))


def _hoi(bot):
    """Câu hỏi vừa gửi: chat, message_id, nội dung, {chữ nút: callback}."""
    mid = 0
    for i, (chat, chu, kb) in enumerate(bot.gui, start=1):
        if kb is not None:
            mid = i
            return SimpleNamespace(chat=chat, mid=mid, chu=chu,
                                   nut={b.text: b.callback_data for b in _nut(kb)})
    raise AssertionError("bot chưa hỏi gì")


class _Query:
    def __init__(self, data, user=ADMIN, ten="Admin Tèo"):
        self.data = data
        self.from_user = SimpleNamespace(id=user, full_name=ten)
        self.tra_loi: list[tuple] = []
        self.sua: list[tuple] = []

    async def answer(self, text=None, show_alert=False):
        self.tra_loi.append((text, show_alert))

    async def edit_message_text(self, text, reply_markup=None, **_):
        self.sua.append((text, reply_markup))

    async def edit_message_reply_markup(self, reply_markup=None):
        pass


def _bam(context, data, **kw):
    q = _Query(data, **kw)
    asyncio.run(B.on_xt_button(SimpleNamespace(callback_query=q), context))
    return q


def _het_gio(context):
    """Job hết giờ chờ chạy (đẩy mốc về quá khứ cho chắc là đã hết)."""
    for c in B._xt_cho(context).values():
        c.han = time.time() - 1
    job = next(j for j in context.job_queue.jobs if j.name.startswith("xt:") and not j.removed)
    context.job = SimpleNamespace(data=job.data)
    asyncio.run(B._xt_het_gio(context))


def test_con_o_nhom_khac_thi_hoi_nguoi_vua_xoa_chua_xoa_gi():
    context, bot, db = _moi_truong()
    _xoa(context)
    assert bot.da_ban == [], "chưa ai chọn thì chưa xoá ở đâu cả"
    h = _hoi(bot)
    assert h.chat == ADMIN, "hỏi riêng người vừa xoá"
    assert list(h.nut) == [f"✅ Nhóm {C}", f"✅ Nhóm {D}", "🔨 Xoá ở mọi nhóm",
                           "✋ Không xoá thêm"], "chỉ nhóm họ đang ở, tick sẵn hết"
    assert "Khách Quen" in h.chu and "<b>2</b> nhóm khác" in h.chu
    assert len(bot.gui) == 1, "chưa ghi manual logs khi chưa xong"
    job = context.job_queue.get_jobs_by_name(next(iter(
        f"xt:{t}" for t in B._xt_cho(context))))
    assert len(job) == 1 and job[0].when == K.CHO_GIAY == 300, "chờ 5 phút"


def test_bo_tick_mot_nhom_roi_xoa_thi_chi_moi_ra_o_nhom_con_tick():
    context, bot, db = _moi_truong()
    _xoa(context)
    h = _hoi(bot)
    q = _bam(context, h.nut[f"✅ Nhóm {D}"])
    # Tin hỏi được vẽ lại với D bỏ tick, nút xoá đổi chữ.
    chu, kb = q.sua[-1]
    nut = {b.text: b.callback_data for b in _nut(kb)}
    assert f"⬜ Nhóm {D} — giữ lại" in nut and "🔨 Xoá ở 1 nhóm đã tick" in nut
    assert "mời ra" in chu
    _bam(context, nut["🔨 Xoá ở 1 nhóm đã tick"])
    assert bot.da_ban == [(C, SPAM)], "D giữ lại, E họ chưa vào thì không đụng"
    assert bot.da_go == [(C, SPAM)], "chỉ mời ra, vào lại được"
    assert SPAM not in B._vua_ban, "không được xoá tin của họ ở nhóm giữ lại"
    # Tin hỏi thành kết quả, hết nút; manual logs nhận một bản đầy đủ.
    cid, mid, ket_qua, kb = bot.sua[-1]
    assert (cid, mid, kb) == (ADMIN, h.mid, None)
    assert f"🟢 Giữ lại ở: Nhóm {D}" in ket_qua and "chỉ mời ra" in ket_qua
    assert "Chọn bởi: Admin Tèo" in ket_qua
    assert bot.gui[-1][0] == MAN and bot.gui[-1][1] == ket_qua
    hang = asyncio.run(db.recent_manual_bans())
    assert len(hang) == 1 and hang[0][-1] == 2, "nhóm gốc + 1 nhóm"


def test_tick_het_roi_xoa_thi_y_nhu_truoc():
    context, bot, db = _moi_truong()
    _xoa(context)
    _bam(context, _hoi(bot).nut["🔨 Xoá ở mọi nhóm"])
    assert sorted(bot.da_ban) == sorted([(C, SPAM), (D, SPAM), (E, SPAM)]), \
        "xoá cả phòng trước ở nhóm họ chưa vào"
    assert bot.da_go == [], "admin ban thì nhóm khác cũng ban"
    assert SPAM in B._vua_ban
    assert "Giữ lại" not in bot.sua[-1][2]


def test_khong_xoa_them():
    context, bot, db = _moi_truong()
    _xoa(context)
    _bam(context, _hoi(bot).nut["✋ Không xoá thêm"], user=OWNER, ten="Chủ Nhóm")
    assert bot.da_ban == []
    ket_qua = bot.sua[-1][2]
    assert "<b>0</b> nhóm khác" in ket_qua and "Chọn bởi: Chủ Nhóm — không xoá thêm" in ket_qua
    assert f"Giữ lại ở: Nhóm {C}, Nhóm {D}" in ket_qua
    assert asyncio.run(db.recent_manual_bans())[0][-1] == 1


def test_khong_ai_bam_thi_het_gio_xoa_o_moi_nhom():
    context, bot, db = _moi_truong()
    _xoa(context)
    _het_gio(context)
    assert sorted(bot.da_ban) == sorted([(C, SPAM), (D, SPAM), (E, SPAM)])
    assert "hết giờ, không ai bấm" in bot.sua[-1][2]
    assert B._xt_cho(context) == {}
    assert asyncio.run(db.get_setting("xt:cho")) == "{}"


def test_dang_cho_ma_bot_bi_tam_ngung_thi_het_gio_khong_tu_xoa():
    context, bot, db = _moi_truong()
    _xoa(context)
    asyncio.run(control.pause(db, 30))
    _het_gio(context)
    assert bot.da_ban == []
    ket_qua = bot.sua[-1][2]
    assert "tạm ngưng" in ket_qua and f"<code>/ban {SPAM}</code>" in ket_qua
    assert "Giữ lại" not in ket_qua


def test_dang_tam_ngung_nhung_co_nguoi_bam_xoa_thi_van_xoa():
    context, bot, db = _moi_truong()
    _xoa(context)
    asyncio.run(control.pause(db, 30))
    _bam(context, _hoi(bot).nut["🔨 Xoá ở mọi nhóm"])
    assert len(bot.da_ban) == 3, "bấm nút là lệnh trực tiếp, như /ban"


def test_bo_tick_roi_bo_do_thi_het_gio_lam_theo_o_dang_tick():
    context, bot, db = _moi_truong()
    _xoa(context)
    # Đã trôi gần hết 5 phút mới bấm tick -> được thêm 5 phút kể từ lúc bấm.
    next(iter(B._xt_cho(context).values())).han = time.time() + 20
    _bam(context, _hoi(bot).nut[f"✅ Nhóm {C}"])
    c = next(iter(B._xt_cho(context).values()))
    assert c.han >= time.time() + K.GIA_HAN_GIAY - 5, "bấm tick là gia hạn"
    # Job cũ chạy lúc chưa tới mốc mới -> hẹn lại, chưa làm gì.
    context.job = SimpleNamespace(data=c.token)
    asyncio.run(B._xt_het_gio(context))
    assert bot.da_ban == [] and len(context.job_queue.get_jobs_by_name(f"xt:{c.token}")) == 2
    _het_gio(context)
    assert bot.da_ban == [(D, SPAM)] and bot.da_go == [(D, SPAM)]


def test_bam_hai_lan_hoac_trung_luc_het_gio_chi_chay_mot_lan():
    context, bot, db = _moi_truong()
    _xoa(context)
    h = _hoi(bot)
    token = next(iter(B._xt_cho(context)))
    _bam(context, h.nut["🔨 Xoá ở mọi nhóm"])
    q = _bam(context, h.nut["🔨 Xoá ở mọi nhóm"])
    assert q.tra_loi[-1][1] is True and "đã xong" in q.tra_loi[-1][0]
    context.job = SimpleNamespace(data=token)
    asyncio.run(B._xt_het_gio(context))
    assert len(bot.da_ban) == 3, "không xoá lần hai"
    assert len(asyncio.run(db.recent_manual_bans())) == 1
    assert all(j.removed for j in context.job_queue.jobs), "đã bỏ hẹn giờ"


def test_nguoi_la_khong_bam_duoc():
    context, bot, db = _moi_truong()
    _xoa(context)
    h = _hoi(bot)
    q = _bam(context, h.nut["✋ Không xoá thêm"], user=ADMIN2, ten="Admin Khác")
    assert q.tra_loi == [("Chỉ người vừa xoá, owner hoặc bot admin mới bấm được.", True)]
    assert B._xt_cho(context), "câu hỏi vẫn còn"
    asyncio.run(db.add_bot_admin(ADMIN2))
    _bam(context, h.nut["✋ Không xoá thêm"], user=ADMIN2, ten="Admin Khác")
    assert B._xt_cho(context) == {}, "bot admin thì bấm được"


def test_nguoi_vua_xoa_chua_bam_start_thi_hoi_trong_kenh_manual_va_khong_gui_hai_tin():
    context, bot, db = _moi_truong()
    bot.loi_gui = {ADMIN}
    _xoa(context)
    h = _hoi(bot)
    assert h.chat == MAN
    _bam(context, h.nut["🔨 Xoá ở mọi nhóm"])
    assert [g[0] for g in bot.gui] == [MAN], "sửa tin hỏi thành kết quả, không gửi thêm"
    assert bot.sua[-1][0] == MAN and "ADMIN XOÁ TAY" in bot.sua[-1][2]


def test_admin_an_danh_thi_hoi_trong_kenh():
    context, bot, db = _moi_truong()
    _xoa(context, actor=L.ANONYMOUS_ADMIN)
    assert _hoi(bot).chat == MAN
    assert "Admin ẩn danh" in _hoi(bot).chu


def test_khong_hoi_duoc_o_dau_thi_xoa_ngay_nhu_cu():
    context, bot, db = _moi_truong(manual_log_chat_id=None, log_chat_id=None)
    bot.loi_gui = {ADMIN}
    _xoa(context)
    assert sorted(bot.da_ban) == sorted([(C, SPAM), (D, SPAM), (E, SPAM)])
    assert B._xt_cho(context) == {}


def test_khong_con_o_nhom_nao_khac_thi_xoa_ngay_khong_hoi():
    context, bot, db = _moi_truong()
    bot.co_mat = set()
    bot.loi_member = {E}
    _xoa(context)
    assert all(kb is None for _c, _t, kb in bot.gui), "không hỏi"
    assert sorted(bot.da_ban) == sorted([(C, SPAM), (D, SPAM), (E, SPAM)])
    assert bot.gui[-1][0] == MAN


def test_nhom_nguoi_do_la_admin_khong_hien_trong_danh_sach():
    context, bot, db = _moi_truong()
    bot.admins[D] = {ADMIN, SPAM}
    _xoa(context)
    assert list(_hoi(bot).nut)[:1] == [f"✅ Nhóm {C}"] and len(_hoi(bot).nut) == 3


def test_tat_cong_tac_hoi_thi_xoa_ngay_nhu_cu():
    context, bot, db = _moi_truong()
    asyncio.run(control.set_flag(db, "xoa_tay_hoi", False))
    _xoa(context)
    assert len(bot.da_ban) == 3 and all(kb is None for _c, _t, kb in bot.gui)


def test_tat_lan_sang_nhom_khac_thi_khong_hoi_luon():
    context, bot, db = _moi_truong()
    asyncio.run(control.set_flag(db, "ban_tay_moi_nhom", False))
    _xoa(context)
    assert bot.da_ban == [] and all(kb is None for _c, _t, kb in bot.gui)
    assert "chưa</b> xoá" in bot.gui[-1][1]


def test_lenh_ban_van_xoa_ngay_khong_hoi():
    context, bot, db = _moi_truong()
    tra_loi: list[str] = []

    async def reply_html(text, **_):
        tra_loi.append(text)
        return SimpleNamespace(message_id=6)

    msg = SimpleNamespace(
        chat_id=OWNER, message_id=5, reply_to_message=None, reply_html=reply_html,
        chat=SimpleNamespace(type=ChatType.PRIVATE, title=None, id=OWNER),
    )
    context.args = [str(SPAM)]
    upd = SimpleNamespace(effective_message=msg, effective_user=SimpleNamespace(
        id=OWNER, full_name="Chủ", username=None, is_bot=False))
    asyncio.run(B.cmd_ban(upd, context))
    assert sorted(bot.da_ban) == sorted([(g, SPAM) for g in (A, C, D, E)])
    assert B._xt_cho(context) == {} and all(kb is None for _c, _t, kb in bot.gui)
    assert "<b>4</b> nhóm" in tra_loi[0]


def test_xoa_lai_cung_nguoi_luc_dang_hoi_thi_khong_hoi_them():
    context, bot, db = _moi_truong()
    _xoa(context, chat=A)
    B._vua_xoa_tay.clear()        # quá 2 phút chống trùng
    _xoa(context, chat=C)
    assert sum(kb is not None for _c, _t, kb in bot.gui) == 1
    assert len(B._xt_cho(context)) == 1


def test_khoi_dong_lai_giua_chung_van_con_cau_hoi():
    context, bot, db = _moi_truong()
    _xoa(context)
    h = _hoi(bot)
    _bam(context, h.nut[f"✅ Nhóm {D}"])
    # Bot tắt: mất RAM, database còn. Lúc khởi động nạp lại và hẹn giờ lại.
    cfg = context.application.bot_data["cfg"]
    app = SimpleNamespace(bot_data={"cfg": cfg, "db": db}, job_queue=_JobQueue(), bot=bot)
    asyncio.run(B._xt_nap_lai(app, db))
    cho = B._xt_cho(SimpleNamespace(application=app))
    assert len(cho) == 1 and next(iter(cho.values())).chon == {C}
    token = next(iter(cho))
    assert [j.name for j in app.job_queue.jobs] == [f"xt:{token}"]
    assert app.job_queue.jobs[0].when > K.GIA_HAN_GIAY - 10, "hẹn lại đúng mốc còn lại"
    context.application = app
    context.job_queue = app.job_queue
    _bam(context, h.nut["✋ Không xoá thêm"])
    assert bot.da_ban == [] and B._xt_cho(context) == {}
    assert bot.sua[-1][:2] == (ADMIN, h.mid), "vẫn sửa đúng tin hỏi cũ"


def test_bam_nut_cua_cau_hoi_khong_con():
    context, bot, db = _moi_truong()
    q = _bam(context, K.ma_nut("deadbeef", K.XOA))
    assert q.tra_loi == [("Câu hỏi này đã xong hoặc hết hạn.", True)]
    assert bot.da_ban == []
