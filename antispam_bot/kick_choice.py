"""Admin xoá tay một người còn ở nhiều nhóm: hỏi xoá thêm ở nhóm nào.

Vì sao: khách vào nhiều nhóm, admin chỉ muốn giữ lại ở một nhóm. Trước đây
admin xoá ở một nhóm là bot xoá luôn ở mọi nhóm - không chừa được nhóm nào.

Bây giờ, nếu người đó còn đang ở nhóm khác, bot hỏi trước bằng một danh sách
đúng những nhóm đó, mặc định tick hết:

    ✅ Nhóm B            <- bấm để bỏ tick = giữ người này lại ở nhóm B
    ⬜ Nhóm C — giữ lại
    [🔨 Xoá ở 1 nhóm đã tick] [✋ Không xoá thêm]

  * Tick hết rồi bấm xoá (hoặc không ai bấm) = y như trước: xoá ở mọi nhóm.
  * Bỏ tick vài nhóm = người này là khách, chỉ dọn bớt: nhóm còn tick bot
    chỉ MỜI RA (vào lại được), nhóm bỏ tick giữ nguyên, nhóm họ chưa vào thì
    không đụng tới.
  * Không ai bấm sau CHO_GIAY: làm theo các ô đang tick. Kẻ rải link vẫn bị
    dọn dù admin đi ngủ.

Hỏi người vừa xoá (nhắn riêng, nếu họ đã bấm Start bot), không được thì hỏi
trong kênh manual logs. Người vừa xoá, owner và bot admin bấm được.

File này chỉ có phần thuần: chữ, nút, trạng thái chờ. Phần gọi Telegram ở
bot.py.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from datetime import datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from .group_hours import TZ
from .log_channels import ANONYMOUS_ADMIN

TIEN_TO = "xt"
TICK, XOA, THOI = "t", "ok", "no"
# Chưa ai bấm: sau bấy nhiêu giây bot làm theo các ô đang tick. 1 phút thì
# không kịp mở Telegram ra chọn.
CHO_GIAY = 5 * 60
# Đang chọn dở: mỗi lần bấm tick thì cho thêm bấy nhiêu giây kể từ lúc bấm.
GIA_HAN_GIAY = 5 * 60
# Telegram cho tối đa 100 nút một tin. Còn ở nhiều nhóm hơn thế thì khỏi hỏi.
TOI_DA_NHOM = 90
# Tên nhóm dài thì cắt bớt cho nút khỏi bị Telegram cắt mất phần "giữ lại".
TEN_TOI_DA = 40


@dataclass
class Cho:
    """Một câu hỏi đang chờ người bấm."""

    token: str
    chat_id: int
    chat_title: str
    uid: int
    name: str
    username: str
    admin_id: int
    admin_name: str
    how: str
    # (id, tên) các nhóm khác mà người này còn đang ở - đúng thứ tự hiện nút.
    nhom: list[tuple[int, str]]
    # Nhóm đang tick = sẽ xoá.
    chon: set[int]
    # Mốc (epoch) hết giờ chờ.
    han: float
    # (chat, message_id) của tin hỏi.
    tin: list[tuple[int, int]] = field(default_factory=list)

    def con_o(self) -> list[int]:
        return [g for g, _ in self.nhom]

    def tick_het(self) -> bool:
        return set(self.con_o()) <= self.chon

    def giu(self) -> list[str]:
        """Tên các nhóm bỏ tick - giữ người này lại."""
        return [t for g, t in self.nhom if g not in self.chon]

    def dao(self, gid: int) -> bool:
        """Đổi tick một nhóm. False nếu nhóm không nằm trong danh sách."""
        if gid not in self.con_o():
            return False
        if gid in self.chon:
            self.chon.discard(gid)
        else:
            self.chon.add(gid)
        return True


def ghi(cho: dict[str, Cho]) -> str:
    """Trạng thái chờ -> JSON để lưu DB (bot khởi động lại giữa chừng vẫn còn)."""
    return json.dumps({
        k: {
            "chat_id": c.chat_id, "chat_title": c.chat_title, "uid": c.uid,
            "name": c.name, "username": c.username, "admin_id": c.admin_id,
            "admin_name": c.admin_name, "how": c.how,
            "nhom": [[g, t] for g, t in c.nhom], "chon": sorted(c.chon),
            "han": c.han, "tin": [[a, b] for a, b in c.tin],
        }
        for k, c in cho.items()
    }, ensure_ascii=False)


def doc(raw: str | None) -> dict[str, Cho]:
    """Ngược lại của ghi(). Hỏng thì coi như không có gì đang chờ."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return {
            k: Cho(
                token=k, chat_id=int(v["chat_id"]), chat_title=str(v["chat_title"]),
                uid=int(v["uid"]), name=str(v["name"]), username=str(v["username"]),
                admin_id=int(v["admin_id"]), admin_name=str(v["admin_name"]),
                how=str(v["how"]),
                nhom=[(int(g), str(t)) for g, t in v["nhom"]],
                chon={int(g) for g in v["chon"]}, han=float(v["han"]),
                tin=[(int(a), int(b)) for a, b in v["tin"]],
            )
            for k, v in data.items()
        }
    except (ValueError, TypeError, KeyError, AttributeError):
        return {}


# --- Nút -----------------------------------------------------------------------

def ma_nut(token: str, hanh: str, gid: int | None = None) -> str:
    return f"{TIEN_TO}:{token}:{hanh}" + (f":{gid}" if gid is not None else "")


def doc_nut(data: str) -> tuple[str, str, int | None] | None:
    """"xt:<token>:t:<gid>" | "xt:<token>:ok" | "xt:<token>:no" -> (token, hành, gid)."""
    phan = data.split(":")
    if len(phan) < 3 or phan[0] != TIEN_TO or not phan[1]:
        return None
    token, hanh = phan[1], phan[2]
    if hanh == TICK and len(phan) == 4:
        try:
            return token, hanh, int(phan[3])
        except ValueError:
            return None
    if hanh in (XOA, THOI) and len(phan) == 3:
        return token, hanh, None
    return None


def _ngan(ten: str) -> str:
    ten = " ".join((ten or "?").split())
    return ten if len(ten) <= TEN_TOI_DA else ten[: TEN_TOI_DA - 1] + "…"


def ban_phim(c: Cho) -> InlineKeyboardMarkup:
    hang = [
        [InlineKeyboardButton(
            f"✅ {_ngan(t)}" if g in c.chon else f"⬜ {_ngan(t)} — giữ lại",
            callback_data=ma_nut(c.token, TICK, g),
        )]
        for g, t in c.nhom
    ]
    so = len([g for g in c.con_o() if g in c.chon])
    cuoi = []
    if c.tick_het():
        cuoi.append(InlineKeyboardButton("🔨 Xoá ở mọi nhóm", callback_data=ma_nut(c.token, XOA)))
    elif so:
        cuoi.append(InlineKeyboardButton(
            f"🔨 Xoá ở {so} nhóm đã tick", callback_data=ma_nut(c.token, XOA)
        ))
    cuoi.append(InlineKeyboardButton("✋ Không xoá thêm", callback_data=ma_nut(c.token, THOI)))
    hang.append(cuoi)
    return InlineKeyboardMarkup(hang)


# --- Chữ -----------------------------------------------------------------------

def _gio(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%H:%M")


def cau_hoi(c: Cho) -> str:
    ai = "Admin ẩn danh" if c.admin_id == ANONYMOUS_ADMIN else (c.admin_name or str(c.admin_id))
    noi = c.chat_title or str(c.chat_id)
    dong = [
        f"👮 <b>{html.escape(ai)}</b> vừa xoá <b>{html.escape(c.name or str(c.uid))}</b> "
        f"(ID <code>{c.uid}</code>) ở <b>{html.escape(noi)}</b>.",
        "",
        f"Người này còn ở <b>{len(c.nhom)}</b> nhóm khác. "
        "Nhóm nào muốn <b>giữ lại</b> thì bấm để bỏ tick:",
    ]
    if not c.tick_het():
        dong.append(
            "• Nhóm còn tick: bot chỉ <b>mời ra</b> (vào lại được). "
            "Nhóm bỏ tick: giữ nguyên."
        )
    dong.append(
        f"⏳ Đến {_gio(c.han)} không ai bấm thì bot "
        + ("xoá ở mọi nhóm." if c.tick_het() else "làm theo các ô đang tick.")
        + f" Mỗi lần bấm tick được thêm {GIA_HAN_GIAY // 60} phút."
    )
    return "\n".join(dong)
