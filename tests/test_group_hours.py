"""Giờ mở / đóng nhóm.

Ca quan trọng:
  * mở nhóm bật ĐÚNG bốn quyền nhóm đang dùng (tin nhắn, ảnh, video, tin nhắn
    video) - không bật thêm nhạc, file, sticker, link...;
  * đến giờ bot HỎI owner trước, bấm nút mới làm; không ai bấm thì tự làm
    (hoặc giữ nguyên nếu tắt công tắc);
  * hai lần bấm / bấm trùng lúc hết giờ chờ chỉ làm MỘT lần; nút cũ hết hiệu lực;
  * nhóm loại khỏi lịch không bị đụng tới;
  * người qua captcha lúc nhóm đang đóng không bị khoá luôn sau khi nhóm mở.
"""

from __future__ import annotations

import asyncio
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from telegram import ChatPermissions
from telegram.constants import ChatType
from telegram.error import BadRequest, Forbidden, RetryAfter

from antispam_bot import bot as B
from antispam_bot import control
from antispam_bot import group_hours as G
from antispam_bot.config import Config
from antispam_bot.storage import Storage

BOT_ID = 4242
OWNER, OWNER2 = 1, 2
ADMIN = 50
A, C, D = -100111, -100222, -100333
LOG = -100900


# --- Phần thuần: quyền, giờ, lịch -------------------------------------------

def test_mo_nhom_chi_bat_dung_bon_quyen():
    bat = {k for k, v in G.OPEN.to_dict().items() if v}
    assert bat == {"can_send_messages", "can_send_photos", "can_send_videos",
                   "can_send_video_notes"}
    # Mọi quyền còn lại phải TẮT rõ ràng, không bỏ trống (bỏ trống = Telegram tự suy).
    tat = {k for k, v in G.OPEN.to_dict().items() if v is False}
    assert {"can_send_audios", "can_send_voice_notes", "can_send_documents",
            "can_send_other_messages", "can_add_web_page_previews", "can_send_polls",
            "can_invite_users", "can_pin_messages", "can_change_info"} <= tat


def test_dong_nhom_tat_het():
    assert not any(G.CLOSED.to_dict().values())
    assert G.is_closed(G.CLOSED)
    assert not G.is_closed(G.OPEN)
    assert not G.is_closed(None)
    assert not G.is_closed(ChatPermissions(can_send_messages=False, can_send_photos=True))


@pytest.mark.parametrize("raw, ra", [
    ("11:00", (11, 0)), ("11h", (11, 0)), ("11", (11, 0)), ("23h30", (23, 30)),
    ("7.05", (7, 5)), ("07:5", (7, 5)), (" 0:00 ", (0, 0)),
    ("24:00", None), ("11:60", None), ("abc", None), ("", None), ("11:00pm", None),
])
def test_doc_gio(raw, ra):
    assert G.parse_time(raw) == ra


def test_lich_luu_va_doc_lai():
    lich = G.Lich(bat=True, mo=(11, 0), dong=(23, 0), bo={C})
    doc = lich.ra_cai_dat()
    assert doc == {"gio:on": "1", "gio:mo": "11:00", "gio:dong": "23:00", "gio:bo": str(C)}
    assert G.Lich.tu_cai_dat(doc) == lich
    assert lich.nhom([A, C, D]) == [A, D]
    # Chưa cài gì / dữ liệu hỏng -> mặc định, lịch tắt.
    assert G.Lich.tu_cai_dat({"gio:mo": "xx", "gio:bo": "a,,"}) == G.Lich()


def test_lan_toi_va_gio_hoi():
    lich = G.Lich(bat=True, mo=(11, 0), dong=(23, 0))
    t = datetime(2026, 12, 10, 12, 0, tzinfo=G.TZ)
    assert lich.ke_tiep(t) == ("dong", t.replace(hour=23))
    t = datetime(2026, 12, 10, 23, 30, tzinfo=G.TZ)
    assert lich.ke_tiep(t) == ("mo", datetime(2026, 12, 11, 11, 0, tzinfo=G.TZ))
    # Đúng phút đó thì là lần ngày mai, không phải "bây giờ".
    assert G.lan_toi((23, 0), datetime(2026, 12, 10, 23, 0, tzinfo=G.TZ)).day == 11
    # Hỏi trước 10 phút, kể cả khi vắt qua nửa đêm.
    assert G.gio_hoi((23, 0)) == (22, 50) and G.gio_hoi((11, 0)) == (10, 50)
    assert G.gio_hoi((0, 5)) == (23, 55) and G.gio_hoi((7, 10)) == (7, 0)


def test_nut_bam():
    for hanh in (G.LAM, G.HEN, G.BO):
        assert G.doc_nut(G.ma_nut(hanh, "dong", 123)) == (hanh, "dong", 123)
    for xau in ("gio:lam:xxx:1", "gio:lam:dong:abc", "p:lam:dong:1", "gio:lam:dong",
                "gio:xoa:dong:1", ""):
        assert G.doc_nut(xau) is None
    kb = G.ban_phim_hoi("dong", (23, 0), int(time.time()))
    nut = [b for hang in kb.inline_keyboard for b in hang]
    assert [b.text for b in nut] == ["✅ Đồng ý, 23:00 đóng", "✋ Không đóng hôm nay",
                                     "🔒 Đóng ngay bây giờ"]
    assert all(len(b.callback_data) <= 64 for b in nut)


# --- Đầu-cuối với bot giả ---------------------------------------------------

class _Bot:
    def __init__(self, khong_quyen=()):
        self.id = BOT_ID
        self.khong_quyen = set(khong_quyen)
        self.quyen: list[tuple[int, ChatPermissions, bool]] = []
        self.gui: list[tuple[int, str, object]] = []
        self.sua: list[tuple[int, int, str]] = []
        self.sua_nut: list[object] = []
        self.loi_gui: set[int] = set()
        self.loi_quyen: dict[int, list[Exception]] = {}
        self.nhom_quyen: dict[int, ChatPermissions] = {}
        self._mid = 0

    async def set_chat_permissions(self, chat_id, permissions, use_independent_chat_permissions=None, **_):
        if chat_id in self.khong_quyen:
            raise BadRequest("Not enough rights to change chat permissions")
        if self.loi_quyen.get(chat_id):
            raise self.loi_quyen[chat_id].pop(0)
        self.quyen.append((chat_id, permissions, use_independent_chat_permissions))
        self.nhom_quyen[chat_id] = permissions

    async def send_message(self, chat_id, text, reply_markup=None, **_):
        if chat_id in self.loi_gui:
            raise Forbidden("bot can't initiate conversation with a user")
        self._mid += 1
        self.gui.append((chat_id, text, reply_markup))
        return SimpleNamespace(message_id=self._mid)

    async def edit_message_text(self, text, chat_id=None, message_id=None, reply_markup=None, **_):
        self.sua.append((chat_id, message_id, text))
        self.sua_nut.append(reply_markup)

    async def get_chat(self, chat_id):
        return SimpleNamespace(title=f"Nhóm {chat_id}",
                               permissions=self.nhom_quyen.get(chat_id, G.OPEN))

    async def get_chat_administrators(self, chat_id):
        return [SimpleNamespace(user=SimpleNamespace(id=ADMIN, username=None))]


class _Job:
    def __init__(self, callback, name, when, data):
        self.callback, self.name, self.when, self.data, self.removed = callback, name, when, data, False

    @property
    def time(self):
        return self.when

    def schedule_removal(self):
        self.removed = True


class _JobQueue:
    """Hàng đợi job giả: chỉ ghi lại job nào được hẹn lúc nào."""

    def __init__(self):
        self.jobs: list[_Job] = []

    def get_jobs_by_name(self, name):
        return [j for j in self.jobs if j.name == name and not j.removed]

    def run_daily(self, callback, time, data=None, name=None, **_):
        self.jobs.append(_Job(callback, name, time, data))

    def run_once(self, callback, when, data=None, name=None, **_):
        self.jobs.append(_Job(callback, name, when, data))

    def con(self, ten):
        return [j for j in self.jobs if j.name == ten and not j.removed]


def _hm_sau(phut):
    t = G.now() + timedelta(minutes=phut)
    return t.hour, t.minute


def _lich(phut=10, **kw):
    """Lịch với giờ đóng/mở cách bây giờ chừng ấy phút - như lúc job hỏi vừa chạy."""
    return G.Lich(bat=True, mo=_hm_sau(phut), dong=_hm_sau(phut), **kw)


_MAC_DINH = object()


def _moi_truong(lich=_MAC_DINH, **cfg_kw):
    cfg = Config(token="x", owner_ids={OWNER}, log_chat_id=LOG, **cfg_kw)
    db = Storage(Path(tempfile.mkdtemp()) / "thu.db")
    db._set_setting("home_group", f"{A},{C},{D}")
    if lich is _MAC_DINH:
        lich = _lich()
    if lich is not None:
        for k, v in lich.ra_cai_dat().items():
            db._set_setting(k, v)
    bot = _Bot()
    context = SimpleNamespace(
        application=SimpleNamespace(bot_data={"cfg": cfg, "db": db}),
        bot_data=None, bot=bot, job_queue=_JobQueue(), args=[], job=None,
    )
    return context, bot, db


def _khoi_dong_lai(context):
    """Bot khởi động lại: mất hết RAM (bot_data, job), database còn nguyên."""
    cfg, db = context.application.bot_data["cfg"], context.application.bot_data["db"]
    context.application = SimpleNamespace(bot_data={"cfg": cfg, "db": db})
    context.job_queue = _JobQueue()
    return context


def _den_gio(context, viec):
    """Job hỏi (trước giờ 10 phút) chạy."""
    context.job = SimpleNamespace(data=viec)
    asyncio.run(B._gio_den(context))


def _toi_gio(context, viec, ts):
    """Đúng giờ đóng/mở."""
    context.job = SimpleNamespace(data=(viec, ts))
    asyncio.run(B._gio_toi_gio(context))


class _Query:
    def __init__(self, data, user=OWNER, chat=OWNER, mid=1):
        self.data = data
        self.from_user = SimpleNamespace(id=user, full_name=f"Chủ {user}")
        self.message = SimpleNamespace(chat_id=chat, message_id=mid)
        self.tra_loi: list[tuple] = []

    async def answer(self, text=None, show_alert=False):
        self.tra_loi.append((text, show_alert))

    async def edit_message_reply_markup(self, reply_markup=None):
        pass


def _bam(context, data, **kw):
    q = _Query(data, **kw)
    asyncio.run(B.on_gio_button(SimpleNamespace(callback_query=q), context))
    return q


def _cau_hoi(bot):
    """Câu hỏi vừa gửi: chat, nội dung, mã ba nút, mốc câu hỏi."""
    chat, chu, kb = next(x for x in bot.gui if x[2] is not None)
    nut = {G.doc_nut(b.callback_data)[0]: b.callback_data
           for hang in kb.inline_keyboard for b in hang}
    return SimpleNamespace(chat=chat, chu=chu, hen=nut[G.HEN], bo=nut[G.BO], lam=nut[G.LAM],
                           ts=G.doc_nut(nut[G.LAM])[2])


def test_truoc_gio_thi_hoi_va_hen_dung_gio_moi_lam():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    assert h.chat == OWNER
    assert re.search(r"\d\d:\d\d sẽ đóng nhóm</b> \(còn (9|10) phút\)", h.chu)
    assert "<b>3</b> nhóm" in h.chu and "Không ai bấm thì đúng" in h.chu
    assert bot.quyen == [], "hỏi trước thôi, chưa được đụng tới nhóm"
    # Đã hẹn đúng giờ đóng.
    hen = context.job_queue.con("gio:lam:dong")
    assert len(hen) == 1 and hen[0].callback is B._gio_toi_gio and hen[0].data == ("dong", h.ts)
    assert hen[0].when == G.lan_toi(asyncio.run(B._doc_lich(db)).dong, G.now() - timedelta(minutes=1))


def test_dong_y_thi_dung_gio_moi_dong():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    q = _bam(context, h.hen)
    assert bot.quyen == [], "đồng ý chưa phải đóng ngay"
    assert q.tra_loi[0][0].startswith("Đã đồng ý:")
    # Câu hỏi đổi thành "đã đồng ý", vẫn còn nút đổi ý.
    assert "bot sẽ đóng nhóm" in bot.sua[-1][2] and "Chủ 1 đã đồng ý" in bot.sua[-1][2]
    con_nut = [b.callback_data for hang in bot.sua_nut[-1].inline_keyboard for b in hang]
    assert con_nut == [h.lam, h.bo]
    _toi_gio(context, "dong", h.ts)
    assert sorted(g for g, _, _ in bot.quyen) == sorted([A, C, D])
    assert all(p == G.CLOSED and doc_lap for _, p, doc_lap in bot.quyen)
    assert "Đã đóng 3 nhóm" in bot.sua[-1][2] and "Chủ 1 đã đồng ý" in bot.sua[-1][2]
    assert bot.sua_nut[-1] is None, "xong thì bỏ hết nút"
    assert any(c == LOG and "Đã đóng 3 nhóm" in t for c, t, _ in bot.gui)
    assert asyncio.run(db.get_setting("gio:cuoi")).startswith("dong:")


def test_dong_y_roi_doi_y_khong_dong_nua():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    _bam(context, h.hen)
    _bam(context, h.bo)
    _toi_gio(context, "dong", h.ts)
    assert bot.quyen == []
    assert "Không đóng nhóm" in bot.sua[-1][2] and "vẫn mở" in bot.sua[-1][2]


def test_dong_ngay_bay_gio_thi_toi_gio_khong_lam_lai():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    _bam(context, h.lam)
    assert sorted(g for g, _, _ in bot.quyen) == sorted([A, C, D])
    assert "Đã đóng 3 nhóm" in bot.sua[-1][2] and "đóng ngay, bấm bởi Chủ 1" in bot.sua[-1][2]
    assert _bam(context, h.lam).tra_loi == [("Đã xử lý rồi.", True)]
    assert _bam(context, h.hen).tra_loi == [("Đã xử lý rồi.", True)]
    _toi_gio(context, "dong", h.ts)
    assert len(bot.quyen) == 3


def test_bam_bo_qua_thi_giu_nguyen():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    _bam(context, h.bo)
    assert bot.quyen == []
    assert "Không đóng nhóm" in bot.sua[-1][2] and "vẫn mở" in bot.sua[-1][2]
    _toi_gio(context, "dong", h.ts)
    assert bot.quyen == []


def test_khong_ai_bam_thi_dung_gio_tu_lam():
    context, bot, db = _moi_truong()
    _den_gio(context, "mo")
    h = _cau_hoi(bot)
    _toi_gio(context, "mo", h.ts)
    assert sorted(g for g, _, _ in bot.quyen) == sorted([A, C, D])
    assert all(p == G.OPEN for _, p, _ in bot.quyen)
    assert "tự động vì không ai bấm" in bot.sua[-1][2]
    assert _bam(context, h.lam).tra_loi == [("Đã xử lý rồi.", True)]
    assert len(bot.quyen) == 3


def test_tat_cong_tac_tu_lam_thi_phai_bam_dong_y():
    context, bot, db = _moi_truong()
    asyncio.run(control.set_flag(db, "lich_tu_lam", False))
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    assert "Phải bấm ✅" in h.chu
    _toi_gio(context, "dong", h.ts)
    assert bot.quyen == [] and "Không đóng nhóm" in bot.sua[-1][2]
    # Hôm sau có bấm đồng ý thì đúng giờ vẫn đóng.
    context, bot, db = _moi_truong()
    asyncio.run(control.set_flag(db, "lich_tu_lam", False))
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    _bam(context, h.hen)
    _toi_gio(context, "dong", h.ts)
    assert len(bot.quyen) == 3


def test_khoi_dong_lai_trong_10_phut_van_dung_gio_dong():
    """VPS tự cập nhật đúng lúc 22:55: không hỏi lại, đúng 23:00 vẫn đóng."""
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    _bam(context, h.hen)
    so_tin = len(bot.gui)

    _khoi_dong_lai(context)
    B._gio_len_lich(context.job_queue, asyncio.run(B._doc_lich(db)))
    ngay = context.job_queue.con("gio:ngay:dong")
    assert len(ngay) == 1 and ngay[0].callback is B._gio_den, "đang trong 10 phút: chạy lại ngay"
    _den_gio(context, "dong")
    assert len(bot.gui) == so_tin, "không hỏi lại lần hai"
    assert context.job_queue.con("gio:lam:dong")[0].data == ("dong", h.ts)
    _toi_gio(context, "dong", h.ts)
    assert len(bot.quyen) == 3
    # Sửa được cả tin hỏi gửi TRƯỚC lúc khởi động lại (danh sách tin lưu trong DB).
    assert bot.sua[-1][:2] == (OWNER, 1) and "Đã đóng 3 nhóm" in bot.sua[-1][2]


def test_khoi_dong_lai_sau_khi_bo_qua_thi_thoi():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    _bam(context, h.bo)
    _khoi_dong_lai(context)
    _den_gio(context, "dong")
    assert context.job_queue.con("gio:lam:dong") == []
    assert len([x for x in bot.gui if x[2] is not None]) == 1


def test_tat_lich_trong_luc_cho_thi_khong_dong():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    lich = asyncio.run(B._doc_lich(db))
    lich.bat = False
    asyncio.run(B._luu_lich(db, lich))
    B._gio_len_lich(context.job_queue, lich)
    assert context.job_queue.con("gio:lam:dong") == [], "job đóng đã hẹn bị gỡ"
    _toi_gio(context, "dong", h.ts)   # lỡ job vẫn chạy thì cũng không đóng
    assert bot.quyen == []


def test_nut_cua_cau_hoi_cu_khong_con_tac_dung():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    asyncio.run(db.set_setting("gio:hoi:dong", str(h.ts + 86400)))   # câu hỏi hôm sau
    for ma in (h.lam, h.hen):
        assert _bam(context, ma).tra_loi == [("Câu hỏi này đã cũ.", True)]
    assert bot.quyen == []


def test_nguoi_la_khong_bam_duoc():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    for ma in (h.lam, h.hen, h.bo):
        assert _bam(context, ma, user=999).tra_loi[0][1] is True
    assert bot.quyen == [] and asyncio.run(db.get_setting("gio:dongy:dong")) is None


def test_lich_tat_thi_khong_hoi():
    context, bot, db = _moi_truong(G.Lich(bat=False))
    _den_gio(context, "dong")
    assert bot.gui == []


def test_nhom_khong_theo_lich_thi_khong_dung_toi():
    context, bot, db = _moi_truong(_lich(bo={C}))
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    assert "<b>2</b> nhóm" in h.chu
    _bam(context, h.lam)
    assert sorted(g for g, _, _ in bot.quyen) == sorted([A, D])


def test_owner_chua_start_bot_thi_hoi_o_bot_logs():
    context, bot, db = _moi_truong()
    bot.loi_gui.add(OWNER)
    _den_gio(context, "dong")
    assert _cau_hoi(bot).chat == LOG


def test_nhom_loi_thi_bao_ten_nhom_va_ly_do():
    context, bot, db = _moi_truong()
    bot.khong_quyen.add(D)
    _den_gio(context, "dong")
    _bam(context, _cau_hoi(bot).lam)
    kq = bot.sua[-1][2]
    assert "Đã đóng 2 nhóm" in kq and "Không đóng được 1 nhóm" in kq
    assert f"Nhóm {D} (<code>{D}</code>): bot thiếu quyền Ban users" in kq


def test_bi_bat_doi_thi_thu_lai(monkeypatch):
    async def _ngu(_s):
        return None
    monkeypatch.setattr(B.asyncio, "sleep", _ngu)
    context, bot, db = _moi_truong()
    bot.loi_quyen[C] = [RetryAfter(3)]
    chu = asyncio.run(B._gio_lam(context, "dong", None, "thử"))
    assert sorted(g for g, _, _ in bot.quyen) == sorted([A, C, D])
    assert "Đã đóng 3 nhóm" in chu and "Không đóng" not in chu


def test_quyen_khong_doi_cung_tinh_la_xong():
    context, bot, db = _moi_truong()
    bot.loi_quyen[A] = [BadRequest("Chat_not_modified")]
    chu = asyncio.run(B._gio_lam(context, "dong", None, "thử"))
    assert "Đã đóng 3 nhóm" in chu


# --- Lệnh gõ tay --------------------------------------------------------------

def _lenh(context, ham, chat=OWNER, user=OWNER, args=()):
    loai = ChatType.PRIVATE if chat > 0 else ChatType.SUPERGROUP
    tra_loi: list[str] = []

    async def reply_html(text, **_):
        tra_loi.append(text)
        return SimpleNamespace(message_id=99)

    async def delete():
        return None

    msg = SimpleNamespace(chat=SimpleNamespace(type=loai, id=chat), chat_id=chat,
                          message_id=5, reply_html=reply_html, delete=delete)
    update = SimpleNamespace(effective_message=msg,
                             effective_user=SimpleNamespace(id=user, full_name=f"Người {user}"))
    context.args = list(args)
    asyncio.run(ham(update, context))
    return "\n".join(tra_loi)


def test_close_group_trong_nhom_chi_dong_nhom_do():
    context, bot, db = _moi_truong()
    ra = _lenh(context, B.cmd_close_group, chat=C, user=ADMIN)
    assert [g for g, _, _ in bot.quyen] == [C]
    assert "Đã đóng 1 nhóm" in ra


def test_close_group_nhan_rieng_thi_dong_moi_nhom_theo_lich():
    context, bot, db = _moi_truong(G.Lich(bat=False, bo={D}))
    ra = _lenh(context, B.cmd_close_group)
    assert sorted(g for g, _, _ in bot.quyen) == sorted([A, C])
    assert "Bỏ qua 1 nhóm không theo lịch" in ra


def test_open_group_theo_chat_id():
    context, bot, db = _moi_truong()
    _lenh(context, B.cmd_open_group, args=[str(D)])
    assert [(g, p) for g, p, _ in bot.quyen] == [(D, G.OPEN)]
    ra = _lenh(context, B.cmd_open_group, args=["-100999"])
    assert "Không phải nhóm bot đang quản lý" in ra and len(bot.quyen) == 1


def test_lenh_tay_tra_loi_luon_cau_hoi_dang_cho():
    context, bot, db = _moi_truong()
    _den_gio(context, "dong")
    h = _cau_hoi(bot)
    _lenh(context, B.cmd_close_group)
    assert len(bot.quyen) == 3
    assert "Đã đóng 3 nhóm" in bot.sua[-1][2], "câu hỏi được sửa, không còn nút"
    _toi_gio(context, "dong", h.ts)
    assert len(bot.quyen) == 3, "tới giờ không đóng lại lần nữa"


def test_nguoi_thuong_khong_dung_duoc_lenh():
    context, bot, db = _moi_truong()
    _lenh(context, B.cmd_close_group, user=999)
    assert bot.quyen == []


def test_schedule_dat_gio_va_loai_nhom():
    context, bot, db = _moi_truong(None)
    ra = _lenh(context, B.cmd_schedule, args=["11h", "23h"])
    lich = asyncio.run(B._doc_lich(db))
    assert (lich.bat, lich.mo, lich.dong) == (True, (11, 0), (23, 0))
    assert "BẬT" in ra and "mở 11:00, đóng 23:00" in ra
    # Gõ trong một nhóm: chỉ loại nhóm đó.
    _lenh(context, B.cmd_schedule, chat=C, user=ADMIN, args=["off"])
    assert asyncio.run(B._doc_lich(db)).bo == {C}
    _lenh(context, B.cmd_schedule, chat=C, user=ADMIN, args=["on"])
    assert asyncio.run(B._doc_lich(db)).bo == set()
    # Nhắn riêng: off kèm chat_id loại nhóm; off trần tắt lịch.
    _lenh(context, B.cmd_schedule, args=["off", str(D)])
    lich = asyncio.run(B._doc_lich(db))
    assert lich.bo == {D} and lich.bat
    _lenh(context, B.cmd_schedule, args=["off"])
    assert not asyncio.run(B._doc_lich(db)).bat
    # Giờ sai thì không lưu gì.
    ra = _lenh(context, B.cmd_schedule, args=["25h", "23h"])
    assert "Không hiểu giờ" in ra
    assert asyncio.run(B._doc_lich(db)).mo == (11, 0)
    ra = _lenh(context, B.cmd_schedule, args=["11h", "11:00"])
    assert "Không hiểu giờ" in ra


def _luc(gio, phut):
    return lambda: datetime(2026, 12, 10, gio, phut, 30, tzinfo=G.TZ)


def test_dat_job_hoi_truoc_10_phut_theo_gio_viet_nam(monkeypatch):
    monkeypatch.setattr(G, "now", _luc(15, 0))
    jq = _JobQueue()
    B._gio_len_lich(jq, G.Lich(bat=True, mo=(11, 0), dong=(23, 0)))
    hoi = {(j.name, j.data, j.time.hour, j.time.minute)
           for j in jq.jobs if not j.removed}
    assert hoi == {("gio:mo", "mo", 10, 50), ("gio:dong", "dong", 22, 50)}
    assert all(j.time.tzinfo is G.TZ for j in jq.jobs), "10:50 giờ VN, không phải 10:50 UTC"
    # Đổi giờ: job cũ bị gỡ, chỉ còn job mới.
    B._gio_len_lich(jq, G.Lich(bat=True, mo=(0, 5), dong=(22, 0)))
    hoi = {(j.name, j.time.hour, j.time.minute) for j in jq.jobs if not j.removed}
    assert hoi == {("gio:mo", 23, 55), ("gio:dong", 21, 50)}
    # Tắt lịch: không còn job nào.
    B._gio_len_lich(jq, G.Lich(bat=False))
    assert [j for j in jq.jobs if not j.removed] == []


def test_dat_lich_ngay_trong_10_phut_truoc_gio_thi_hoi_luon(monkeypatch):
    monkeypatch.setattr(G, "now", _luc(22, 55))
    jq = _JobQueue()
    B._gio_len_lich(jq, G.Lich(bat=True, mo=(11, 0), dong=(23, 0)))
    ngay = jq.con("gio:ngay:dong")
    assert len(ngay) == 1 and ngay[0].when == 10 and ngay[0].data == "dong"
    assert jq.con("gio:ngay:mo") == []
    # 22:49 thì chưa: job 22:50 hôm nay tự chạy.
    monkeypatch.setattr(G, "now", _luc(22, 49))
    jq = _JobQueue()
    B._gio_len_lich(jq, G.Lich(bat=True, mo=(11, 0), dong=(23, 0)))
    assert jq.con("gio:ngay:dong") == []


def test_qua_captcha_luc_nhom_dong_thi_duoc_tra_quyen_luc_mo():
    context, bot, db = _moi_truong()
    context.bot_data = context.application.bot_data
    bot.nhom_quyen[A] = G.CLOSED
    assert asyncio.run(B._quyen_mac_dinh(A, context)) == G.OPEN
    # Nhóm đang mở với bộ quyền riêng thì trả đúng bộ đó như cũ.
    rieng = ChatPermissions(can_send_messages=True, can_send_polls=True)
    bot.nhom_quyen[C] = rieng
    assert asyncio.run(B._quyen_mac_dinh(C, context)) == rieng


def test_dong_mo_xong_thi_quen_quyen_da_nho_cho_captcha():
    context, bot, db = _moi_truong()
    cache = context.application.bot_data.setdefault("quyen_nhom", {})
    cache[A] = (time.time(), G.OPEN)
    asyncio.run(B._gio_lam(context, "dong", [A], "thử"))
    assert A not in cache


# --- Menu nút bấm ---------------------------------------------------------------

def _bam_menu(context, data, user=OWNER, chat=OWNER):
    loai = ChatType.PRIVATE if chat > 0 else ChatType.SUPERGROUP
    da = {"tra_loi": [], "sua": [], "gui": []}

    async def answer(text=None, show_alert=False):
        da["tra_loi"].append((text, show_alert))

    async def edit_message_text(text, reply_markup=None, **_):
        da["sua"].append(text)
        da["nut"] = [b.callback_data for hang in reply_markup.inline_keyboard for b in hang]

    async def reply_html(text, **_):
        da["gui"].append(text)

    q = SimpleNamespace(
        data=data, from_user=SimpleNamespace(id=user, full_name=f"Người {user}"),
        message=SimpleNamespace(chat=SimpleNamespace(type=loai), chat_id=chat,
                                message_id=7, reply_html=reply_html),
        answer=answer, edit_message_text=edit_message_text,
    )
    asyncio.run(B.on_menu_button(SimpleNamespace(callback_query=q), context))
    return da


def test_menu_hoi_lai_roi_moi_dong():
    context, bot, db = _moi_truong()
    da = _bam_menu(context, "m:giohoi:dong")
    assert bot.quyen == [] and "Đóng 3 nhóm ngay bây giờ?" in da["sua"][-1]
    da = _bam_menu(context, "m:giolam:dong")
    assert sorted(g for g, _, _ in bot.quyen) == sorted([A, C, D])
    assert "Đã đóng 3 nhóm" in da["gui"][-1] and "Giờ mở / đóng nhóm" in da["sua"][-1]


def test_menu_bat_tat_lich():
    context, bot, db = _moi_truong(G.Lich(bat=False))
    _bam_menu(context, "m:giobat")
    assert asyncio.run(B._doc_lich(db)).bat
    _bam_menu(context, "m:giobat")
    assert not asyncio.run(B._doc_lich(db)).bat


def test_admin_mot_nhom_khong_dong_duoc_moi_nhom_tu_menu():
    context, bot, db = _moi_truong()
    da = _bam_menu(context, "m:giolam:dong", user=ADMIN, chat=C)
    assert bot.quyen == [] and da["tra_loi"][-1][1] is True


# --- Màn hình chọn từng nhóm (mọi thao tác ở chat riêng với bot) -----------------

from antispam_bot import menu as M


def _nut(kb):
    return [(b.text, b.callback_data) for hang in kb.inline_keyboard for b in hang]


def test_danh_sach_nhom_hien_trang_thai_va_lat_trang():
    nhom = [M.NhomGio(-100 - i, f"Nhóm số {i}", i % 3 == 0, i != 5) for i in range(45)]
    nhom.append(M.NhomGio(-999, "Nhóm mất", None, True))
    chu, kb = M.man_gio_ds(nhom)
    assert "Chọn nhóm</b> (46)" in chu and "đang đóng: <b>15</b>" in chu
    assert "không đọc được: <b>1</b>" in chu and "1 nhóm ghi “ngoài lịch”" in chu
    nut = _nut(kb)
    assert nut[0] == ("🔒 Nhóm số 0", "m:gion1:-100")
    assert ("🔓 Nhóm số 5 · ngoài lịch", "m:gion1:-105") in nut
    assert ("Sau ▶️", "m:gion:1") in nut and not any(t == "◀️ Trước" for t, _ in nut)
    assert sum(1 for _, d in nut if d.startswith("m:gion1:")) == M.NHOM_MOT_TRANG
    # Trang cuối có nhóm không đọc được; trang quá số trang thì về trang cuối.
    cuoi = (len(nhom) - 1) // M.NHOM_MOT_TRANG
    _chu, kb = M.man_gio_ds(nhom, 99)
    nut = _nut(kb)
    assert ("❔ Nhóm mất", "m:gion1:-999") in nut and ("◀️ Trước", f"m:gion:{cuoi - 1}") in nut
    # 24 nhóm vừa một trang, không có nút lật.
    _c, kb = M.man_gio_ds(nhom[:24])
    assert not any(d.startswith("m:gion:") and t != "🔄 Làm mới" for t, d in _nut(kb))
    assert all(len(d.encode()) <= 64 for _, d in nut)
    # Tên dài bị cắt cho vừa nút.
    _c, kb = M.man_gio_ds([M.NhomGio(-1, "x" * 80, False, True)])
    assert len(_nut(kb)[0][0]) < 40


def test_man_hinh_mot_nhom_chi_hien_viec_nguoc_lai():
    _c, kb = M.man_gio_nhom(M.NhomGio(C, "Nhóm C", False, True))
    assert [t for t, _ in _nut(kb)][:2] == ["🔒 Đóng nhóm này", "✅ Theo lịch"]
    chu, kb = M.man_gio_nhom(M.NhomGio(C, "<Nhóm>", True, False))
    assert "&lt;Nhóm&gt;" in chu and "đang đóng" in chu and "Ngoài lịch" in chu
    assert [t for t, _ in _nut(kb)][:2] == ["🔓 Mở nhóm này", "⬜ Theo lịch"]
    _c, kb = M.man_gio_nhom(M.NhomGio(C, "Nhóm C", None, True))
    assert [d for _, d in _nut(kb)][:2] == [f"m:giog:dong:{C}", f"m:giog:mo:{C}"]


def test_menu_danh_sach_doc_trang_thai_that():
    context, bot, db = _moi_truong(G.Lich(bat=True, bo={D}))
    bot.nhom_quyen[C] = G.CLOSED
    da = _bam_menu(context, "m:gion")
    chu = da["sua"][-1]
    assert "Chọn nhóm</b> (3)" in chu and "đang mở: <b>2</b>" in chu and "đang đóng: <b>1</b>" in chu


def test_menu_mo_rieng_mot_nhom():
    context, bot, db = _moi_truong()
    bot.nhom_quyen[C] = G.CLOSED
    da = _bam_menu(context, f"m:gion1:{C}")
    assert "đang đóng" in da["sua"][-1] and da["nut"][0] == f"m:giog:mo:{C}"
    da = _bam_menu(context, f"m:giog:mo:{C}")
    assert [(g, p) for g, p, _ in bot.quyen] == [(C, G.OPEN)], "chỉ đúng nhóm đó"
    assert da["tra_loi"] == [("🔓 Đã mở nhóm", False)]
    assert "đang mở" in da["sua"][-1], "vẽ lại màn hình nhóm với trạng thái mới"
    # Bot logs ghi tên nhóm; không tính là "lần đóng/mở gần nhất" của lịch.
    assert any(c == LOG and f"Nhóm {C}" in t and "Đã mở 1 nhóm" in t for c, t, _ in bot.gui)
    assert asyncio.run(db.get_setting("gio:cuoi")) is None


def test_menu_nhom_loi_thi_bao_ly_do_mot_lan():
    context, bot, db = _moi_truong()
    bot.khong_quyen.add(A)
    da = _bam_menu(context, f"m:giog:dong:{A}")
    assert bot.quyen == []
    assert da["tra_loi"] == [("Không đóng được: bot thiếu quyền Ban users ở nhóm này", True)]


def test_menu_nhom_la_khong_lam_gi():
    context, bot, db = _moi_truong()
    _bam_menu(context, "m:giog:dong:-100999")
    _bam_menu(context, "m:giog:dong:abc")
    assert bot.quyen == []
    da = _bam_menu(context, "m:gion1:-100999")
    assert "không còn trong danh sách" in da["sua"][-1]


def test_menu_cho_nhom_ra_vao_lich():
    context, bot, db = _moi_truong()
    _bam_menu(context, f"m:giol:{C}")
    assert asyncio.run(B._doc_lich(db)).bo == {C}
    da = _bam_menu(context, f"m:giol:{C}")
    assert asyncio.run(B._doc_lich(db)).bo == set()
    assert da["tra_loi"] == [("Nhóm này theo lịch trở lại", False)]


def test_admin_mot_nhom_khong_xem_duoc_danh_sach():
    context, bot, db = _moi_truong()
    for data in ("m:gion", f"m:gion1:{C}", f"m:giog:mo:{C}", f"m:giol:{C}"):
        da = _bam_menu(context, data, user=ADMIN, chat=C)
        assert da["tra_loi"][-1][1] is True and da["sua"] == []
    assert bot.quyen == [] and asyncio.run(B._doc_lich(db)).bo == set()


def test_doi_gio_bang_nut_nhap():
    context, bot, db = _moi_truong(None)
    asyncio.run(db.set_setting(f"nhap:{OWNER}", f"gio:{int(time.time())}"))
    tra_loi: list[str] = []

    async def reply_html(text, **_):
        tra_loi.append(text)
        return SimpleNamespace(message_id=9)

    msg = SimpleNamespace(text="10h 22h30", chat=SimpleNamespace(type=ChatType.PRIVATE, id=OWNER),
                          chat_id=OWNER, message_id=8, reply_html=reply_html)
    update = SimpleNamespace(effective_message=msg,
                             effective_user=SimpleNamespace(id=OWNER, full_name="Chủ"))
    asyncio.run(B.on_nhap_private(update, context))
    lich = asyncio.run(B._doc_lich(db))
    assert (lich.bat, lich.mo, lich.dong) == (True, (10, 0), (22, 30))
    assert any("Giờ mở / đóng nhóm" in t for t in tra_loi), "quay lại màn hình 🕐"


def test_lenh_dong_mo_khong_hien_cho_admin_trong_nhom():
    nhom = {c.command for c in B._GROUP_ADMIN_CMDS}
    assert not nhom & {"close_group", "open_group", "schedule"}
    assert {"close_group", "open_group", "schedule"} <= {c.command for c in B._OWNER_CMDS}
