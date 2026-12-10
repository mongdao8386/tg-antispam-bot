"""Giờ mở / đóng nhóm: sáng mở, tối đóng, đến giờ bot hỏi trước khi làm.

Đóng nhóm = tắt hết quyền của thành viên (admin vẫn nhắn được). Mở nhóm = bật
lại ĐÚNG bộ quyền nhóm vẫn dùng (OPEN bên dưới), không phải "bật hết": bật hết
là vô tình cho thêm nhạc, file, sticker, link xem trước... mà nhóm cố ý tắt.

Đến giờ, bot nhắn riêng cho owner một câu hỏi kèm hai nút: làm ngay, hoặc bỏ
qua lần này. Không ai bấm sau CHO_PHUT phút thì bot tự làm (tắt được bằng công
tắc "lich_tu_lam" trong ⚙️) - lịch đặt ra là để chạy cả khi owner đang ngủ.

Lịch lưu trong bảng bot_settings nên khởi động lại không mất:
    gio:on     "1" / "0"
    gio:mo     "11:00"
    gio:dong   "23:00"
    gio:bo     các nhóm KHÔNG theo lịch, "id,id"
    gio:cuoi   lần đóng/mở gần nhất, "dong:<epoch>" / "mo:<epoch>"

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

# Bao lâu sau câu hỏi thì coi như không ai trả lời.
CHO_PHUT = 10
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
        luc = luc or now()
        ung_vien = []
        for viec, hm in ((MO, self.mo), (DONG, self.dong)):
            t = luc.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
            if t <= luc:
                t += timedelta(days=1)
            ung_vien.append((t, viec))
        t, viec = min(ung_vien)
        return viec, t


# --------------------------------------------------------------------------
# Câu hỏi lúc đến giờ
# --------------------------------------------------------------------------

def ma_nut(lam: bool, viec: str, ts: int) -> str:
    return f"gio:{'lam' if lam else 'bo'}:{viec}:{ts}"


def doc_nut(data: str) -> tuple[bool, str, int] | None:
    """'gio:lam:dong:1765...' -> (làm?, việc, mốc câu hỏi)."""
    p = (data or "").split(":")
    if len(p) != 4 or p[0] != "gio" or p[1] not in ("lam", "bo") or p[2] not in (DONG, MO):
        return None
    try:
        return p[1] == "lam", p[2], int(p[3])
    except ValueError:
        return None


def cau_hoi(viec: str, gio: tuple[int, int], so_nhom: int, tu_lam: bool) -> str:
    if viec == DONG:
        dau = f"🔒 <b>{fmt(gio)} — đến giờ đóng nhóm</b>"
        lam_gi = (f"Đóng <b>{so_nhom}</b> nhóm: tắt hết quyền gửi tin của thành viên "
                  "(admin vẫn nhắn được).")
    else:
        dau = f"🔓 <b>{fmt(gio)} — đến giờ mở nhóm</b>"
        lam_gi = (f"Mở <b>{so_nhom}</b> nhóm: thành viên gửi được tin nhắn, ảnh, video, "
                  "tin nhắn video.")
    sau = (f"Không ai bấm thì {CHO_PHUT} phút nữa bot tự {TEN[viec]}." if tu_lam
           else f"Không ai bấm thì sau {CHO_PHUT} phút bot giữ nguyên, không {TEN[viec]}.")
    return f"{dau}\n\n{lam_gi}\n<i>{sau}</i>"


def ban_phim_hoi(viec: str, ts: int) -> InlineKeyboardMarkup:
    lam = f"{ICON[viec]} {TEN[viec].capitalize()} ngay"
    bo = f"✋ Không {TEN[viec]} hôm nay"
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(lam, callback_data=ma_nut(True, viec, ts)),
        InlineKeyboardButton(bo, callback_data=ma_nut(False, viec, ts)),
    ]])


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
               f"Lần tới: {TEN[viec]} lúc {khi:%H:%M %d/%m}")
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
