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
    failed: int,
    note: str = "",
) -> str:
    """Nội dung một tin ở manual logs."""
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
    phu = []
    if exempt:
        phu.append(f"miễn {exempt} nhóm: admin/seeding/tin cậy")
    if failed:
        phu.append(f"không xoá được ở {failed} nhóm: bot thiếu quyền?")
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
