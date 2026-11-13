"""Menu nút bấm - toàn bộ thao tác quản trị trong vài lần chạm.

TRIẾT LÝ
Rose, Combot, Shieldy đều đi theo lối "gõ lệnh, đọc hướng dẫn". Với 45 lệnh
thì người dùng phải nhớ tên, nhớ cú pháp, nhớ lệnh nào đi với lệnh nào. Bot này
đảo lại: MỌI thứ đều đến được từ /start bằng nút, lệnh gõ chỉ là đường tắt cho
người đã quen.

Mỗi màn hình trả lời đúng ba câu: đang có gì, làm được gì tiếp, quay lại đâu.

Module này chỉ DỰNG văn bản và bàn phím từ dữ liệu đã có sẵn - không gọi
Telegram, không đụng database - nên kiểm thử được mà không cần bot chạy.
Phần xử lý nút nằm ở bot.py (on_menu_button).

Mã callback: "m:<màn hình>[:<tham số>]". Tiền tố "m:" để không đụng "p:"
(bảng cũ) và "cap:" (captcha).
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

# Mỗi màn hình hiển thị tối đa bấy nhiêu dòng danh sách. Quá thì ghi "...và N
# mục nữa" và chỉ sang lệnh /list_* để xem hết.
TOI_DA_DONG = 15


def _nut(nhan: str, ma: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(nhan, callback_data=f"m:{ma}")


def _ve_menu() -> list[InlineKeyboardButton]:
    return [_nut("◀️ Menu", "main")]


def _cat(ds: list[str]) -> str:
    """Rút gọn danh sách dài cho vừa một màn hình điện thoại."""
    if not ds:
        return "  <i>(trống)</i>"
    ra = "\n".join(f"• {d}" for d in ds[:TOI_DA_DONG])
    if len(ds) > TOI_DA_DONG:
        ra += f"\n  <i>...và {len(ds) - TOI_DA_DONG} mục nữa</i>"
    return ra


# --------------------------------------------------------------------------
# Màn hình chính
# --------------------------------------------------------------------------

@dataclass
class TomTat:
    """Số liệu để vẽ màn hình chính."""
    so_nhom: int
    che_do: str            # ban / mute / delete / report
    dang_ngung: bool
    ban_24h: int
    so_tu_cam: int
    so_seeding: int
    so_chien_dich: int
    captcha: bool = False


def man_chinh(tt: TomTat, la_owner: bool) -> tuple[str, InlineKeyboardMarkup]:
    trang_thai = "⏸ <b>ĐANG NGƯNG</b>" if tt.dang_ngung else (
        "🧪 chế độ thử (chỉ ghi log)" if tt.che_do == "report" else f"🟢 đang chạy · {tt.che_do}"
    )
    chu = (
        "🛡 <b>Bot chống spam</b>\n"
        f"{trang_thai}\n"
        f"Nhóm: <b>{tt.so_nhom}</b> · Ban 24h: <b>{tt.ban_24h}</b>"
        f" · Từ cấm: <b>{tt.so_tu_cam}</b> · Seeding: <b>{tt.so_seeding}</b>\n"
        + (f"📡 Đang theo dõi <b>{tt.so_chien_dich}</b> chiến dịch rải\n" if tt.so_chien_dich else "")
        + ("🔐 Captcha đang bật\n" if tt.captcha else "")
        + "\n<i>Nhắn ở đây = áp dụng cho mọi nhóm. Muốn riêng một nhóm thì gõ lệnh trong nhóm đó.</i>"
    )
    hang_nhanh = (
        [_nut("▶️ Bật lại", "resume")] if tt.dang_ngung
        else [_nut("⏸ Ngưng 30'", "pause:30"), _nut("⏸ Ngưng 2h", "pause:120")]
    )
    hang_che_do = (
        [_nut("🔨 Bật ban lại", "act:ban")] if tt.che_do == "report"
        else [_nut("🧪 Chế độ thử (không ban)", "act:report")]
    )
    ban_phim = [
        [_nut("👥 Acc seeding", "seed"), _nut("🏘 Nhóm tham gia", "nhom")],
        [_nut("🚫 Từ cấm", "tucam"), _nut("🔗 Link & @", "link")],
        [_nut("⚙️ Công tắc", "ct"), _nut("📡 Chiến dịch", "cd")],
        [_nut("🧠 Đã học", "hoc"), _nut("📋 Ban gần đây", "ban")],
        [_nut("↩️ Gỡ ban vừa rồi", "undo")],
        hang_nhanh,
        hang_che_do,
        [_nut("📊 Trạng thái chi tiết", "tt"), _nut("📖 Hướng dẫn", "hd")],
    ]
    return chu, InlineKeyboardMarkup(ban_phim)


# --------------------------------------------------------------------------
# Acc seeding
# --------------------------------------------------------------------------

def man_seeding(ids: list[int], ten: dict[int, str]) -> tuple[str, InlineKeyboardMarkup]:
    dong = [f"{html.escape(ten[u])} (<code>{u}</code>)" if ten.get(u) else f"<code>{u}</code>"
            for u in ids]
    chu = (
        "👥 <b>Acc seeding</b> — được phép forward, nhắc @, đăng trùng nhau\n"
        f"Áp dụng mọi nhóm ({len(ids)}):\n{_cat(dong)}\n\n"
        "<i>Cách nhanh nhất: bảo từng acc bấm Start với bot, rồi bấm 🔍 Quét.</i>"
    )
    return chu, InlineKeyboardMarkup([
        [_nut("📋 Ai đã bấm Start (ID)", "starters"), _nut("🔍 Quét tự động", "scan")],
        [_nut("➕ Thêm ID / @username", "nhap:user"), _nut("➖ Bớt", "nhap:deluser")],
        _ve_menu(),
    ])


def man_starters(bang: str, so_moi: int) -> tuple[str, InlineKeyboardMarkup]:
    """Danh sách người đã bấm Start, kèm ID để copy và nút thêm hàng loạt."""
    hang = []
    if so_moi:
        hang.append([_nut(f"➕ Thêm cả {so_moi} acc làm seeding", "seedall")])
    hang.append([_nut("◀️ Acc seeding", "seed"), *_ve_menu()])
    return bang, InlineKeyboardMarkup(hang)


# --------------------------------------------------------------------------
# Nhóm cho acc seeding tham gia (xem thamgia.py)
# --------------------------------------------------------------------------

# Telegram giới hạn 100 nút một bàn phím; chừa chỗ cho các nút điều khiển.
TOI_DA_NUT_NHOM = 40


def ma_nut_nhom(link: str) -> str:
    """'t.me/abc' -> 'abc', 't.me/+MA' -> '+MA'. Đủ ngắn cho callback_data (64 byte)."""
    return link.removeprefix("t.me/")


def man_nhom(
    nhom: list[tuple[str, str]], da_vao: dict[str, int],
    so_seeding: int, so_tu_dong: int, co_tu_dong: bool,
) -> tuple[str, InlineKeyboardMarkup]:
    """nhom: [(link, tên)]; da_vao: {link: số acc đã vào}."""
    dong = []
    for i, (link, ten) in enumerate(nhom, 1):
        nhan = f"<b>{html.escape(ten)}</b> — {html.escape(link)}" if ten else html.escape(link)
        n = da_vao.get(link, 0)
        dong.append(f"{i}. {nhan}" + (f" · <i>{n} acc đã vào</i>" if n else ""))
    chu = (
        f"🏘 <b>Nhóm cho acc seeding tham gia</b> ({len(nhom)})\n"
        + ("\n".join(dong[:TOI_DA_NUT_NHOM]) if dong else "  <i>(trống)</i>")
        + (f"\n  <i>...và {len(dong) - TOI_DA_NUT_NHOM} nhóm nữa</i>" if len(dong) > TOI_DA_NUT_NHOM else "")
        + f"\n\nAcc seeding: <b>{so_seeding}</b> · đã đăng nhập để tự vào: <b>{so_tu_dong}</b>\n"
        + ("<i>Thêm link là các acc đã đăng nhập tự vào luôn. Bấm tên nhóm để mở, 🗑 để xoá.</i>"
           if co_tu_dong else
           "<i>Chưa bật tự vào (thiếu API_ID/API_HASH hoặc gói telethon) - "
           "acc seeding sẽ nhận danh sách link để tự bấm.</i>")
    )
    hang = [
        [InlineKeyboardButton(f"{i}. {ten or link}"[:40], url=f"https://{link}"),
         _nut("🗑", f"nx:{ma_nut_nhom(link)}")]
        for i, (link, ten) in enumerate(nhom[:TOI_DA_NUT_NHOM], 1)
    ]
    hang.append([_nut("➕ Thêm link", "nhap:nhom"), _nut("📥 Lấy nhóm bot đang quản lý", "nhomlay")])
    hang.append([_nut("🚀 Cho acc vào ngay", "nhomchay"), _nut("📨 Gửi lại lời mời", "nhommoi")])
    if len(nhom) > 1:
        hang.append([_nut("🗑 Xoá tất cả", "nhomxoahet")])
    hang.append(_ve_menu())
    return chu, InlineKeyboardMarkup(hang)


# Phía acc seeding: mã callback "tg:..." (acc seeding không phải admin nên
# không đi qua on_menu_button).

def loi_moi(so_nhom: int, co_tu_dong: bool) -> tuple[str, InlineKeyboardMarkup]:
    chu = (
        "👋 Bạn vừa được thêm làm <b>acc seeding</b>.\n\n"
        f"Có <b>{so_nhom}</b> nhóm cần tham gia. Bạn muốn bot <b>tự cho bạn vào</b> "
        "các nhóm, hay để bạn <b>tự vào</b>?"
    )
    hang = []
    if co_tu_dong:
        hang.append([InlineKeyboardButton("🤖 Tự động tham gia", callback_data="tg:auto")])
    hang.append([InlineKeyboardButton("🙋 Để tôi tự vào", callback_data="tg:tay")])
    if co_tu_dong:
        chu += (
            "\n\n<i>Tự động: đăng nhập một lần bằng số điện thoại + mã Telegram gửi về app. "
            "Bot giữ phiên đăng nhập để vào hộ, kể cả nhóm thêm sau này. "
            "Huỷ lúc nào cũng được.</i>"
        )
    return chu, InlineKeyboardMarkup(hang)


def ds_link_tu_vao(
    nhom: list[tuple[str, str]], ket_qua: dict[str, str], co_tu_dong: bool,
) -> tuple[str, InlineKeyboardMarkup]:
    """Danh sách link dạng nút để acc tự bấm vào. ket_qua: {link: 'ok'|...}."""
    if not nhom:
        return "Hiện chưa có nhóm nào cần tham gia. Có nhóm mới bot sẽ nhắn bạn.", InlineKeyboardMarkup([])
    con = [(l, t) for l, t in nhom if ket_qua.get(l) != "ok"]
    chu = (
        f"🙋 <b>Bấm từng nút để vào nhóm</b> ({len(con)}/{len(nhom)} nhóm chưa vào)\n"
        "<i>Vào xong nhóm nào thì quay lại bấm nhóm tiếp theo.</i>"
    )
    hang = [
        [InlineKeyboardButton(f"➡️ {t or l}"[:40], url=f"https://{l}")]
        for l, t in con[:TOI_DA_NUT_NHOM]
    ]
    if co_tu_dong:
        hang.append([InlineKeyboardButton("🤖 Chuyển sang tự động", callback_data="tg:auto")])
    return chu, InlineKeyboardMarkup(hang)


def ban_phim_ma(so_da_bam: int) -> tuple[str, InlineKeyboardMarkup]:
    """Bàn phím số để nhập mã đăng nhập - mã không bao giờ thành tin nhắn."""
    chu = (
        "🔢 Telegram vừa gửi <b>mã đăng nhập</b> vào app Telegram của bạn "
        "(tin từ tài khoản <b>Telegram</b>).\n\n"
        "Bấm mã trên bàn phím dưới đây. <b>Đừng gõ mã thành tin nhắn</b> - "
        "Telegram sẽ huỷ mã ngay.\n\n"
        f"Mã: <code>{'●' * so_da_bam or '—'}</code>"
    )
    so = lambda d: InlineKeyboardButton(d, callback_data=f"tg:so:{d}")  # noqa: E731
    return chu, InlineKeyboardMarkup([
        [so("1"), so("2"), so("3")],
        [so("4"), so("5"), so("6")],
        [so("7"), so("8"), so("9")],
        [InlineKeyboardButton("⌫", callback_data="tg:xoa"), so("0"),
         InlineKeyboardButton("✅ Xong", callback_data="tg:xong")],
        [InlineKeyboardButton("✖️ Huỷ", callback_data="tg:huy")],
    ])


# --------------------------------------------------------------------------
# Từ cấm
# --------------------------------------------------------------------------

def man_tu_cam(so_tu: int, bo_da_nap: dict[str, tuple[str, bool, int]]) -> tuple[str, InlineKeyboardMarkup]:
    """bo_da_nap: khoá -> (nhãn, đã nạp?, số cụm)."""
    chu = (
        "🚫 <b>Từ cấm</b> — ai gửi là ban ngay (có xét ngữ cảnh)\n"
        f"Đang có <b>{so_tu}</b> cụm áp dụng mọi nhóm.\n\n"
        "Bấm một bộ dựng sẵn để nạp / gỡ:"
    )
    hang = [
        [_nut(f"{'✅' if nap else '⬜'} {nhan} ({n})", f"preset:{khoa}")]
        for khoa, (nhan, nap, n) in bo_da_nap.items()
    ]
    hang.append([_nut("➕ Thêm cụm từ", "nhap:word"), _nut("➖ Bớt", "nhap:delword")])
    hang.append([_nut("📋 Xem hết", "ds:word"), *_ve_menu()])
    return chu, InlineKeyboardMarkup(hang)


# --------------------------------------------------------------------------
# Link & @
# --------------------------------------------------------------------------

def man_link(domains: list[str], usernames: list[str], phones: list[str]) -> tuple[str, InlineKeyboardMarkup]:
    chu = (
        "🔗 <b>Được phép xuất hiện</b> (mọi nhóm)\n\n"
        f"<b>Link</b> ({len(domains)}):\n{_cat([html.escape(d) for d in sorted(domains)])}\n\n"
        f"<b>@username</b> ({len(usernames)}):\n{_cat(['@' + html.escape(u) for u in sorted(usernames)])}\n\n"
        f"<b>Số điện thoại</b> ({len(phones)}):\n{_cat([html.escape(p) for p in sorted(phones)])}\n\n"
        "<i>Link/@/số ngoài danh sách này bị chặn (nếu công tắc tương ứng đang bật). "
        "Admin nhóm tự động được phép nhắc @.</i>"
    )
    return chu, InlineKeyboardMarkup([
        [_nut("➕ Link", "nhap:link"), _nut("➕ @username", "nhap:at"), _nut("➕ Số ĐT", "nhap:phone")],
        [_nut("➖ Bớt link", "nhap:dellink"), _nut("➖ Bớt @", "nhap:delat")],
        _ve_menu(),
    ])


# --------------------------------------------------------------------------
# Các màn hình chỉ-đọc: bọc văn bản có sẵn bằng nút quay lại
# --------------------------------------------------------------------------

def man_van_ban(chu: str, them: list[list[InlineKeyboardButton]] | None = None) -> tuple[str, InlineKeyboardMarkup]:
    return chu, InlineKeyboardMarkup([*(them or []), _ve_menu()])


def man_cong_tac(co: dict[str, bool], nhan: dict[str, str]) -> tuple[str, InlineKeyboardMarkup]:
    chu = (
        "⚙️ <b>Công tắc</b>\n\n"
        "Bấm để đảo trạng thái. Có hiệu lực ngay, không cần khởi động lại.\n"
        "<i>Bot tự tắt được vài công tắc ở đây khi bạn gỡ ban một luật quá nhiều lần — xem 🧠 Đã học.</i>"
    )
    hang = [[_nut(f"{'✅' if co[t] else '⬜'}  {nhan[t]}", f"cong:{t}")] for t in nhan]
    hang.append(_ve_menu())
    return chu, InlineKeyboardMarkup(hang)


# --------------------------------------------------------------------------
# Nhập liệu: mỗi loại một câu hỏi, trả lời xong là xong
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class CachNhap:
    hoi: str                     # câu hỏi hiện cho người dùng
    lenh: str                    # lệnh gõ tương đương (để nhắc)
    ve: str = "main"             # màn hình quay về sau khi xong


NHAP: dict[str, CachNhap] = {
    "user":    CachNhap("Gửi <b>ID hoặc @username</b> của acc seeding.\nNhiều acc: cách nhau bằng dấu phẩy.", "/add_user", "seed"),
    "deluser": CachNhap("Gửi <b>ID hoặc @username</b> cần bớt khỏi danh sách seeding.", "/delete_user", "seed"),
    "word":    CachNhap("Gửi <b>cụm từ</b> cần cấm.\nNhiều cụm: cách nhau bằng dấu phẩy. VD: <code>lừa đảo, scam</code>", "/add_word", "tucam"),
    "delword": CachNhap("Gửi <b>cụm từ</b> cần bỏ cấm.", "/delete_word", "tucam"),
    "link":    CachNhap("Gửi <b>domain</b> được phép. VD: <code>shopee.vn</code> hoặc <code>t.me/kenhcuaban</code>", "/add_link", "link"),
    "dellink": CachNhap("Gửi <b>domain</b> cần bỏ khỏi danh sách cho phép.", "/delete_link", "link"),
    "at":      CachNhap("Gửi <b>@username</b> được phép nhắc tới.", "/add_username", "link"),
    "delat":   CachNhap("Gửi <b>@username</b> cần bỏ khỏi danh sách cho phép.", "/delete_username", "link"),
    "phone":   CachNhap("Gửi <b>số điện thoại</b> được phép xuất hiện.", "/add_phone", "link"),
    "nhom":    CachNhap("Gửi <b>link nhóm</b> cho acc seeding tham gia.\nNhiều link: mỗi dòng một link. "
                         "VD: <code>t.me/tennhom</code> hoặc <code>https://t.me/+AbCdEf...</code>", "/add_join", "nhom"),
    "delnhom": CachNhap("Gửi <b>link nhóm</b> (hoặc số thứ tự) cần xoá khỏi danh sách tham gia.", "/delete_join", "nhom"),
    "block":   CachNhap("Gửi <b>ID hoặc @username</b> cần chặn cứng ở mọi nhóm.", "/block_user", "main"),
}


def cau_hoi_nhap(loai: str) -> str:
    c = NHAP[loai]
    return (
        f"✏️ {c.hoi}\n\n"
        f"<i>Trả lời tin này. Hoặc gõ thẳng: <code>{c.lenh} ...</code>. "
        f"Gõ <code>huy</code> để bỏ.</i>"
    )
