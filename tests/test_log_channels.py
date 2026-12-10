"""Ba kênh log tách riêng, và admin xoá tay -> bot xoá ở mọi nhóm.

Ca quan trọng:
  * cài đặt cũ (chỉ LOG_CHAT_ID) chạy y như cũ - hai kênh mới đổ về đó;
  * bot KHÔNG tự lặp: lượt ban dây chuyền của chính bot sinh cập nhật thành
    viên y như admin ban, không bỏ qua là ban qua ban lại mãi;
  * bot khác (bot captcha...) mời người ra không bị coi là ý admin;
  * công tắc tắt / tạm ngưng / chế độ thử thì không lan, log nói rõ và đưa
    sẵn lệnh /ban;
  * lượt xoá tay không lọt vào bảng offences - không làm bot tự phanh.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from telegram.constants import ChatMemberStatus as S
from telegram.constants import ChatType
from telegram.error import BadRequest, Forbidden, RetryAfter, TimedOut

from antispam_bot import bot as B
from antispam_bot import control
from antispam_bot import log_channels as L
from antispam_bot.config import Config
from antispam_bot.storage import Storage

BOT_ID = 4242
OWNER = 1
ADMIN = 50
SPAM = 777
A, C, D = -100111, -100222, -100333
LOG, SRC, MAN = -100900, -100901, -100902


# --- Chọn kênh ---------------------------------------------------------------

def test_chi_co_log_chat_id_thi_ca_ba_do_ve_do():
    cfg = Config(token="x", log_chat_id=LOG)
    assert [L.channel_for(cfg, k) for k in L.ALL] == [LOG, LOG, LOG]
    assert [L.has_own_channel(cfg, k) for k in L.ALL] == [True, False, False]


def test_kenh_rieng_thi_tach_rieng():
    cfg = Config(token="x", log_chat_id=LOG, source_log_chat_id=SRC, manual_log_chat_id=MAN)
    assert [L.channel_for(cfg, k) for k in L.ALL] == [LOG, SRC, MAN]


def test_khong_dat_gi_thi_khong_gui_dau_ca():
    cfg = Config(token="x")
    assert [L.channel_for(cfg, k) for k in L.ALL] == [None, None, None]
    assert "chưa đặt LOG_CHAT_ID" in B._dong_logs(cfg, {})


def test_chi_dat_kenh_rieng_ma_khong_co_bot_logs():
    cfg = Config(token="x", manual_log_chat_id=MAN)
    assert L.channel_for(cfg, L.BOT) is None
    assert L.channel_for(cfg, L.SOURCE) is None
    assert L.channel_for(cfg, L.MANUAL) == MAN


def test_doc_tu_env(monkeypatch, tmp_path):
    for k in ("LOG_CHAT_ID", "SOURCE_LOG_CHAT_ID", "MANUAL_LOG_CHAT_ID", "BAN_TAY_MOI_NHOM"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("BOT_TOKEN", "x")
    monkeypatch.setenv("LOG_CHAT_ID", str(LOG))
    monkeypatch.setenv("MANUAL_LOG_CHAT_ID", str(MAN))
    monkeypatch.setenv("BAN_TAY_MOI_NHOM", "false")
    cfg = Config.load(tmp_path / "khong-co.env")
    assert (cfg.log_chat_id, cfg.source_log_chat_id, cfg.manual_log_chat_id) == (LOG, None, MAN)
    assert cfg.ban_tay_moi_nhom is False
    monkeypatch.setenv("SOURCE_LOG_CHAT_ID", "abc")
    with pytest.raises(SystemExit):
        Config.load(tmp_path / "khong-co.env")


def test_dong_tom_tat_luc_khoi_dong():
    cfg = Config(token="x", log_chat_id=LOG, manual_log_chat_id=MAN)
    dong = B._dong_logs(cfg, {L.BOT: True, L.SOURCE: None, L.MANUAL: False})
    assert dong == "Logs: bot ✓ · source → bot logs · manual ✗ xem lỗi ở trên"


# --- Nhận biết admin xoá tay -------------------------------------------------

def _xet(old=S.MEMBER, new=S.BANNED, actor=ADMIN, actor_bot=False, target=SPAM,
         target_bot=False, is_member=True):
    return L.manual_removal(
        old_status=old, old_is_member=is_member, new_status=new,
        actor_id=actor, actor_is_bot=actor_bot, target_id=target,
        target_is_bot=target_bot, bot_id=BOT_ID,
    )


def test_admin_ban_va_admin_moi_ra():
    assert _xet() == "ban"
    assert _xet(new=S.LEFT) == "kick"
    assert _xet(old=S.RESTRICTED, new=S.LEFT) == "kick"
    # Đã rời nhóm rồi admin mới ban (từ danh sách gần đây) vẫn là xoá tay.
    assert _xet(old=S.LEFT, new=S.BANNED) == "ban"


def test_admin_an_danh_van_tinh():
    assert _xet(actor=L.ANONYMOUS_ADMIN, actor_bot=True) == "ban"


def test_nhung_ca_khong_phai_xoa_tay():
    assert _xet(actor=BOT_ID, actor_bot=True) is None, "chính bot ban - không được lặp"
    assert _xet(actor=999, actor_bot=True) is None, "bot khác (bot captcha) mời ra"
    assert _xet(actor=SPAM, new=S.LEFT) is None, "tự rời nhóm"
    assert _xet(target_bot=True) is None, "xoá một con bot"
    assert _xet(target=136817688) is None, "tài khoản hệ thống"
    assert _xet(old=S.BANNED, new=S.LEFT) is None, "gỡ ban là tha, không phải xoá"
    assert _xet(old=S.BANNED, new=S.BANNED) is None
    assert _xet(old=S.RESTRICTED, new=S.LEFT, is_member=False) is None
    assert _xet(new=S.RESTRICTED) is None, "cấm chat không phải xoá"
    assert _xet(old=S.LEFT, new=S.MEMBER) is None


# --- Đầu-cuối: on_chat_member, /ban -----------------------------------------

class _Bot:
    def __init__(self, admins: dict[int, set[int]] | None = None, khong_quyen=()):
        self.id = BOT_ID
        self.username = "chongspam_bot"
        self.admins = admins or {}
        self.khong_quyen = set(khong_quyen)
        self.da_ban: list[tuple[int, int]] = []
        self.da_go: list[tuple[int, int]] = []
        self.gui: list[tuple[int, str]] = []
        self.anh: list[tuple[int, str, str]] = []
        self.anh_loi = False
        # chat_id -> danh sách lỗi ném ra lần lượt ở mỗi lần gọi ban.
        self.loi_ban: dict[int, list[Exception]] = {}
        self.so_lan_ban: dict[int, int] = {}

    async def ban_chat_member(self, chat_id, user_id, **_):
        self.so_lan_ban[chat_id] = self.so_lan_ban.get(chat_id, 0) + 1
        if chat_id in self.khong_quyen:
            raise Forbidden("not enough rights")
        if self.loi_ban.get(chat_id):
            raise self.loi_ban[chat_id].pop(0)
        self.da_ban.append((chat_id, user_id))

    async def unban_chat_member(self, chat_id, user_id, **_):
        self.da_go.append((chat_id, user_id))

    async def get_chat_administrators(self, chat_id):
        return [SimpleNamespace(user=SimpleNamespace(id=i, username=None))
                for i in self.admins.get(chat_id, set())]

    async def send_message(self, chat_id, text, **_):
        self.gui.append((chat_id, text))
        return SimpleNamespace(message_id=1)

    async def send_photo(self, chat_id, photo, caption="", **_):
        if self.anh_loi:
            raise Forbidden("no media rights")
        self.anh.append((chat_id, photo, caption))

    async def send_video(self, chat_id, video, caption="", **_):
        self.anh.append((chat_id, video, caption))

    async def get_chat(self, _x):
        raise Forbidden("chat not found")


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
    db._set_setting("home_group", f"{A},{C},{D}")
    bot = _Bot(admins={A: {ADMIN}, C: {ADMIN}, D: {ADMIN}})
    context = SimpleNamespace(
        application=SimpleNamespace(bot_data={"cfg": cfg, "db": db}),
        bot=bot, job_queue=None, args=[],
    )
    return context, bot, db


def _nguoi(uid, ten="", bot=False, username=None):
    return SimpleNamespace(id=uid, is_bot=bot, full_name=ten or f"Người {uid}",
                           username=username)


def _cap_nhat(chat=A, actor=ADMIN, actor_bot=False, target=SPAM, old=S.MEMBER, new=S.BANNED):
    return SimpleNamespace(chat_member=SimpleNamespace(
        chat=SimpleNamespace(id=chat, type=ChatType.SUPERGROUP, title=f"Nhóm {chat}"),
        old_chat_member=SimpleNamespace(status=old, is_member=True),
        new_chat_member=SimpleNamespace(
            status=new, user=_nguoi(target, "Kẻ Rải Link", username="rai_link")
        ),
        from_user=_nguoi(actor, "Admin Tèo", bot=actor_bot),
    ))


def _chay(context, update):
    asyncio.run(B.on_chat_member(update, context))


def test_admin_ban_o_mot_nhom_thi_bot_ban_o_nhom_con_lai():
    context, bot, db = _moi_truong()
    _chay(context, _cap_nhat(chat=A))
    assert sorted(bot.da_ban) == sorted([(C, SPAM), (D, SPAM)]), "nhóm gốc admin đã tự ban"
    assert bot.da_go == []
    # Một tin, đúng kênh manual, đủ thông tin.
    assert len(bot.gui) == 1 and bot.gui[0][0] == MAN
    tin = bot.gui[0][1]
    assert "ADMIN XOÁ TAY" in tin and f"<code>{SPAM}</code>" in tin
    assert "Kẻ Rải Link" in tin and "@rai_link" in tin and "Admin Tèo" in tin
    assert "<b>2</b> nhóm khác" in tin and f"/unban {SPAM}" in tin
    # Ghi vào database, và KHÔNG lẫn vào offences (không làm bot tự phanh).
    hang = asyncio.run(db.recent_manual_bans())
    assert len(hang) == 1
    _ts, chat_id, title, uid, name, admin_id, admin_name, how, so = hang[0]
    assert (chat_id, title, uid, admin_id, how, so) == (A, f"Nhóm {A}", SPAM, ADMIN, "ban", 3)
    assert asyncio.run(db.count_recent_bans(60)) == 0


def test_luot_ban_day_chuyen_cua_chinh_bot_khong_lap_lai():
    context, bot, db = _moi_truong()
    _chay(context, _cap_nhat(chat=A))
    # Telegram gửi về cập nhật cho C và D, người làm là chính bot.
    for g in (C, D):
        _chay(context, _cap_nhat(chat=g, actor=BOT_ID, actor_bot=True))
    assert len(bot.da_ban) == 2 and len(bot.gui) == 1
    assert len(asyncio.run(db.recent_manual_bans())) == 1


def test_admin_ban_cung_nguoi_o_hai_nhom_lien_tay_chi_chay_mot_lan():
    context, bot, db = _moi_truong()
    _chay(context, _cap_nhat(chat=A))
    _chay(context, _cap_nhat(chat=C))
    assert len(bot.da_ban) == 2 and len(bot.gui) == 1


def test_bot_khac_moi_ra_thi_bo_qua():
    context, bot, db = _moi_truong()
    _chay(context, _cap_nhat(actor=999, actor_bot=True, new=S.LEFT))
    assert bot.da_ban == [] and bot.gui == []


def test_admin_moi_ra_thi_nhom_khac_cung_chi_moi_ra():
    context, bot, db = _moi_truong()
    _chay(context, _cap_nhat(chat=A, new=S.LEFT))
    assert sorted(bot.da_ban) == sorted([(C, SPAM), (D, SPAM)])
    assert sorted(bot.da_go) == sorted([(C, SPAM), (D, SPAM)]), "vào lại được như nhóm gốc"
    assert "Mời ra" in bot.gui[0][1]


def test_mien_o_nhom_co_admin_seeding_va_bao_nhom_loi():
    context, bot, db = _moi_truong()
    bot.admins[C] = {ADMIN, SPAM}       # ở C người này là admin
    bot.khong_quyen = {D}               # ở D bot thiếu quyền
    _chay(context, _cap_nhat(chat=A))
    assert bot.da_ban == []
    tin = bot.gui[0][1]
    assert "<b>0</b> nhóm khác" in tin and "miễn 1 nhóm" in tin and "không xoá được ở 1 nhóm" in tin
    # Ghi đúng nhóm nào và lý do thật, không đoán "thiếu quyền?" cho mọi ca.
    assert f"✗ {D}: bot thiếu quyền Ban users ở nhóm này" in tin
    assert "thiếu quyền?" not in tin


def test_telegram_bat_doi_hay_mang_chap_chon_thi_thu_lai_mot_lan(monkeypatch):
    async def khong_doi(_giay):
        return None
    monkeypatch.setattr(B.asyncio, "sleep", khong_doi)
    context, bot, db = _moi_truong()
    bot.loi_ban = {C: [RetryAfter(3)], D: [TimedOut()]}
    _chay(context, _cap_nhat(chat=A))
    assert sorted(bot.da_ban) == sorted([(C, SPAM), (D, SPAM)])
    assert bot.so_lan_ban == {C: 2, D: 2}
    assert "không xoá được" not in bot.gui[0][1]


def test_loi_lan_hai_hoac_loi_khac_thi_bao_nguyen_van(monkeypatch):
    async def khong_doi(_giay):
        return None
    monkeypatch.setattr(B.asyncio, "sleep", khong_doi)
    context, bot, db = _moi_truong()
    bot.loi_ban = {
        C: [RetryAfter(3), RetryAfter(3)],                     # thử lại vẫn hỏng
        D: [BadRequest("Something brand new happened")],     # lỗi lạ: không thử lại
    }
    _chay(context, _cap_nhat(chat=A))
    assert bot.da_ban == [] and bot.so_lan_ban == {C: 2, D: 1}
    tin = bot.gui[0][1]
    assert "không xoá được ở 2 nhóm" in tin
    assert f"✗ {C}: Telegram bắt đợi vì gọi quá nhanh" in tin
    assert f"✗ {D}: Something brand new happened" in tin


@pytest.mark.parametrize("loi, y", [
    ("Not enough rights to restrict/unrestrict chat member", "thiếu quyền"),
    ("Bad Request: user_not_participant", "không có trong nhóm"),
    ("Bad Request: PARTICIPANT_ID_INVALID", "không có trong nhóm"),
    ("Bad Request: can't remove chat owner", "chủ/admin"),
    ("Bad Request: user is an administrator of the chat", "chủ/admin"),
    ("Forbidden: bot was kicked from the supergroup chat", "không còn ở nhóm"),
    ("Bad Request: chat not found", "không còn ở nhóm"),
    ("Flood control exceeded. Retry in 7 seconds", "bắt đợi"),
    ("Timed out", "chập chờn"),
])
def test_giai_thich_loi_ban(loi, y):
    assert y in L.ban_error_hint(loi)


def test_loi_khong_nhan_ra_thi_giu_nguyen_van():
    assert L.ban_error_hint("Bad Request: điều gì đó mới") == "Bad Request: điều gì đó mới"
    assert L.ban_error_hint("") == "không rõ"


@pytest.mark.parametrize("tat, chu", [
    ("cong_tac", "đang TẮT"),
    ("tam_ngung", "tạm ngưng"),
    ("report", "chế độ thử"),
])
def test_tat_tam_ngung_che_do_thu_thi_khong_lan_nhung_van_ghi_log(tat, chu):
    context, bot, db = _moi_truong()
    if tat == "cong_tac":
        asyncio.run(control.set_flag(db, "ban_tay_moi_nhom", False))
    elif tat == "tam_ngung":
        asyncio.run(control.pause(db, 30))
    else:
        asyncio.run(control.set_action(db, "report"))
    _chay(context, _cap_nhat(chat=A))
    assert bot.da_ban == []
    tin = bot.gui[0][1]
    assert chu in tin and "chưa</b> xoá" in tin and f"<code>/ban {SPAM}</code>" in tin
    assert asyncio.run(db.recent_manual_bans())[0][-1] == 1, "chỉ nhóm gốc"


def test_cong_tac_tat_tu_env():
    context, bot, db = _moi_truong(ban_tay_moi_nhom=False)
    _chay(context, _cap_nhat(chat=A))
    assert bot.da_ban == [] and "đang TẮT" in bot.gui[0][1]


def test_khong_co_kenh_manual_thi_do_ve_bot_logs():
    context, bot, db = _moi_truong(manual_log_chat_id=None)
    _chay(context, _cap_nhat(chat=A))
    assert bot.gui[0][0] == LOG


# --- Lệnh /ban ---------------------------------------------------------------

class _Msg:
    def __init__(self, chat_id, loai, reply=None):
        self.chat_id = chat_id
        self.message_id = 5
        self.chat = SimpleNamespace(type=loai, title=f"Nhóm {chat_id}", id=chat_id)
        self.reply_to_message = reply
        self.da_xoa = False
        self.tra_loi: list[str] = []

    async def delete(self):
        self.da_xoa = True

    async def reply_html(self, text, **_):
        self.tra_loi.append(text)
        return SimpleNamespace(message_id=6)


def _lenh_ban(context, args, *, user=OWNER, chat_id=OWNER, loai=ChatType.PRIVATE, reply=None):
    msg = _Msg(chat_id, loai, reply)
    context.args = args
    update = SimpleNamespace(effective_message=msg, effective_user=_nguoi(user, "Chủ Bot"))
    asyncio.run(B.cmd_ban(update, context))
    return msg


def test_lenh_ban_tu_chat_rieng_xoa_o_moi_nhom():
    context, bot, db = _moi_truong()
    msg = _lenh_ban(context, [str(SPAM)])
    assert sorted(bot.da_ban) == sorted([(A, SPAM), (C, SPAM), (D, SPAM)])
    assert "<b>3</b> nhóm" in msg.tra_loi[0]
    assert bot.gui[0][0] == MAN and "Lệnh /ban" in bot.gui[0][1]
    hang = asyncio.run(db.recent_manual_bans())[0]
    assert (hang[1], hang[3], hang[5], hang[7], hang[8]) == (0, SPAM, OWNER, "command", 3)


def test_lenh_ban_reply_trong_nhom_xoa_luon_tin_do():
    context, bot, db = _moi_truong()
    goc = _Msg(A, ChatType.SUPERGROUP)
    goc.from_user = _nguoi(SPAM, "Kẻ Rải Link")
    msg = _lenh_ban(context, [], user=ADMIN, chat_id=A, loai=ChatType.SUPERGROUP, reply=goc)
    assert goc.da_xoa
    assert sorted(bot.da_ban) == sorted([(A, SPAM), (C, SPAM), (D, SPAM)])
    assert "Kẻ Rải Link" in msg.tra_loi[0]
    assert asyncio.run(db.recent_manual_bans())[0][1] == A


def test_lenh_ban_chay_ca_khi_cong_tac_tat_va_khong_bi_chan_boi_lan_vua_roi():
    """Đúng tình huống 'bot chưa xoá kịp': admin xoá tay khi công tắc tắt, rồi
    gõ /ban ngay sau đó - lệnh phải chạy dù vừa xử lý người này xong."""
    context, bot, db = _moi_truong(ban_tay_moi_nhom=False)
    _chay(context, _cap_nhat(chat=A))
    assert bot.da_ban == []
    _lenh_ban(context, [str(SPAM)])
    assert len(bot.da_ban) == 3


def test_lenh_ban_bo_qua_kenh_va_tai_khoan_he_thong():
    context, bot, db = _moi_truong()
    msg = _lenh_ban(context, ["-100555", "136817688"])
    assert bot.da_ban == [] and bot.gui == []
    assert "/block_user" in msg.tra_loi[0]


def test_lenh_ban_bao_ly_do_nhom_loi_ngay_trong_tra_loi():
    context, bot, db = _moi_truong()
    bot.khong_quyen = {C}
    msg = _lenh_ban(context, [str(SPAM)])
    assert "<b>2</b> nhóm" in msg.tra_loi[0]
    assert f"✗ <code>{C}</code>: bot thiếu quyền Ban users" in msg.tra_loi[0]


def test_lenh_ban_khong_ban_owner():
    context, bot, db = _moi_truong()
    msg = _lenh_ban(context, [str(OWNER)])
    assert bot.da_ban == []
    assert "miễn 3 nhóm" in msg.tra_loi[0]


def test_nguoi_thuong_khong_dung_duoc_lenh_ban():
    context, bot, db = _moi_truong()
    msg = _lenh_ban(context, [str(SPAM)], user=999, chat_id=A, loai=ChatType.SUPERGROUP)
    assert bot.da_ban == [] and msg.da_xoa and msg.tra_loi == []


def test_lenh_manual_bans_liet_ke():
    context, bot, db = _moi_truong()
    _chay(context, _cap_nhat(chat=A))
    msg = _Msg(OWNER, ChatType.PRIVATE)
    update = SimpleNamespace(effective_message=msg, effective_user=_nguoi(OWNER))
    asyncio.run(B.cmd_manual_bans(update, context))
    assert "Kẻ Rải Link" in msg.tra_loi[0] and f"Nhóm {A}" in msg.tra_loi[0]
    assert "Admin Tèo" in msg.tra_loi[0] and "xoá ở 3 nhóm" in msg.tra_loi[0]


# --- Source logs: ảnh/video trùng --------------------------------------------

def _tin_anh(chat=A):
    return SimpleNamespace(
        from_user=_nguoi(SPAM, "Người Đăng"), sender_chat=None, text=None,
        caption="bán xe", photo=[SimpleNamespace(file_id="nho"), SimpleNamespace(file_id="to")],
        video=None,
    )


def _report_nguon(context):
    chat = SimpleNamespace(id=A, title="Kho ảnh")
    asyncio.run(B._report(
        context, chat, _tin_anh(), B.Verdict(reasons=["ảnh đăng lại"]), "delete",
        kind=L.SOURCE,
    ))


def test_source_log_gui_kem_anh_vao_kenh_rieng():
    context, bot, db = _moi_truong(source_log_chat_id=SRC)
    _report_nguon(context)
    assert bot.gui == []
    assert len(bot.anh) == 1
    cid, file_id, caption = bot.anh[0]
    assert (cid, file_id) == (SRC, "to") and "ảnh đăng lại" in caption and "Kho ảnh" in caption


def test_source_log_gui_anh_loi_thi_van_gui_chu():
    context, bot, db = _moi_truong(source_log_chat_id=SRC)
    bot.anh_loi = True
    _report_nguon(context)
    assert len(bot.gui) == 1 and bot.gui[0][0] == SRC


def test_source_log_khong_co_kenh_rieng_thi_ve_bot_logs():
    context, bot, db = _moi_truong()
    _report_nguon(context)
    assert bot.anh[0][0] == LOG


def test_bot_logs_van_la_chu_nhu_cu():
    context, bot, db = _moi_truong(source_log_chat_id=SRC)
    chat = SimpleNamespace(id=A, title="Nhóm chat")
    asyncio.run(B._report(context, chat, _tin_anh(), B.Verdict(reasons=["link lạ"]), "ban"))
    assert bot.anh == [] and bot.gui[0][0] == LOG and "🛡 <b>BAN</b>" in bot.gui[0][1]
