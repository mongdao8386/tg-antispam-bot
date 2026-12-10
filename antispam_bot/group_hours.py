"""Giờ mở / đóng nhóm: sáng mở, tối đóng, bot hỏi trước khi làm.

Đóng nhóm = tắt hết quyền của thành viên (admin vẫn nhắn được). Mở nhóm = bật
lại ĐÚNG bộ quyền nhóm vẫn dùng (OPEN bên dưới), không phải "bật hết": bật hết
là vô tình cho thêm nhạc, file, sticker, link xem trước... mà nhóm cố ý tắt.

TRƯỚC giờ HOI_TRUOC_PHUT phút (22:50 cho giờ đóng 23:00), bot nhắn riêng owner
một câu hỏi kèm nút: đồng ý (đúng giờ thì làm), làm ngay bây giờ, hoặc bỏ qua
lần này. Đúng giờ mà không ai bấm thì bot tự làm (tắt được bằng công tắc
"lich_tu_lam" trong ⚙️) - lịch đặt ra là để chạy cả khi owner đang ngủ. Hỏi
sát giờ mới hỏi thì owner không kịp trả lời.

Lịch lưu trong bảng bot_settings nên khởi động lại không mất:
    gio:on     "1" / "0"
    gio:mo     "11:00"
    gio:dong   "23:00"
    gio:bo     các nhóm KHÔNG theo lịch, "id,id"
    gio:cuoi   lần đóng/mở gần nhất, "dong:<epoch>" / "mo:<epoch>"
    gio:hoi:<việc>    mốc câu hỏi mới nhất         gio:xong:<việc>  câu hỏi đã xử lý
    gio:dongy:<việc>  "<mốc>|<tên>" đã bấm đồng ý  gio:tin:<việc>   tin hỏi "chat:id,..."

Module này chỉ dựng dữ liệu và văn bản - không gọi Telegram - nên kiểm thử
được mà không cần bot chạy. Phần gọi Telegram nằm ở bot.py.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime, time as dtime, timedelta, timezone

from telegram import ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup

try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo("Asia/Ho_Chi_Minh")
except Exception:  # máy thiếu dữ liệu múi giờ: VN không có giờ mùa hè, +7 là đủ
    TZ = timezone(timedelta(hours=7), "UTC+7")

DONG, MO = "dong", "mo"
TEN = {DONG: "đóng", MO: "mở"}
ICON = {DONG: "🔒", MO: "🔓"}

MAC_DINH_MO = (11, 0)
MAC_DINH_DONG = (23, 0)

# Hỏi trước giờ đóng/mở bấy nhiêu phút, để owner kịp trả lời.
HOI_TRUOC_PHUT = 10
# Nút trên câu hỏi cũ còn bấm được bao lâu (kể cả khi bot vừa khởi động lại).
NUT_HET_HAN = 6 * 3600

# Bộ quyền khi MỞ: đúng như nhóm đang cài - gửi tin, ảnh, video, tin nhắn video.
# Nhạc, tin thoại, file, sticker/GIF, link xem trước, bình chọn, mời người,
# ghim, đổi thông tin nhóm: tắt.
OPEN = ChatPermissions(
    can_send_messages=True,
    can_send_photos=True,
    can_send_videos=True,
    can_send_video_notes=True,
    can_send_audios=False,
    can_send_voice_notes=False,
    can_send_documents=False,
    can_send_other_messages=False,
    can_add_web_page_previews=False,
    can_send_polls=False,
    can_invite_users=False,
    can_pin_messages=False,
    can_change_info=False,
    can_manage_topics=False,
)
CLOSED = ChatPermissions.no_permissions()
QUYEN = {MO: OPEN, DONG: CLOSED}

_GUI = (
    "can_send_messages", "can_send_photos", "can_send_videos", "can_send_video_notes",
    "can_send_audios", "can_send_voice_notes", "can_send_documents",
    "can_send_other_messages", "can_add_web_page_previews", "can_send_polls",
)


def is_closed(quyen: ChatPermissions | None) -> bool:
    """Thành viên không gửi được gì cả = nhóm đang đóng."""
    if quyen is None:
        return False
    return not any(getattr(quyen, f, None) for f in _GUI)


def parse_time(raw: str) -> tuple[int, int] | None:
    """'11:00', '11h', '11', '23h30', '7.30', '07:05' -> (giờ, phút)."""
    m = re.fullmatch(r"\s*(\d{1,2})\s*(?:[:h.]\s*(\d{1,2})?)?\s*", (raw or "").lower())
    if not m:
        return None
    gio, phut = int(m.group(1)), int(m.group(2) or 0)
    if gio > 23 or phut > 59:
        return None
    return gio, phut


def fmt(hm: tuple[int, int]) -> str:
    return f"{hm[0]:02d}:{hm[1]:02d}"


def as_time(hm: tuple[int, int]) -> dtime:
    """Giờ có múi giờ VN, để hàng đợi job chạy đúng 11:00 VN chứ không 11:00 UTC."""
    return dtime(hm[0], hm[1], tzinfo=TZ)


def now() -> datetime:
    return datetime.now(TZ)


def lan_toi(hm: tuple[int, int], luc: datetime | None = None) -> datetime:
    """Lần tới đồng hồ chỉ hm (giờ VN), sau thời điểm luc."""
    luc = (luc or now()).astimezone(TZ)
    t = luc.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    return t if t > luc else t + timedelta(days=1)


def gio_hoi(hm: tuple[int, int]) -> tuple[int, int]:
    """Giờ bot hỏi cho việc lúc hm: sớm hơn HOI_TRUOC_PHUT phút (00:05 -> 23:55)."""
    phut = (hm[0] * 60 + hm[1] - HOI_TRUOC_PHUT) % (24 * 60)
    return phut // 60, phut % 60


@dataclass
class Lich:
    bat: bool = False
    mo: tuple[int, int] = MAC_DINH_MO
    dong: tuple[int, int] = MAC_DINH_DONG
    bo: set[int] = field(default_factory=set)   # nhóm không theo lịch

    @classmethod
    def tu_cai_dat(cls, doc: dict[str, str | None]) -> "Lich":
        """Dựng từ các khoá gio:* đã đọc ra từ DB (thiếu/hỏng thì lấy mặc định)."""
        bo: set[int] = set()
        for p in (doc.get("gio:bo") or "").split(","):
            p = p.strip()
            if p.lstrip("-").isdigit():
                bo.add(int(p))
        return cls(
            bat=doc.get("gio:on") == "1",
            mo=parse_time(doc.get("gio:mo") or "") or MAC_DINH_MO,
            dong=parse_time(doc.get("gio:dong") or "") or MAC_DINH_DONG,
            bo=bo,
        )

    def ra_cai_dat(self) -> dict[str, str]:
        return {
            "gio:on": "1" if self.bat else "0",
            "gio:mo": fmt(self.mo),
            "gio:dong": fmt(self.dong),
            "gio:bo": ",".join(str(g) for g in sorted(self.bo)),
        }

    def nhom(self, quan_ly: list[int]) -> list[int]:
        """Các nhóm theo lịch: mọi nhóm đang quản lý trừ nhóm đã loại ra."""
        return [g for g in quan_ly if g not in self.bo]

    def ke_tiep(self, luc: datetime | None = None) -> tuple[str, datetime]:
        """(việc, thời điểm) sắp tới - để hiện "lần tới: đóng lúc 23:00"."""
        t, viec = min((lan_toi(hm, luc), viec) for viec, hm in ((MO, self.mo), (DONG, self.dong)))
        return viec, t

    def gio(self, viec: str) -> tuple[int, int]:
        return self.dong if viec == DONG else self.mo


# --------------------------------------------------------------------------
# Câu hỏi trước giờ
# --------------------------------------------------------------------------

LAM, HEN, BO = "lam", "hen", "bo"   # làm ngay / đồng ý, đúng giờ làm / bỏ qua lần này


def ma_nut(hanh: str, viec: str, ts: int) -> str:
    return f"gio:{hanh}:{viec}:{ts}"


def doc_nut(data: str) -> tuple[str, str, int] | None:
    """'gio:hen:dong:1765...' -> (hành động, việc, mốc câu hỏi)."""
    p = (data or "").split(":")
    if len(p) != 4 or p[0] != "gio" or p[1] not in (LAM, HEN, BO) or p[2] not in (DONG, MO):
        return None
    try:
        return p[1], p[2], int(p[3])
    except ValueError:
        return None


def _viec_nay(viec: str, so_nhom: int) -> str:
    if viec == DONG:
        return (f"Đóng <b>{so_nhom}</b> nhóm: tắt hết quyền gửi tin của thành viên "
                "(admin vẫn nhắn được).")
    return f"Mở <b>{so_nhom}</b> nhóm: thành viên gửi được tin nhắn, ảnh, video, tin nhắn video."


def cau_hoi(viec: str, gio: tuple[int, int], so_nhom: int, tu_lam: bool,
            con_phut: int = HOI_TRUOC_PHUT) -> str:
    dau = f"{ICON[viec]} <b>{fmt(gio)} sẽ {TEN[viec]} nhóm</b> (còn {con_phut} phút)"
    sau = (f"Không ai bấm thì đúng {fmt(gio)} bot tự {TEN[viec]}." if tu_lam
           else f"Phải bấm ✅ thì {fmt(gio)} bot mới {TEN[viec]}; không ai bấm thì giữ nguyên.")
    return f"{dau}\n\n{_viec_nay(viec, so_nhom)}\n<i>{sau}</i>"


def _nut_lam_ngay(viec: str, ts: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(f"{ICON[viec]} {TEN[viec].capitalize()} ngay bây giờ",
                                callback_data=ma_nut(LAM, viec, ts))


def _nut_bo(viec: str, ts: int) -> InlineKeyboardButton:
    return InlineKeyboardButton(f"✋ Không {TEN[viec]} hôm nay", callback_data=ma_nut(BO, viec, ts))


def ban_phim_hoi(viec: str, gio: tuple[int, int], ts: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"✅ Đồng ý, {fmt(gio)} {TEN[viec]}",
                              callback_data=ma_nut(HEN, viec, ts)), _nut_bo(viec, ts)],
        [_nut_lam_ngay(viec, ts)],
    ])


def da_dong_y(viec: str, gio: tuple[int, int], so_nhom: int, boi: str) -> str:
    return (f"✅ <b>Đúng {fmt(gio)} bot sẽ {TEN[viec]} nhóm</b> · {boi} đã đồng ý\n\n"
            f"{_viec_nay(viec, so_nhom)}\n<i>Đổi ý thì bấm bên dưới.</i>")


def ban_phim_da_dong_y(viec: str, ts: int) -> InlineKeyboardMarkup:
    """Đã đồng ý rồi vẫn được đổi ý: làm luôn, hoặc thôi không làm nữa."""
    return InlineKeyboardMarkup([[_nut_lam_ngay(viec, ts), _nut_bo(viec, ts)]])


def ket_qua(
    viec: str, *, xong: int, loi: list[tuple[str, str]], boi: str, luc: datetime | None = None,
) -> str:
    """Báo kết quả - dùng cho cả tin trả lời, câu hỏi đã sửa, và bot logs.

    loi: [(tên nhóm đã thoát HTML, lời giải thích)].
    """
    luc = luc or now()
    dong = (f"{ICON[viec]} <b>Đã {TEN[viec]} {xong} nhóm</b> lúc {luc:%H:%M %d/%m}"
            f" · {boi}")
    if loi:
        dong += f"\n⚠️ Không {TEN[viec]} được {len(loi)} nhóm:"
        for ten, ly_do in loi[:10]:
            dong += f"\n   ✗ {ten}: {html.escape(ly_do)}"
        if len(loi) > 10:
            dong += f"\n   … và {len(loi) - 10} nhóm khác"
    return dong


def bo_qua(viec: str, boi: str, luc: datetime | None = None) -> str:
    luc = luc or now()
    con = "vẫn mở" if viec == DONG else "vẫn đóng"
    return f"✋ <b>Không {TEN[viec]} nhóm</b> lúc {luc:%H:%M %d/%m} · {boi} — nhóm {con}."


def mo_ta(lich: Lich, so_nhom: int, cuoi: str | None = None) -> str:
    """Tóm tắt lịch cho /schedule và menu."""
    if lich.bat:
        viec, khi = lich.ke_tiep()
        dau = (f"⏰ Lịch: <b>BẬT</b> — mở {fmt(lich.mo)}, đóng {fmt(lich.dong)} (giờ VN)\n"
               f"Lần tới: {TEN[viec]} lúc {khi:%H:%M %d/%m} · "
               f"bot hỏi trước {HOI_TRUOC_PHUT} phút")
    else:
        dau = (f"⏰ Lịch: <b>TẮT</b> (đã cài: mở {fmt(lich.mo)}, đóng {fmt(lich.dong)})")
    dau += f"\nNhóm theo lịch: <b>{so_nhom}</b>"
    if lich.bo:
        dau += f" · {len(lich.bo)} nhóm không theo lịch"
    if cuoi:
        viec, _, ts = cuoi.partition(":")
        if viec in TEN and ts.isdigit():
            khi = datetime.fromtimestamp(int(ts), TZ)
            dau += f"\nGần nhất: {TEN[viec]} lúc {khi:%H:%M %d/%m}"
    return dau
