"""Ba kênh log tách riêng, và phần nhận biết "admin vừa tự tay xoá ai".

Trước đây mọi thứ đổ chung vào LOG_CHAT_ID: tin bot ban spam lẫn với ảnh
trùng bị xoá ở nhóm tài nguyên, khó soát. Nay tách ba kênh:

    BOT     LOG_CHAT_ID         bot tự xử lý spam (như trước)
    SOURCE  SOURCE_LOG_CHAT_ID  bot xoá ảnh/video đăng lại ở nhóm tài nguyên
    MANUAL  MANUAL_LOG_CHAT_ID  admin tự tay xoá người (bot chưa bắt kịp)

SOURCE và MANUAL để trống thì đổ về LOG_CHAT_ID - cài đặt cũ chạy y như cũ.

Phần còn lại là logic thuần (không gọi Telegram) để test được trực tiếp.
"""

from __future__ import annotations

import html

from telegram.constants import ChatMemberStatus

BOT, SOURCE, MANUAL = "bot", "source", "manual"
ALL = (BOT, SOURCE, MANUAL)

NAMES = {BOT: "Bot logs", SOURCE: "Source logs", MANUAL: "Manual logs"}
ENV_NAMES = {BOT: "LOG_CHAT_ID", SOURCE: "SOURCE_LOG_CHAT_ID", MANUAL: "MANUAL_LOG_CHAT_ID"}

# GroupAnonymousBot: admin ẩn danh làm gì thì Telegram ghi là tài khoản này.
ANONYMOUS_ADMIN = 1087968824
# Tài khoản hệ thống của Telegram, không bao giờ là người thật để mà ban:
# 777000 (Telegram), 136817688 (Channel_Bot - "người gửi" của tin kênh),
# 1087968824 (GroupAnonymousBot).
SYSTEM_ACCOUNTS = frozenset({777000, 136817688, ANONYMOUS_ADMIN})

# Caption ảnh/video tối đa 1024 ký tự. Dài hơn thì gửi chữ riêng.
CAPTION_MAX = 1024


def channel_for(cfg, kind: str) -> int | None:
    """chat_id của kênh log cho loại này, đã tính phần đổ về LOG_CHAT_ID."""
    if kind == SOURCE:
        return cfg.source_log_chat_id or cfg.log_chat_id
    if kind == MANUAL:
        return cfg.manual_log_chat_id or cfg.log_chat_id
    return cfg.log_chat_id


def has_own_channel(cfg, kind: str) -> bool:
    """Loại log này có kênh riêng không (hay đang dùng chung LOG_CHAT_ID)."""
    if kind == SOURCE:
        return bool(cfg.source_log_chat_id)
    if kind == MANUAL:
        return bool(cfg.manual_log_chat_id)
    return bool(cfg.log_chat_id)


def manual_removal(
    *,
    old_status: str,
    old_is_member: bool,
    new_status: str,
    actor_id: int,
    actor_is_bot: bool,
    target_id: int,
    target_is_bot: bool,
    bot_id: int,
) -> str | None:
    """Một cập nhật chat_member có phải admin tự tay xoá người không?

    Trả về "ban" (cấm hẳn), "kick" (mời ra, vào lại được), hoặc None.

    Bỏ qua - để khỏi lặp vô tận và khỏi ban oan:
      * chính bot này làm: đã có ở bot logs, và bot ban dây chuyền sang nhóm
        khác cũng sinh cập nhật kiểu này - không bỏ qua là lặp mãi.
      * bot khác làm (bot captcha mời người trượt ra...): không phải ý admin.
        Riêng admin ẩn danh thì Telegram ghi là GroupAnonymousBot - vẫn tính.
      * người tự rời nhóm, người bị xoá là bot, tài khoản hệ thống.
      * gỡ ban (kicked -> left): đó là tha, không phải xoá.
    """
    if actor_id == bot_id:
        return None
    if actor_is_bot and actor_id != ANONYMOUS_ADMIN:
        return None
    if target_is_bot or target_id == actor_id or target_id in SYSTEM_ACCOUNTS:
        return None
    if new_status == ChatMemberStatus.BANNED and old_status != ChatMemberStatus.BANNED:
        return "ban"
    if new_status == ChatMemberStatus.LEFT and (
        old_status == ChatMemberStatus.MEMBER
        or (old_status == ChatMemberStatus.RESTRICTED and old_is_member)
    ):
        return "kick"
    return None


HOW = {
    "ban": "Ban (cấm hẳn)",
    "kick": "Mời ra (vào lại được)",
    "command": "Lệnh /ban gửi cho bot",
}


# Lỗi Telegram khi ban -> câu dễ hiểu. So theo chữ thường, khớp chuỗi con.
# Trước đây log chỉ ghi "bot thiếu quyền?" - đoán mò, trong khi lý do thật
# thường là chuyện khác (nhóm thường, bị bắt đợi, bot đã bị đá ra).
_LOI_BAN = (
    (("not enough rights", "chat_admin_required", "need administrator rights",
      "have no rights"), "bot thiếu quyền Ban users ở nhóm này"),
    (("user_not_participant", "participant_id_invalid", "user not found",
      "member not found"),
     "người này không có trong nhóm (nhóm thường chưa lên supergroup thì không cấm trước được)"),
    (("can't remove chat owner", "user is an administrator", "can't ban members in",
      "user_admin_invalid"), "người này là chủ/admin ở nhóm đó"),
    (("chat not found", "bot is not a member", "bot was kicked", "group chat was deactivated",
      "chat_write_forbidden"), "bot không còn ở nhóm này"),
    (("upgraded to a supergroup", "migrate"), "nhóm đã lên supergroup, ID cũ không dùng được nữa"),
    (("flood control", "retry after", "too many requests"), "Telegram bắt đợi vì gọi quá nhanh"),
    (("timed out", "network", "connection"), "mạng tới Telegram chập chờn"),
)


def ban_error_hint(err: str) -> str:
    """Giải thích ngắn cho lỗi Telegram trả về khi ban. Không nhận ra thì
    trả nguyên văn - thà khó đọc còn hơn đoán sai."""
    thap = (err or "").lower()
    for cac_mau, giai_thich in _LOI_BAN:
        if any(m in thap for m in cac_mau):
            return giai_thich
    return err or "không rõ"


def mention(name: str, uid: int, username: str = "") -> str:
    """Tên bấm được (mở hồ sơ) kèm @username nếu có."""
    ten = html.escape(name or str(uid))
    at = f" (@{html.escape(username)})" if username else ""
    return f'<a href="tg://user?id={uid}">{ten}</a>{at}'


def manual_log_text(
    *,
    group: str,
    group_id: int,
    name: str,
    username: str,
    uid: int,
    admin: str,
    admin_id: int,
    how: str,
    removed: int,
    exempt: int,
    failed: list[tuple[str, str]] | int,
    note: str = "",
    kept: list[str] | tuple[str, ...] = (),
    chosen_by: str = "",
) -> str:
    """Nội dung một tin ở manual logs.

    failed: [(tên nhóm, lỗi Telegram trả về)] - mỗi nhóm không xoá được ghi
    một dòng kèm lý do, để admin biết đúng nhóm nào cần sửa gì.
    kept: tên các nhóm admin bỏ tick - giữ người này lại (xem kick_choice.py).
    Có nhóm giữ lại thì nhóm còn tick bot chỉ mời ra.
    chosen_by: ai chọn xoá ở đâu, hoặc "hết giờ" - để biết vì sao lại thế.
    """
    chi_tiet = failed if isinstance(failed, list) else []
    so_loi = len(failed) if isinstance(failed, list) else failed
    if admin_id == ANONYMOUS_ADMIN:
        ai_xoa = "<b>Admin ẩn danh</b>"
    else:
        ai_xoa = f"{html.escape(admin or str(admin_id))} (<code>{admin_id}</code>)"
    noi = (
        f"{html.escape(group)} (<code>{group_id}</code>)" if group_id
        else html.escape(group or "chat riêng với bot")
    )
    # Lệnh /ban xoá ở mọi nhóm; ban/kick tay thì nhóm gốc admin đã tự xoá.
    them = f"<b>{removed}</b> nhóm" if how == "command" else f"<b>{removed}</b> nhóm khác"
    if kept and removed:
        them += " — chỉ mời ra, vào lại được"
    phu = []
    if exempt:
        phu.append(f"miễn {exempt} nhóm: admin/seeding/tin cậy")
    if so_loi:
        phu.append(f"không xoá được ở {so_loi} nhóm")
    if phu:
        them += f" ({'; '.join(phu)})"
    dong = [
        "👮 <b>ADMIN XOÁ TAY</b>",
        f"Nhóm: {noi}",
        f"Người bị xoá: {mention(name, uid, username)} — ID <code>{uid}</code>",
        f"Admin: {ai_xoa}",
        f"Cách: {HOW.get(how, how)}",
        f"Bot xoá {'ở' if how == 'command' else 'thêm ở'}: {them}",
    ]
    for ten_nhom, loi in chi_tiet[:10]:
        dong.append(f"   ✗ {html.escape(ten_nhom)}: {html.escape(ban_error_hint(loi))}")
    if len(chi_tiet) > 10:
        dong.append(f"   … và {len(chi_tiet) - 10} nhóm khác")
    if kept:
        ten = ", ".join(html.escape(k) for k in kept[:10])
        if len(kept) > 10:
            ten += f" và {len(kept) - 10} nhóm khác"
        dong.append(f"🟢 Giữ lại ở: {ten}")
    if chosen_by:
        dong.append(f"Chọn bởi: {chosen_by}")
    if note:
        dong.append(note)
    dong.append(f"Gỡ ở mọi nhóm: <code>/unban {uid}</code> (nhắn riêng bot)")
    return "\n".join(dong)


def not_propagated_note(reason: str, uid: int) -> str:
    """Dòng giải thích vì sao bot chưa xoá người này ở các nhóm khác."""
    return (
        f"⏸ {reason} — bot <b>chưa</b> xoá ở các nhóm khác. "
        f"Muốn xoá ngay: <code>/ban {uid}</code>"
    )
