"""Bot chống spam Telegram - hoạt động im lặng.

Nguyên tắc: bot không bao giờ nhắn gì trong nhóm. Tin spam bị xoá, người gửi
bị xử lý, và toàn bộ dấu vết chỉ xuất hiện ở ba kênh log (xem log_channels.py):
LOG_CHAT_ID, SOURCE_LOG_CHAT_ID, MANUAL_LOG_CHAT_ID (nếu có cấu hình).
Lệnh quản trị cũng tự xoá sau vài giây để nhóm luôn sạch.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
import contextlib
import html
import logging
import os
import re
import secrets
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

from telegram import (
    BotCommand,
    BotCommandScopeAllChatAdministrators,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    Chat,
    ChatPermissions,
    ForceReply,
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageEntity,
    Update,
)
from telegram.constants import ChatMemberStatus, ChatType
from telegram.error import (
    BadRequest, Conflict, Forbidden, NetworkError, RetryAfter, TelegramError,
)
from telegram.request import HTTPXRequest
from telegram.ext import (
    AIORateLimiter,
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from . import (
    anhhash, captcha, control, group_hours, kick_choice, log_channels, menu, ngucanh, ocr,
    presets, qrscan, raivai, trunglap, tuhoc, vantay,
)
from .config import VALID_ACTIONS, Config
from .detector import MessageFacts, Verdict, analyse
from .normalize import (
    collapse_repeats,
    looks_like_question,
    normalize,
    normalize_keep_accents,
    squeeze,
    squeeze_keep_accents,
)
from .storage import GLOBAL, Storage

log = logging.getLogger("antispam")

ADMIN_CACHE_TTL = 300  # giây - thời gian tin dùng danh sách admin đã lấy được
ADMIN_RETRY = 20       # giây - lấy hụt thì thử lại sau chừng này, đừng ôm 5 phút
ADMIN_TRIES = 3        # số lần thử khi mạng chập chờn
IMAGE_TRIES = 2        # số lần thử tải ảnh - "Timed out" gần như luôn là tạm thời
# Tải ảnh nặng hơn hẳn một lệnh API thường nên cho nó thời gian rộng hơn 15 giây
# chung, thay vì nới read_timeout toàn cục (làm mọi lệnh khác chậm báo lỗi).
IMAGE_READ_TIMEOUT = 20.0
# Trần cứng cho CẢ quá trình tải kể cả thử lại. Bot xử lý tin tuần tự, nên một
# tấm ảnh không tải nổi mà cứ thử mãi sẽ treo toàn bộ nhóm khác. Quét được một
# tấm ảnh không đáng để bot đứng hình lâu hơn chừng này.
IMAGE_TOTAL_BUDGET = 30.0
# Cỡ ảnh tối thiểu cần tải. Telegram gửi kèm nhiều cỡ; lấy bản nhỏ nhất mà vẫn
# đủ nét sẽ nhanh hơn hẳn trên mạng yếu, trong khi OCR/QR không kém đi vì
# 1280px đã thừa cho chữ quảng cáo và mã QR cỡ thường.
ANH_CAN_IT_NHAT = 1280
# Video tới 20MB (trần của Bot API) nặng gấp chục lần ảnh, nên có hạn riêng.
VIDEO_READ_TIMEOUT = 60.0
VIDEO_TOTAL_BUDGET = 90.0
# Cắt đuôi "(+3)" trong lý do khi gửi log - người đọc không cần con số
RULES_CACHE_TTL = 60   # giây - lệnh admin xoá cache ngay nên đây chỉ là lưới an toàn
SELF_DESTRUCT = 20     # giây - thời gian sống của phản hồi lệnh quản trị
TIN_TOI_DA = 4000      # Telegram cho 4096 ký tự một tin; chừa chỗ vì thẻ HTML tính khác

MUTED = ChatPermissions(
    can_send_messages=False,
    can_send_audios=False,
    can_send_documents=False,
    can_send_photos=False,
    can_send_videos=False,
    can_send_video_notes=False,
    can_send_voice_notes=False,
    can_send_polls=False,
    can_send_other_messages=False,
    can_add_web_page_previews=False,
)


# ---------------------------------------------------------------------------
# Tiện ích
# ---------------------------------------------------------------------------


def _cfg(context: ContextTypes.DEFAULT_TYPE) -> Config:
    return context.application.bot_data["cfg"]


def _db(context: ContextTypes.DEFAULT_TYPE) -> Storage:
    return context.application.bot_data["db"]


def _write_scope(update: Update) -> int | None:
    """Phạm vi ghi cho các lệnh add/del.

    Gõ trong nhóm  → chỉ nhóm đó.
    Nhắn riêng bot → GLOBAL, áp dụng cho MỌI nhóm (kể cả nhóm thêm sau này).
    """
    msg = update.effective_message
    if msg is None:
        return None
    return GLOBAL if msg.chat.type == ChatType.PRIVATE else msg.chat_id


async def _bot_admin_ids(context: ContextTypes.DEFAULT_TYPE) -> set[int]:
    """Bot admin (toàn cục). Cache vì được hỏi trên mọi tin nhắn."""
    bd = context.application.bot_data
    hit = bd.get("bot_admin_cache")
    now = time.monotonic()
    if hit and now - hit[0] < RULES_CACHE_TTL:
        return hit[1]
    ids = set(await _db(context).get_bot_admins())
    bd["bot_admin_cache"] = (now, ids)
    return ids


def _dang_tu_cam(tu: str) -> tuple[str, str, str, str, str]:
    """Năm dạng của một từ cấm, dùng để so khớp.

    (có dấu, bỏ dấu, dồn chữ có dấu, dồn chữ bỏ dấu, gộp chữ lặp)

    Dạng thứ năm bịt chiêu né rẻ nhất mà hiệu quả nhất: nhân đôi một chữ cái.
    "lừaa đảoo", "lộcc", "nhắnn" - normalize() chỉ gộp khi lặp từ 3 lần nên gõ
    hai lần là lọt hết bốn dạng kia.
    """
    return (
        normalize_keep_accents(tu), normalize(tu),
        squeeze_keep_accents(tu), squeeze(tu),
        collapse_repeats(normalize_keep_accents(tu)),
    )


def _khop_tu_cam(rules_keywords, chu: str) -> list[str]:
    """Những từ cấm xuất hiện trong đoạn chữ này.

    Điểm mấu chốt: so trên chuỗi CÒN DẤU. Trước đây bỏ dấu cả hai vế nên
    "lựa đào" và "lừa đảo" thành cùng một chuỗi, câu "giờ này là lên lựa đào
    nè anh em" bị ban oan.

    Cả bốn dạng đều so với chuỗi còn dấu của tin nhắn:
        "lừa đảo"  khớp "lừa đảo", "LỪA ĐẢO", "l.ừ.a đ.ả.o"
        "lua dao"  khớp khi người ta gõ không dấu, và cả "lu@ d@o"
        "lựa đào"  KHÔNG khớp dạng nào - dấu của nó khác hẳn
    """
    co_dau = normalize_keep_accents(chu)
    don_co_dau = squeeze_keep_accents(chu)
    gop_lap = collapse_repeats(co_dau)
    return [
        raw for raw, k_cd, k_kd, k_dcd, k_dkd, k_gop in rules_keywords
        if k_cd in co_dau or k_kd in co_dau
        or k_dcd in don_co_dau or k_dkd in don_co_dau
        # Dạng gộp GIỮ DẤU nên vẫn an toàn với "lựa đào": gộp chữ lặp không
        # đụng tới dấu, "lựa đào" gộp xong vẫn là "lựa đào", không thành
        # "lua dao". Nhờ vậy so được cả với dạng từ khoá không dấu.
        or k_gop in gop_lap or k_kd in gop_lap
    ]


class ChatRules:
    """Toàn bộ danh sách của một nhóm, gom sẵn để không phải hỏi DB mỗi tin.

    Từ cấm được chuẩn hoá TRƯỚC và lưu lại: chuẩn hoá lại 70 cụm cho từng tin
    nhắn tốn ~1.2ms, còn so khớp trên bản đã chuẩn hoá chỉ mất ~30µs.
    """

    __slots__ = ("cfg", "keywords", "seeding", "blocked", "at_ok")

    def __init__(self, cfg: Config, keywords, seeding, blocked, at_ok):
        self.cfg = cfg
        self.keywords = keywords  # [(gốc, đã normalize, đã squeeze)]
        self.seeding = seeding
        self.blocked = blocked
        self.at_ok = at_ok


def _invalidate_rules(context: ContextTypes.DEFAULT_TYPE) -> None:
    # Xoá cache của tiến trình này. Phiên bản trong database (cfg:version) lo
    # phần còn lại - xem control.danh_dau_doi.
    """Xoá cache sau khi admin sửa danh sách, để lệnh có hiệu lực ngay."""
    context.application.bot_data.get("rules_cache", {}).clear()
    context.application.bot_data.pop("bot_admin_cache", None)


async def _chat_rules(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> ChatRules:
    cache: dict[int, tuple[float, str, ChatRules]] = context.application.bot_data.setdefault(
        "rules_cache", {}
    )
    cfg = _cfg(context)
    db = _db(context)
    # Phiên bản cấu hình: CLI (hoặc /panel) ghi database xong thì đổi số này,
    # cache dù còn hạn cũng phải dựng lại. Một lượt đọc 6µs mỗi tin, đổi lấy
    # việc bật/tắt ngoài terminal có hiệu lực ngay chứ không đợi 60 giây.
    phien = await db.get_setting("cfg:version") or ""
    hit = cache.get(chat_id)
    now = time.monotonic()
    if hit and now - hit[0] < RULES_CACHE_TTL and hit[1] == phien:
        return hit[2]

    ats = await db.get_usernames(chat_id)
    ats |= await _admin_usernames(chat_id, context)
    if context.bot.username:
        ats.add(context.bot.username.lower())

    eff = Config(**{
        **cfg.__dict__,
        "whitelist_domains": cfg.whitelist_domains | await db.get_whitelist(chat_id),
        "allowed_usernames": cfg.allowed_usernames | ats,
        "allowed_phones": cfg.allowed_phones | await db.get_phones(chat_id),
        # Công tắc bật/tắt từ /panel đè lên giá trị trong .env.
        **await control.all_flags(db, cfg),
    })
    rules = ChatRules(
        cfg=eff,
        # Mỗi từ cấm giữ 4 dạng để so: có dấu, không dấu, và bản dồn chữ của
        # cả hai. Xem _khop_tu_cam() để biết vì sao cần đủ bốn.
        keywords=[
            (k, *_dang_tu_cam(k)) for k in await db.get_keywords_effective(chat_id)
        ],
        seeding=set(await db.get_fwd_whitelist(chat_id)) | set(await db.get_fwd_whitelist(GLOBAL)),
        blocked=set(await db.get_blacklist(chat_id)) | set(await db.get_blacklist(GLOBAL)),
        at_ok=ats,
    )
    cache[chat_id] = (now, phien, rules)
    return rules


async def _service_kinds_for(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> set[str]:
    """Loại tin dịch vụ cần xoá ở nhóm này.

    Ưu tiên: cài riêng nhóm → cài chung (/services từ chat riêng) → file .env.
    """
    db = _db(context)
    for key in (f"svc:{chat_id}", f"svc:{GLOBAL}"):
        raw = await db.get_setting(key)
        if raw is not None:
            return {k for k in raw.split(",") if k}
    return _cfg(context).delete_service


async def _drop_group(chat_id: int, context: ContextTypes.DEFAULT_TYPE, ly_do: str) -> None:
    """Bỏ một nhóm khỏi danh sách quản lý và dọn cache liên quan.

    Gọi khi bot bị kick/đuổi. Không dọn thì mỗi lần /status hay kiểm tra quyền
    lại đâm vào nhóm không còn vào được, sinh cảnh báo rác không dứt.
    Dữ liệu của nhóm (từ cấm, seeding...) vẫn giữ nguyên trong DB, thêm bot
    vào lại là dùng tiếp được.
    """
    db = _db(context)
    groups = await _managed_groups(context)
    if chat_id not in groups:
        return
    groups.remove(chat_id)
    await db.set_setting("home_group", ",".join(str(g) for g in groups))
    context.application.bot_data.get("rules_cache", {}).pop(chat_id, None)
    context.application.bot_data.get("admin_cache", {}).pop(chat_id, None)
    context.application.bot_data.setdefault("rights_warned", set()).discard(chat_id)
    log.info(
        "Đã bỏ nhóm %s khỏi danh sách quản lý (%s). Còn %d nhóm. "
        "Thêm bot vào lại là nhóm tự quay lại danh sách.",
        chat_id, ly_do, len(groups),
    )


async def _managed_groups(context: ContextTypes.DEFAULT_TYPE) -> list[int]:
    """Danh sách nhóm đã đăng ký bằng /set_group."""
    raw = await _db(context).get_setting("home_group")
    if not raw:
        return []
    out: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if part:
            try:
                out.append(int(part))
            except ValueError:
                continue
    return out


async def _target_chat_ids(update: Update, context: ContextTypes.DEFAULT_TYPE) -> list[int]:
    """Nhóm cụ thể để thao tác (dùng cho /unban, /trust, /status).

    Trong nhóm → chính nhóm đó. Nhắn riêng → mọi nhóm đã đăng ký.
    """
    msg = update.effective_message
    if msg is None:
        return []
    if msg.chat.type != ChatType.PRIVATE:
        return [msg.chat_id]
    return await _managed_groups(context)


async def _fetch_admins(
    chat_id: int, context: ContextTypes.DEFAULT_TYPE
) -> tuple[set[int], set[str], bool]:
    """(id admin, @username admin, biết chắc chưa) của nhóm.

    Giá trị thứ ba rất quan trọng. Trước đây khi mạng chập chờn, hàm này trả
    về danh sách RỖNG rồi cache suốt 5 phút - trong 5 phút đó admin bị coi như
    người lạ: tin nhắn của họ bị quét và có thể bị BAN, lệnh của họ bị xoá.
    Giờ khi không chắc, hàm báo rõ để nơi gọi chọn cách an toàn.

    Cách xử lý lỗi:
      - Thành công     -> cache ADMIN_CACHE_TTL (5 phút)
      - Lỗi tạm thời   -> giữ nguyên giá trị cũ, thử lại sau ADMIN_RETRY (20s)
      - Bị kick        -> bỏ nhóm khỏi danh sách quản lý
    """
    cache: dict[int, tuple[float, set[int], set[str], bool]] = (
        context.application.bot_data.setdefault("admin_cache", {})
    )
    hit = cache.get(chat_id)
    now = time.monotonic()
    if hit:
        # Dữ liệu lấy hụt thì thử lại sớm, đừng ôm cả 5 phút.
        song = ADMIN_CACHE_TTL if hit[3] else ADMIN_RETRY
        if now - hit[0] < song:
            return hit[1], hit[2], hit[3]

    last_exc: TelegramError | None = None
    for lan in range(ADMIN_TRIES):
        try:
            admins = await context.bot.get_chat_administrators(chat_id)
            ids = {a.user.id for a in admins}
            names = {a.user.username.lower() for a in admins if a.user.username}
            cache[chat_id] = (now, ids, names, True)
            return ids, names, True
        except Forbidden as exc:
            await _drop_group(chat_id, context, str(exc))
            cache[chat_id] = (now, set(), set(), True)
            return set(), set(), True
        except NetworkError as exc:   # gồm cả TimedOut
            last_exc = exc
            if lan + 1 < ADMIN_TRIES:
                await asyncio.sleep(0.5 * (lan + 1))
        except TelegramError as exc:
            last_exc = exc
            break

    # Không lấy được. Còn dữ liệu cũ thì cứ dùng tiếp - admin hiếm khi đổi,
    # danh sách 5 phút trước gần như chắc chắn vẫn đúng và an toàn hơn nhiều
    # so với coi như nhóm không có admin nào.
    if hit and hit[1]:
        cache[chat_id] = (now, hit[1], hit[2], False)
        log.info(
            "Tạm không lấy được danh sách admin của %s (%s), dùng lại bản cũ.",
            chat_id, last_exc,
        )
        return hit[1], hit[2], True

    cache[chat_id] = (now, set(), set(), False)
    log.warning(
        "Chưa biết ai là admin của %s (%s). Tạm ngưng xử phạt ở nhóm này để "
        "khỏi ban nhầm admin; sẽ thử lại sau %ds.",
        chat_id, last_exc, ADMIN_RETRY,
    )
    return set(), set(), False


async def _admin_ids(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> set[int]:
    ids, _, _ = await _fetch_admins(chat_id, context)
    return ids


async def _admin_usernames(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> set[str]:
    _, names, _ = await _fetch_admins(chat_id, context)
    return names


async def _admins_known(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    _, _, known = await _fetch_admins(chat_id, context)
    return known


async def _bot_rights(
    chat_id: int, context: ContextTypes.DEFAULT_TYPE
) -> tuple[bool, bool, bool, bool]:
    """(là admin, xoá được tin, cấm được người, đang ẩn danh) của bot trong nhóm."""
    try:
        me = await context.bot.get_chat_member(chat_id, context.bot.id)
    except Forbidden as exc:
        # Bot đã bị kick/đuổi. Đây là chuyện bình thường, không phải sự cố:
        # dọn nhóm khỏi danh sách rồi im, thay vì cảnh báo mỗi lần gọi.
        await _drop_group(chat_id, context, str(exc))
        return False, False, False, False
    except TelegramError as exc:
        log.warning("Không kiểm tra được quyền của bot trong %s: %s", chat_id, exc)
        return False, False, False, False
    is_admin = me.status == ChatMemberStatus.ADMINISTRATOR
    return (
        is_admin,
        bool(getattr(me, "can_delete_messages", False)),
        bool(getattr(me, "can_restrict_members", False)),
        bool(getattr(me, "is_anonymous", False)),
    )


async def _warn_if_crippled(chat: Chat, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Cảnh báo một lần mỗi nhóm nếu bot thiếu quyền để làm việc.

    Không có quyền thì bot im lặng theo đúng nghĩa đen - không xoá, không ban được gì.
    Đây là nguyên nhân phổ biến nhất của 'bot chạy mà không thấy tác dụng'.
    """
    warned: set[int] = context.application.bot_data.setdefault("rights_warned", set())
    if chat.id in warned:
        return
    warned.add(chat.id)

    is_admin, can_delete, can_restrict, anon = await _bot_rights(chat.id, context)
    cfg = _cfg(context)
    if not is_admin:
        log.error(
            "Nhóm %r (%s): bot KHÔNG phải admin nên không xoá/ban được gì. "
            "Vào phần quản lý nhóm, cấp quyền admin cho bot.",
            chat.title or chat.id, chat.id,
        )
        return
    missing = []
    if not can_delete:
        missing.append("Delete messages (xoá tin nhắn)")
    if not can_restrict and cfg.action in ("ban", "mute"):
        missing.append("Ban users (cấm thành viên)")
    if missing:
        log.error(
            "Nhóm %r (%s): bot là admin nhưng THIẾU quyền: %s. Bật thêm trong phần "
            "chỉnh quyền admin của bot.",
            chat.title or chat.id, chat.id, "; ".join(missing),
        )
    else:
        # Đủ quyền là chuyện bình thường, không cần báo. Chỉ ồn terminal.
        log.debug("Nhóm %s: đủ quyền.", chat.id)

    # Ẩn danh chỉ là tuỳ chọn thẩm mỹ, không ảnh hưởng khả năng chặn spam.
    # Không cảnh báo, chỉ ghi nhận - ai cần thì gõ /anon để xem.
    log.debug("Nhóm %s: bot ẩn danh = %s", chat.id, anon)


async def on_my_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Bot được thêm vào nhóm / đổi quyền: báo ngay tình trạng quyền hạn."""
    upd = update.my_chat_member
    if upd is None or upd.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    if upd.new_chat_member.user.id != context.bot.id:
        return

    chat = upd.chat
    status = upd.new_chat_member.status
    if status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        log.info("Bot đã rời/bị đuổi khỏi nhóm %r (%s)", chat.title or chat.id, chat.id)
        await _drop_group(chat.id, context, "bị kick khỏi nhóm")
        return

    # Quyền vừa đổi -> kiểm tra lại từ đầu.
    context.application.bot_data.setdefault("rights_warned", set()).discard(chat.id)
    context.application.bot_data.setdefault("admin_cache", {}).pop(chat.id, None)
    log.info("Bot được thêm/cập nhật quyền ở nhóm %r (%s)", chat.title or chat.id, chat.id)
    await _warn_if_crippled(chat, context)

    # Tự thêm vào danh sách nhóm quản lý để owner thao tác được từ chat riêng ngay.
    if status == ChatMemberStatus.ADMINISTRATOR:
        db = _db(context)
        groups = await _managed_groups(context)
        if chat.id not in groups:
            groups.append(chat.id)
            await db.set_setting("home_group", ",".join(str(g) for g in groups))
            log.info("Đã thêm nhóm %s (%r) vào danh sách quản lý", chat.id, chat.title or chat.id)


async def _is_exempt(msg: Message, context: ContextTypes.DEFAULT_TYPE) -> bool:
    cfg = _cfg(context)
    user = msg.from_user
    chat = msg.chat

    # Bài đăng của kênh tự động chuyển sang nhóm thảo luận liên kết.
    if msg.is_automatic_forward:
        return True
    # Admin ẩn danh gửi dưới tên nhóm.
    if msg.sender_chat and msg.sender_chat.id == chat.id:
        return True
    # Kênh liên kết của chính nhóm này.
    if msg.sender_chat and chat.linked_chat_id and msg.sender_chat.id == chat.linked_chat_id:
        return True
    # Tin gửi dưới danh nghĩa một kênh lạ: from_user là "Channel_Bot" giả,
    # nên phải xét trước khi loại trừ bot.
    if msg.sender_chat is not None:
        return False
    if user is None:
        return False
    if user.is_bot:
        return True
    if user.id in cfg.owner_ids:
        return True
    # Bot admin do owner chỉ định (nick thật) — không quét tin của họ.
    if user.id in await _bot_admin_ids(context):
        return True
    if user.id in await _admin_ids(chat.id, context):
        return True
    # Acc seeding = nick của chủ bot. Miễn MỌI luật, y như admin - trước đây
    # chỉ miễn forward/@/chiến dịch, còn link, từ khoá, ví crypto vẫn bắt.
    # Chủ bot ghi rõ "acc seeding = miễn mọi luật" và hướng dẫn trong bot cũng
    # nói vậy; mã phải khớp lời hứa.
    if user.id in (await _chat_rules(chat.id, context)).seeding:
        return True
    # /trust hứa "bỏ qua mọi luật". Trước đây trusted chỉ được xét SAU khối
    # chống rải, mà khối đó đặt force_punish - nên trusted vẫn bị ban vì
    # chiến dịch, rồi forget_member xoá luôn dòng trusted, không còn dấu vết.
    if await _db(context).is_trusted(chat.id, user.id):
        return True
    return False


async def _mien_ban(uid: int, gid: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Người này có được miễn BAN ở nhóm này không? Dùng cho mọi đường ban gián
    tiếp (hốt cả ổ, đuổi mọi nhóm, quét lại) - những đường không đi qua scan()
    nên không được _is_exempt che chở."""
    cfg, db = _cfg(context), _db(context)
    if uid in cfg.owner_ids or uid in await _bot_admin_ids(context):
        return True
    try:
        if uid in await _admin_ids(gid, context):
            return True
    except TelegramError:
        pass
    if uid in (await _chat_rules(gid, context)).seeding:
        return True
    return await db.is_trusted(gid, uid)


def _extract_facts(
    msg: Message,
    is_new: bool,
    offences: int,
    has_qr: bool = False,
    qr_payloads: list[str] | None = None,
    fwd_exempt: bool = False,
    ocr_text: str = "",
    is_question: bool = False,
    sender_name: str = "",
) -> MessageFacts:
    text = " ".join(p for p in (msg.text, msg.caption) if p)

    urls: list[str] = []
    mentions: list[str] = []
    for getter, ents in (
        (msg.parse_entities, msg.entities),
        (msg.parse_caption_entities, msg.caption_entities),
    ):
        if not ents:
            continue
        parsed = getter([MessageEntity.URL, MessageEntity.TEXT_LINK, MessageEntity.MENTION])
        for ent, value in parsed.items():
            if ent.type == MessageEntity.TEXT_LINK and ent.url:
                urls.append(ent.url)
            elif ent.type == MessageEntity.URL:
                urls.append(value)
            elif ent.type == MessageEntity.MENTION:
                mentions.append(value)

    origin = msg.forward_origin
    label = None
    if origin is not None:
        label = {
            "user": "người dùng",
            "hidden_user": "người dùng ẩn danh",
            "chat": "nhóm khác",
            "channel": "kênh khác",
        }.get(getattr(origin, "type", ""), "nguồn khác")

    user = msg.from_user
    return MessageFacts(
        text=text,
        entity_urls=urls,
        mentions=mentions,
        is_forward=origin is not None and not fwd_exempt,
        forward_label=label,
        via_bot=msg.via_bot is not None,
        from_channel=msg.sender_chat is not None,
        has_buttons=msg.reply_markup is not None,
        has_media=bool(msg.photo or msg.video or msg.document or msg.animation),
        is_new_member=is_new,
        has_username=bool(user and user.username),
        prior_offences=offences,
        has_qr=has_qr,
        qr_payloads=qr_payloads or [],
        ocr_text=ocr_text,
        is_question=is_question,
        sender_name=sender_name,
        has_story=msg.story is not None,
        # Tới được đây nghĩa là _is_exempt() đã cho qua, tức KHÔNG phải admin
        # thật (admin thật bị chặn từ vòng ngoài). Nên luôn là False.
        is_real_admin=False,
    )


def _image_ref(msg: Message, max_bytes: int) -> tuple[str, str] | None:
    """(file_id, file_unique_id) của ảnh trong tin, nếu có và đủ nhỏ để tải về.

    file_unique_id giữ nguyên với cùng một ảnh, kể cả do người khác gửi lại -
    dùng làm khoá nhớ kết quả OCR.
    """
    if msg.photo:
        # Telegram gửi kèm nhiều cỡ (thường 90 / 320 / 800 / 1280px).
        # Trước đây luôn lấy bản TO NHẤT, nhưng OCR đằng nào cũng thu về
        # OCR_MAX_SIDE nên phần dư chỉ tốn thời gian tải - đúng chỗ nghẽn trên
        # mạng chậm. Giờ lấy bản NHỎ NHẤT mà vẫn đủ nét, chỉ dùng bản to hơn
        # khi không có cỡ nào đạt.
        usable = [p for p in msg.photo if (p.file_size or 0) <= max_bytes]
        if not usable:
            return None
        du_net = [p for p in usable if max(p.width or 0, p.height or 0) >= ANH_CAN_IT_NHAT]
        best = (
            min(du_net, key=lambda p: (p.width or 0) * (p.height or 0)) if du_net
            else max(usable, key=lambda p: (p.width or 0) * (p.height or 0))
        )
        return best.file_id, best.file_unique_id

    doc = msg.document
    if doc and (doc.mime_type or "").startswith("image/") and (doc.file_size or 0) <= max_bytes:
        return doc.file_id, doc.file_unique_id

    sticker = msg.sticker
    if sticker and not sticker.is_animated and not sticker.is_video:
        if (sticker.file_size or 0) <= max_bytes:
            return sticker.file_id, sticker.file_unique_id
    return None


# file_unique_id -> vân tay ảnh. Chống trùng chạy SAU scan() trên cùng tin nên
# lấy lại được ở đây, khỏi tải ảnh lần hai.
_vt_anh_nho: OrderedDict[str, int | None] = OrderedDict()
VT_ANH_NHO = 2000


async def _scan_image(
    msg: Message,
    context: ContextTypes.DEFAULT_TYPE,
    can_van_tay: bool = False,
    chi_van_tay: bool = False,
) -> tuple[bool, list[str], str, int | None]:
    """Soi ảnh: (có QR, nội dung QR, chữ trong ảnh, vân tay ảnh).

    Tải ảnh về ĐÚNG MỘT LẦN rồi dùng chung cho cả QR lẫn OCR - trước đây mỗi
    thứ tải riêng là phí băng thông và thời gian. can_van_tay: cần vân tay cho
    chống trùng dù công tắc chống rải đang tắt. chi_van_tay: chỉ cần vân tay,
    bỏ QR/OCR.
    """
    cfg = _cfg(context)
    db = _db(context)
    # Đọc qua công tắc để /panel bật/tắt được ngay, không cần khởi động lại.
    want_qr = not chi_van_tay and await control.get_flag(db, cfg, "scan_qr") and qrscan.AVAILABLE
    want_ocr = not chi_van_tay and await control.get_flag(db, cfg, "scan_ocr") and ocr.AVAILABLE
    want_vt = (
        can_van_tay or chi_van_tay or await control.get_flag(db, cfg, "chong_rai")
    ) and anhhash.AVAILABLE
    if not want_qr and not want_ocr and not want_vt:
        return False, [], "", None

    ref = _image_ref(msg, max(cfg.qr_max_bytes, cfg.ocr_max_bytes))
    if ref is None:
        return False, [], "", None
    file_id, unique_id = ref
    if chi_van_tay and unique_id in _vt_anh_nho:
        return False, [], "", _vt_anh_nho[unique_id]

    async def _tai_anh() -> bytes | None:
        """Tải ảnh, thử lại vài lần khi mạng chập chờn. None nghĩa là bỏ cuộc."""
        nonlocal so_lan, last_exc
        for lan in range(IMAGE_TRIES):
            so_lan = lan + 1
            try:
                tg_file = await context.bot.get_file(file_id)
                return bytes(await tg_file.download_as_bytearray(read_timeout=IMAGE_READ_TIMEOUT))
            except BadRequest as exc:
                # Phải đứng TRƯỚC NetworkError: trong thư viện này BadRequest kế
                # thừa NetworkError, mà "file quá lớn"/"file_id sai" thì thử lại vô ích.
                last_exc = exc
                return None
            except NetworkError as exc:   # gồm cả TimedOut
                last_exc = exc
                if lan + 1 < IMAGE_TRIES:
                    await asyncio.sleep(0.5 * (lan + 1))
            except TelegramError as exc:
                last_exc = exc
                return None
        return None

    so_lan = 0
    last_exc: TelegramError | None = None
    try:
        data = await asyncio.wait_for(_tai_anh(), timeout=IMAGE_TOTAL_BUDGET)
    except asyncio.TimeoutError:
        log.warning(
            "Bỏ qua ảnh %s: quá %.0f giây vẫn chưa tải xong, không để bot đứng hình",
            file_id,
            IMAGE_TOTAL_BUDGET,
        )
        return False, [], "", None

    if data is None:
        log.warning("Không tải được ảnh %s sau %d lần: %s", file_id, so_lan, last_exc)
        return False, [], "", None

    # Chạy SONG SONG: hai việc độc lập nhau, và cả hai đều nằm ở thread riêng
    # (OpenCV thả GIL, tesseract là tiến trình riêng) nên chồng lấn được thật.
    # Đo được: 430ms tuần tự -> 355ms song song.
    async def _qr():
        if want_qr and len(data) <= cfg.qr_max_bytes:
            return await qrscan.decode(data)
        return False, []

    async def _ocr():
        if want_ocr and len(data) <= cfg.ocr_max_bytes:
            return await ocr.read(
                data, key=unique_id, lang=cfg.ocr_lang, max_side=cfg.ocr_max_side
            )
        return ""

    async def _van_tay():
        # ~5ms mỗi ảnh, đủ nặng để không nên chạy thẳng trên event loop.
        if want_vt:
            return await asyncio.to_thread(anhhash.van_tay_anh, data)
        return None

    (has_qr, payloads), text, vt_anh = await asyncio.gather(_qr(), _ocr(), _van_tay())
    if want_vt:
        _vt_anh_nho[unique_id] = vt_anh
        while len(_vt_anh_nho) > VT_ANH_NHO:
            _vt_anh_nho.popitem(last=False)
    return has_qr, payloads, text, vt_anh


async def _send_log(
    context: ContextTypes.DEFAULT_TYPE, kind: str, body: str,
    *, photo: str | None = None, video: str | None = None,
) -> bool:
    """Gửi một tin vào kênh log của loại này (BOT / SOURCE / MANUAL).

    Kèm ảnh/video (file_id) thì gửi luôn ảnh đó với chữ làm caption - vẫn gửi
    được dù tin gốc đã bị xoá, nên source logs cho xem được đúng tấm đã xoá.
    Gửi ảnh hỏng thì lùi về gửi chữ, log không bao giờ mất chỉ vì cái ảnh.
    """
    cid = log_channels.channel_for(_cfg(context), kind)
    if not cid:
        return False
    if (photo or video) and len(body) <= log_channels.CAPTION_MAX:
        try:
            if photo:
                await context.bot.send_photo(cid, photo, caption=body, parse_mode="HTML")
            else:
                await context.bot.send_video(cid, video, caption=body, parse_mode="HTML")
            return True
        except TelegramError as exc:
            log.debug("Không gửi kèm ảnh/video vào %s, gửi chữ thôi: %s", cid, exc)
    try:
        await context.bot.send_message(
            cid, body, parse_mode="HTML", disable_web_page_preview=True
        )
        return True
    except TelegramError as exc:
        goi_y = ""
        if "not found" in str(exc).lower():
            goi_y = " — bot chưa được thêm vào chat này (thêm bot vào đó và cấp quyền admin)"
        log.warning(
            "Không gửi được %s tới %s: %s%s", log_channels.NAMES[kind], cid, exc, goi_y
        )
        return False


async def _report(
    context: ContextTypes.DEFAULT_TYPE, chat: Chat, msg: Message, verdict, action: str,
    kind: str = log_channels.BOT,
) -> None:
    """Ghi log ra console và (nếu có) kênh log của loại này. Không bao giờ nhắn
    vào nhóm. kind=SOURCE cho ảnh/video trùng ở nhóm tài nguyên: gửi kèm luôn
    tấm ảnh/video đó."""
    user = msg.from_user
    who = f"{user.full_name} (@{user.username})" if user and user.username else (
        user.full_name if user else (msg.sender_chat.title if msg.sender_chat else "?")
    )
    uid = user.id if user else (msg.sender_chat.id if msg.sender_chat else 0)
    excerpt = (msg.text or msg.caption or "<không có chữ>")[:300]

    # Chi ghi o muc debug: terminal khong can liet ke tung nguoi bi ban,
    # LOG_CHAT_ID va bang offences da luu day du roi.
    log.debug("[%s] %s | %s (%s) | %s", action.upper(), chat.title or chat.id, who, uid, verdict.summary())

    if not log_channels.channel_for(_cfg(context), kind):
        return
    ly_do = "; ".join(verdict.reasons)
    bieu_tuong = "♻️" if kind == log_channels.SOURCE else "🛡"
    body = (
        f"{bieu_tuong} <b>{html.escape(action.upper())}</b>\n"
        f"Nhóm: {html.escape(chat.title or str(chat.id))} (<code>{chat.id}</code>)\n"
        f"Người gửi: {html.escape(who)} (<code>{uid}</code>)\n"
        f"Lý do: {html.escape(ly_do)}\n"
        f"Nội dung:\n<pre>{html.escape(excerpt)}</pre>"
    )
    photo = video = None
    if kind == log_channels.SOURCE:
        if msg.photo:
            photo = msg.photo[-1].file_id
        elif msg.video:
            video = msg.video.file_id
    await _send_log(context, kind, body, photo=photo, video=video)


async def _thu_lai_mot_lan(goi):
    """Gọi Telegram; bị bắt đợi hoặc mạng chập chờn thì đợi rồi thử lại MỘT lần.

    Làm việc với 20+ nhóm cùng lúc thì Telegram có thể bắt đợi vài giây, mạng
    VN cũng hay đứt. Hai lỗi đó là tạm thời. goi: hàm không đối số trả về
    coroutine (gọi lại được lần hai). Chỉ dùng cho thao tác làm lại vô hại.
    """
    try:
        return await goi()
    except RetryAfter as exc:
        cho = exc.retry_after
        giay = cho.total_seconds() if isinstance(cho, timedelta) else float(cho)
        await asyncio.sleep(min(giay, 30) + 0.5)
        return await goi()
    except NetworkError as exc:
        # BadRequest là lớp con của NetworkError trong thư viện, nhưng là
        # lỗi vĩnh viễn (sai ID, không phải thành viên...) - thử lại vô ích.
        if isinstance(exc, BadRequest):
            raise
        await asyncio.sleep(2)
        return await goi()


async def _ban_moi_nhom(
    context: ContextTypes.DEFAULT_TYPE, uid: int, nhom_goc: int, ten: str,
    *, chi_moi_ra: bool = False, chi_nhom: list[int] | None = None,
) -> tuple[list[int], list[int], list[int]]:
    """Đuổi một người khỏi TẤT CẢ nhóm đang quản lý, không chỉ nhóm họ vừa phá.

    Vì sao cần: kẻ rải quảng cáo vào sẵn cả 15 nhóm rồi phá lần lượt. Chỉ ban
    ở nhóm vừa phá thì họ vẫn nguyên ở 14 nhóm còn lại, và bot cứ chạy theo
    sau đuổi từng nhóm một. Số liệu thực tế: có tài khoản bị ban tới 13 lần ở
    13 nhóm khác nhau - đáng lẽ chỉ cần một lần.

    nhom_goc = 0 nghĩa là đuổi ở mọi nhóm, không trừ nhóm nào. chi_moi_ra:
    ban rồi gỡ ngay (giống admin bấm "xoá" mà không cấm) - vào lại được.
    chi_nhom: chỉ đuổi ở những nhóm này (admin tick chọn, xem kick_choice.py).

    Trả về (nhóm đã đuổi, nhóm được miễn, [(nhóm không đuổi được, lỗi)]).
    """
    db = _db(context)
    nhom = [g for g in await _managed_groups(context) if g != nhom_goc]
    if chi_nhom is not None:
        chon = set(chi_nhom)
        nhom = [g for g in nhom if g in chon]
    xong: list[int] = []
    mien: list[int] = []
    loi: list[tuple[int, str]] = []
    if not nhom:
        return xong, mien, loi

    gioi_han = asyncio.Semaphore(5)

    async def ban(gid: int) -> None:
        # Ban lại người đã ban là vô hại nên thử lại không sợ trùng.
        await _thu_lai_mot_lan(
            lambda: context.bot.ban_chat_member(gid, uid, revoke_messages=True)
        )

    async def duoi(gid: int) -> None:
        async with gioi_han:
            # Admin, seeding, trusted ở nhóm đó thì tha - là người của mình.
            if await _mien_ban(uid, gid, context):
                mien.append(gid)
                return
            try:
                await ban(gid)
            except TelegramError as exc:
                # Giữ nguyên lời Telegram: "thiếu quyền" chỉ là MỘT trong
                # nhiều lý do, đoán bừa thì admin sửa nhầm chỗ.
                loi.append((gid, str(exc)))
                log.warning("Không đuổi được %s (%s) ở nhóm %s: %s", ten, uid, gid, exc)
                return
            if chi_moi_ra:
                with contextlib.suppress(TelegramError):
                    await context.bot.unban_chat_member(gid, uid, only_if_banned=True)
            await db.forget_member(gid, uid)
            xong.append(gid)

    await asyncio.gather(*(duoi(g) for g in nhom))
    if xong:
        log.info("Đuổi %s (%s) khỏi %d nhóm còn lại.", ten, uid, len(xong))
    return xong, mien, loi


# ---------------------------------------------------------------------------
# Admin tự tay xoá người -> xoá ở mọi nhóm, ghi manual logs
# ---------------------------------------------------------------------------

# uid -> lúc vừa xử lý xoá tay. Admin ban cùng một người ở 3 nhóm liền tay thì
# chỉ chạy dây chuyền và ghi log MỘT lần, không phải 3.
_vua_xoa_tay: dict[int, float] = {}


async def _xu_ly_xoa_tay(
    context: ContextTypes.DEFAULT_TYPE, *, chat_id: int, chat_title: str, uid: int,
    name: str, username: str, admin_id: int, admin_name: str, how: str,
) -> tuple[list[int], list[int], list[int]]:
    """Một người vừa bị admin xoá tay (how = "ban" | "kick") hoặc bị xoá bằng
    lệnh /ban (how = "command"). Xoá người đó ở mọi nhóm rồi ghi manual logs.

    Xoá tay trong Telegram chỉ lan sang nhóm khác khi công tắc ban_tay_moi_nhom
    bật, bot không tạm ngưng và không ở chế độ thử - ngưng là ngưng hẳn. Khi
    đó manual logs ghi rõ là CHƯA xoá ở nhóm khác và đưa sẵn lệnh /ban. Còn
    lệnh /ban là admin ra lệnh trực tiếp nên luôn chạy.

    Xoá tay mà người đó còn đang ở nhóm khác thì hỏi trước xoá thêm ở nhóm
    nào (kick_choice.py) - lúc đó hàm trả về rỗng, phần xoá và ghi log chạy
    khi có người bấm hoặc hết giờ chờ.

    Trả về (nhóm đã xoá, nhóm được miễn, nhóm không xoá được).
    """
    db, cfg = _db(context), _cfg(context)
    now = time.time()
    if how != "command":
        if _vua_xoa_tay.get(uid, 0) > now - VUA_BAN_GIAY:
            return [], [], []
        _vua_xoa_tay[uid] = now
        if len(_vua_xoa_tay) > 5000:
            for u in [u for u, t in _vua_xoa_tay.items() if t < now - VUA_BAN_GIAY]:
                _vua_xoa_tay.pop(u, None)
    if chat_id:
        await db.forget_member(chat_id, uid)
        _theo_doi.quen(chat_id, uid)

    ghi_chu = "" if how == "command" else await _ly_do_khong_lan(context)

    xong: list[int] = []
    mien: list[int] = []
    loi: list[int] = []
    if not ghi_chu:
        if how != "command" and await _xt_hoi(
            context, chat_id=chat_id, chat_title=chat_title, uid=uid, name=name,
            username=username, admin_id=admin_id, admin_name=admin_name, how=how,
        ):
            return [], [], []
        # Tin họ kịp gửi ở nhóm khác trong lúc đang đuổi: scan() chỉ xoá.
        _vua_ban[uid] = now
        xong, mien, loi = await _ban_moi_nhom(
            context, uid, 0 if how == "command" else chat_id, name or str(uid),
            chi_moi_ra=(how == "kick"),
        )

    await _ghi_xoa_tay(
        context, chat_id=chat_id, chat_title=chat_title, uid=uid, name=name,
        username=username, admin_id=admin_id, admin_name=admin_name, how=how,
        xong=xong, mien=mien, loi=loi, ghi_chu=ghi_chu,
    )
    return xong, mien, loi


async def _ly_do_khong_lan(context: ContextTypes.DEFAULT_TYPE) -> str:
    """Vì sao xoá tay lúc này KHÔNG được lan sang nhóm khác ("" = được lan)."""
    db, cfg = _db(context), _cfg(context)
    if not await control.get_flag(db, cfg, "ban_tay_moi_nhom"):
        return f"Công tắc “{control.CONG_TAC['ban_tay_moi_nhom']}” đang TẮT"
    if (await control.is_paused(db))[0]:
        return "Bot đang tạm ngưng"
    if await control.effective_action(db, cfg) == "report":
        return "Bot đang ở chế độ thử (report)"
    return ""


async def _ghi_xoa_tay(
    context: ContextTypes.DEFAULT_TYPE, *, chat_id: int, chat_title: str, uid: int,
    name: str, username: str, admin_id: int, admin_name: str, how: str,
    xong: list[int], mien: list[int], loi: list, ghi_chu: str = "",
    giu: list[str] | None = None, chon_boi: str = "",
    tin_hoi: list[tuple[int, int]] | None = None,
) -> None:
    """Ghi một lượt xoá tay: database + manual logs.

    tin_hoi: tin bot đã hỏi xoá thêm ở đâu - sửa luôn tin đó thành kết quả.
    Tin hỏi nằm sẵn trong kênh manual logs thì khỏi gửi thêm tin thứ hai.
    """
    db, cfg = _db(context), _cfg(context)

    async def ten_tho(gid: int) -> str:
        try:
            return f"{(await context.bot.get_chat(gid)).title or '?'} ({gid})"
        except TelegramError:
            return str(gid)

    chi_tiet_loi = [(await ten_tho(g), e) for g, e in loi[:10]]
    chi_tiet_loi += [(str(g), e) for g, e in loi[10:]]

    tong = len(xong) + (0 if how == "command" else 1)
    await db.log_manual_ban(
        chat_id, uid, chat_title=chat_title, name=name, admin_id=admin_id,
        admin_name=admin_name, how=how, groups=tong,
    )
    log.info(
        "Admin %s (%s) xoá tay %s (%s) ở %s [%s] -> bot xoá thêm ở %d nhóm%s%s.",
        admin_name, admin_id, name, uid, chat_title or chat_id or "chat riêng", how,
        len(xong), f", giữ lại ở {len(giu)} nhóm" if giu else "",
        f" ({ghi_chu})" if ghi_chu else "",
    )
    chu = log_channels.manual_log_text(
        group=chat_title, group_id=chat_id, name=name, username=username, uid=uid,
        admin=admin_name, admin_id=admin_id, how=how,
        removed=len(xong), exempt=len(mien), failed=chi_tiet_loi,
        note=log_channels.not_propagated_note(ghi_chu, uid) if ghi_chu else "",
        kept=giu or (), chosen_by=chon_boi,
    )
    kenh = log_channels.channel_for(cfg, log_channels.MANUAL)
    da_vao_kenh = False
    for cid, mid in tin_hoi or ():
        try:
            await context.bot.edit_message_text(
                chu, chat_id=cid, message_id=mid, parse_mode="HTML",
                disable_web_page_preview=True, reply_markup=None,
            )
        except TelegramError as exc:
            log.debug("Không sửa được tin hỏi xoá tay %s/%s: %s", cid, mid, exc)
            continue
        da_vao_kenh = da_vao_kenh or cid == kenh
    if not da_vao_kenh:
        await _send_log(context, log_channels.MANUAL, chu)


# ---------------------------------------------------------------------------
# Xoá tay: hỏi xoá thêm ở nhóm nào (xem kick_choice.py)
# ---------------------------------------------------------------------------

def _xt_cho(context) -> dict[str, kick_choice.Cho]:
    """Các câu hỏi đang chờ, theo token. Bản trong DB để qua được khởi động lại."""
    return context.application.bot_data.setdefault("xt", {})


async def _xt_luu(context) -> None:
    await _db(context).set_setting("xt:cho", kick_choice.ghi(_xt_cho(context)))


async def _xt_nhom_con_o(
    context: ContextTypes.DEFAULT_TYPE, uid: int, nhom_goc: int,
) -> list[tuple[int, str]]:
    """(id, tên) các nhóm khác mà người này còn đang ở và không được miễn.

    Hỏi Telegram từng nhóm. Nhóm hỏi lỗi coi như không có ở đó - không hiện
    nút; tick hết thì bot vẫn xoá phòng trước ở mọi nhóm như cũ.
    """
    nhom = [g for g in await _managed_groups(context) if g != nhom_goc]
    gioi_han = asyncio.Semaphore(5)

    async def xet(gid: int) -> tuple[int, str] | None:
        async with gioi_han:
            try:
                m = await context.bot.get_chat_member(gid, uid)
            except TelegramError:
                return None
            co_mat = m.status == ChatMemberStatus.MEMBER or (
                m.status == ChatMemberStatus.RESTRICTED and getattr(m, "is_member", False)
            )
            if not co_mat or await _mien_ban(uid, gid, context):
                return None
            try:
                ten = (await context.bot.get_chat(gid)).title or str(gid)
            except TelegramError:
                ten = str(gid)
            return gid, ten

    kq = await asyncio.gather(*(xet(g) for g in nhom))
    return [x for x in kq if x is not None]


async def _xt_hoi(
    context: ContextTypes.DEFAULT_TYPE, *, chat_id: int, chat_title: str, uid: int,
    name: str, username: str, admin_id: int, admin_name: str, how: str,
) -> bool:
    """Hỏi xoá thêm ở nhóm nào. True = đã hỏi (hoặc đang hỏi rồi), phần còn lại
    để nút/hết giờ lo. False = không hỏi được, xoá ngay như cũ."""
    db, cfg = _db(context), _cfg(context)
    jq = context.job_queue
    if jq is None or not await control.get_flag(db, cfg, "xoa_tay_hoi"):
        return False
    cho = _xt_cho(context)
    if any(c.uid == uid for c in cho.values()):
        return True
    con_o = await _xt_nhom_con_o(context, uid, chat_id)
    if not con_o or len(con_o) > kick_choice.TOI_DA_NHOM:
        return False

    token = secrets.token_hex(4)
    while token in cho:
        token = secrets.token_hex(4)
    c = kick_choice.Cho(
        token=token, chat_id=chat_id, chat_title=chat_title, uid=uid, name=name,
        username=username, admin_id=admin_id, admin_name=admin_name, how=how,
        nhom=con_o, chon={g for g, _ in con_o}, han=time.time() + kick_choice.CHO_GIAY,
    )
    # Hỏi chính người vừa xoá trước (nhắn riêng, cần họ đã bấm Start bot),
    # không được thì hỏi trong kênh manual logs.
    noi: list[int] = []
    if admin_id not in log_channels.SYSTEM_ACCOUNTS:
        noi.append(admin_id)
    kenh = log_channels.channel_for(cfg, log_channels.MANUAL)
    if kenh:
        noi.append(kenh)
    for cid in noi:
        try:
            m = await context.bot.send_message(
                cid, kick_choice.cau_hoi(c), parse_mode="HTML",
                reply_markup=kick_choice.ban_phim(c), disable_web_page_preview=True,
            )
        except TelegramError as exc:
            log.debug("Không hỏi được xoá tay ở %s: %s", cid, exc)
            continue
        c.tin = [(cid, m.message_id)]
        break
    if not c.tin:
        return False
    cho[token] = c
    jq.run_once(_xt_het_gio, kick_choice.CHO_GIAY, data=token, name=f"xt:{token}")
    await _xt_luu(context)
    log.info("Hỏi xoá tay %s (%s): còn ở %d nhóm khác, hỏi ở %s.",
             name, uid, len(con_o), c.tin[0][0])
    return True


async def _xt_nap_lai(app: Application, db: Storage) -> None:
    """Lúc khởi động: câu hỏi xoá tay còn chờ từ lần chạy trước thì hẹn giờ lại.
    Quá hạn rồi thì làm theo các ô đang tick sau ít giây (chờ bộ hẹn giờ chạy)."""
    cho = kick_choice.doc(await db.get_setting("xt:cho"))
    app.bot_data["xt"] = cho
    for token, c in cho.items():
        app.job_queue.run_once(
            _xt_het_gio, max(10.0, c.han - time.time()), data=token, name=f"xt:{token}"
        )
    if cho:
        log.info("Còn %d câu hỏi xoá tay đang chờ từ lần chạy trước.", len(cho))


def _xt_lay(context, token: str) -> kick_choice.Cho | None:
    """Nhận một câu hỏi để làm: lấy ra khỏi danh sách chờ, bỏ hẹn giờ.

    Không có await: hai người bấm cùng lúc, hay vừa bấm vừa hết giờ, thì chỉ
    một bên lấy được - không xoá hai lần, không ghi log hai lần.
    """
    c = _xt_cho(context).pop(token, None)
    if c is not None and context.job_queue:
        for j in context.job_queue.get_jobs_by_name(f"xt:{token}"):
            j.schedule_removal()
    return c


async def _xt_lam(
    context: ContextTypes.DEFAULT_TYPE, c: kick_choice.Cho, *, boi: str = "",
    khong_xoa: bool = False,
) -> None:
    """Làm theo lựa chọn của một câu hỏi đã nhận (_xt_lay) rồi ghi log.

    boi rỗng = hết giờ, không ai bấm. Trong lúc chờ mà bot vừa bị tạm ngưng /
    tắt công tắc / chuyển chế độ thử thì không tự xoá - ngưng là ngưng hẳn.
    Có người bấm thì là lệnh trực tiếp (như /ban), vẫn làm.
    """
    await _xt_luu(context)

    ghi_chu = "" if boi else await _ly_do_khong_lan(context)
    con_o = c.con_o()
    chon = [] if khong_xoa or ghi_chu else [g for g in con_o if g in c.chon]
    ten = c.name or str(c.uid)
    if chon and len(chon) == len(con_o):
        # Tick hết = y như trước: xoá ở mọi nhóm, kể cả xoá phòng trước ở nhóm
        # họ chưa vào.
        _vua_ban[c.uid] = time.time()
        xong, mien, loi = await _ban_moi_nhom(
            context, c.uid, c.chat_id, ten, chi_moi_ra=(c.how == "kick"),
        )
    elif chon:
        # Có nhóm giữ lại = khách, chỉ dọn bớt: mời ra (vào lại được), đúng
        # những nhóm đã tick. Không đặt _vua_ban - đặt là scan() xoá luôn tin
        # của họ ở nhóm được giữ lại.
        xong, mien, loi = await _ban_moi_nhom(
            context, c.uid, c.chat_id, ten, chi_moi_ra=True, chi_nhom=chon,
        )
    else:
        xong, mien, loi = [], [], []
    if ghi_chu:
        giu, chon_boi = [], "hết giờ, không ai bấm"
    else:
        giu = [t for g, t in c.nhom if g not in chon]
        if boi:
            chon_boi = html.escape(boi) + (" — không xoá thêm" if khong_xoa else "")
        else:
            chon_boi = "hết giờ, không ai bấm — làm theo các ô đang tick"
    await _ghi_xoa_tay(
        context, chat_id=c.chat_id, chat_title=c.chat_title, uid=c.uid, name=c.name,
        username=c.username, admin_id=c.admin_id, admin_name=c.admin_name, how=c.how,
        xong=xong, mien=mien, loi=loi, ghi_chu=ghi_chu, giu=giu, chon_boi=chon_boi,
        tin_hoi=c.tin,
    )


async def _xt_het_gio(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Hết giờ chờ: làm theo các ô đang tick. Vừa có người bấm tick (gia hạn)
    thì hẹn lại đúng mốc mới."""
    token = context.job.data
    c = _xt_cho(context).get(token)
    if c is None:
        return
    con = c.han - time.time()
    if con > 1:
        context.job_queue.run_once(_xt_het_gio, con, data=token, name=f"xt:{token}")
        return
    c = _xt_lay(context, token)
    if c is not None:
        await _xt_lam(context, c)


async def on_xt_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Nút trên câu hỏi xoá tay: tick/bỏ tick một nhóm, xoá, không xoá thêm."""
    q = update.callback_query
    if q is None:
        return
    nut = kick_choice.doc_nut(q.data or "")
    if nut is None:
        await q.answer()
        return
    token, hanh, gid = nut
    c = _xt_cho(context).get(token)
    if c is None:
        await q.answer("Câu hỏi này đã xong hoặc hết hạn.", show_alert=True)
        with contextlib.suppress(TelegramError):
            await q.edit_message_reply_markup(reply_markup=None)
        return
    cfg, db = _cfg(context), _db(context)
    user = q.from_user
    if not (
        user.id == c.admin_id or user.id in cfg.owner_ids or await db.is_bot_admin(user.id)
    ):
        await q.answer("Chỉ người vừa xoá, owner hoặc bot admin mới bấm được.", show_alert=True)
        return
    ai = user.full_name or str(user.id)

    if hanh == kick_choice.TICK:
        if gid is None or not c.dao(gid):
            await q.answer()
            return
        c.han = max(c.han, time.time() + kick_choice.GIA_HAN_GIAY)
        await _xt_luu(context)
        await q.answer("Sẽ xoá ở nhóm này" if gid in c.chon else "Giữ lại ở nhóm này")
        with contextlib.suppress(TelegramError):
            await q.edit_message_text(
                kick_choice.cau_hoi(c), parse_mode="HTML",
                reply_markup=kick_choice.ban_phim(c), disable_web_page_preview=True,
            )
        return

    khong_xoa = hanh == kick_choice.THOI
    c = _xt_lay(context, token)
    if c is None:
        await q.answer("Câu hỏi này vừa xong rồi.", show_alert=True)
        return
    await q.answer("Không xoá thêm" if khong_xoa else "Đang xoá…")
    await _xt_lam(context, c, boi=ai, khong_xoa=khong_xoa)


async def on_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin ban/xoá ai đó trong Telegram -> bot lấy ID và xoá ở MỌI nhóm.

    Cần bot là admin của nhóm (Telegram chỉ gửi cập nhật thành viên cho admin)
    và CHAT_MEMBER trong allowed_updates (xem __main__.py).
    """
    upd = update.chat_member
    if upd is None or upd.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    old, new = upd.old_chat_member, upd.new_chat_member
    actor, target = upd.from_user, new.user
    if actor is None or target is None:
        return
    how = log_channels.manual_removal(
        old_status=old.status, old_is_member=bool(getattr(old, "is_member", False)),
        new_status=new.status,
        actor_id=actor.id, actor_is_bot=actor.is_bot,
        target_id=target.id, target_is_bot=target.is_bot,
        bot_id=context.bot.id,
    )
    if how is None:
        return
    await _xu_ly_xoa_tay(
        context, chat_id=upd.chat.id, chat_title=upd.chat.title or "", uid=target.id,
        name=target.full_name or "", username=target.username or "",
        admin_id=actor.id, admin_name=actor.full_name or "", how=how,
    )


# Một lần hốt ổ đuổi tối đa bấy nhiêu tài khoản. Chiến dịch lớn nhất đo được
# có 334 tài khoản; bắn từng ấy lệnh ban một lúc thì Telegram chặn tốc độ và
# bot đứng hình. Phần còn lại vẫn nằm trong database, tin kế tiếp của chúng
# lại kích hoạt hốt tiếp.
TRAN_HOT_MOT_LAN = 60

# Giữ bộ nhớ nội dung bao nhiêu ngày. Chiến dịch dài nhất đo được kéo 27 ngày,
# nên 45 ngày là còn dư dả. Chỉ áp dụng cho bài mà một người đăng - bài đã có
# từ hai người trở lên thì giữ lại vĩnh viễn, chúng là bằng chứng chiến dịch.
GIU_NOI_DUNG_NGAY = 45


async def _hot_ca_o(
    context: ContextTypes.DEFAULT_TYPE, van_tay_nd: int, loai: str, nhom_goc: int, tru: int
) -> None:
    """Bắt được chiến dịch thì đuổi luôn mọi acc đã đăng bài đó, ở MỌI nhóm.

    Bot thường chỉ xử lý cái tin nó vừa nhìn thấy. Nhưng chiến dịch chỉ lộ ra
    ở tài khoản thứ ba - hai acc trước đã đăng xong và đi mất, tin của chúng
    vẫn nằm nguyên trong nhóm. Xử mỗi acc cuối là bắt cóc bỏ đĩa.

    Database nhớ ai đã đăng bài đó ở nhóm nào, kể cả từ nhiều ngày trước, nên
    hốt được cả những acc đã đăng từ lâu chứ không chỉ trong ít phút vừa rồi.
    """
    db = _db(context)
    cfg = _cfg(context)
    cap = [(u, c) for u, c in await db.acc_cua_noi_dung(van_tay_nd, loai) if u != tru]
    if not cap:
        return

    # Bỏ những cặp (nhóm, người) đã ban rồi. Không có bước này thì MỖI lần
    # chiến dịch nổ thêm một tin, bot lại ban lại toàn bộ ổ - đo được: 203 tài
    # khoản thành 7.063 dòng log và chừng ấy lượt gọi Telegram vô ích trong
    # 5 ngày. Người đã đăng bài vẫn giữ trong noi_dung_acc để chiến dịch không
    # "quên" mất mình có bao nhiêu acc.
    da_ban = await db.banned_pairs()
    da_duoi_het = {u for _c, u in da_ban}
    cap = [(u, c) for u, c in cap if (c, u) not in da_ban]
    if not cap:
        return

    bo_qua = set(cfg.owner_ids) | await _bot_admin_ids(context)
    ly_do = "đồng phạm trong chiến dịch rải hàng loạt"
    duoi_het = await control.get_flag(db, cfg, "ban_all_groups")
    gioi_han = asyncio.Semaphore(5)
    xong = 0

    async def duoi(uid: int, gid: int) -> None:
        nonlocal xong
        async with gioi_han:
            # _mien_ban gồm cả seeding + trusted. Trước đây chỉ tha owner/admin:
            # acc seeding đăng bài của chủ bot TRƯỚC khi được thêm vào danh sách
            # thì mỗi lần bài đó "nổ" lại bị hốt - 54 lượt trong 30 ngày.
            if uid in bo_qua or await _mien_ban(uid, gid, context):
                return
            try:
                await context.bot.ban_chat_member(gid, uid, revoke_messages=True)
            except TelegramError:
                return
            await db.log_offence(gid, uid, 1, "ban", ly_do, "", "", van_tay_nd, loai)
            await db.forget_member(gid, uid)
            _theo_doi.quen(gid, uid)
            xong += 1
            # Đuổi khỏi mọi nhóm chỉ MỘT lần cho mỗi người, không phải mỗi nhóm.
            if duoi_het and uid not in da_duoi_het:
                da_duoi_het.add(uid)
                await _ban_moi_nhom(context, uid, gid, str(uid))

    await asyncio.gather(*(duoi(u, c) for u, c in cap[:TRAN_HOT_MOT_LAN]))
    log.info(
        "Hốt cả ổ (từ nhóm %s): đuổi thêm %d/%d tài khoản cùng chiến dịch.",
        nhom_goc, xong, len(cap),
    )


async def _check_brake(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Ban dồn dập trong thời gian ngắn -> tự chuyển sang chế độ chỉ ghi log.

    Ban hàng loạt gần như luôn là dấu hiệu một luật đang bắt oan, chứ không
    phải nhóm bị tấn công thật. Tự phanh lại rồi báo cho chủ bot vẫn hơn là
    quét sạch nhóm rồi mới phát hiện.
    """
    cfg = _cfg(context)
    if cfg.brake_limit <= 0:
        return
    db = _db(context)
    if await db.count_recent_bans(cfg.brake_window) < cfg.brake_limit:
        return
    if await control.effective_action(db, cfg) == "report":
        return  # đã phanh rồi

    await control.set_action(db, "report")
    await control.note_brake(db)
    log.error(
        "PHANH TỰ ĐỘNG: đã xử lý >= %d người trong %d giây. Chuyển sang chế độ "
        "chỉ ghi log. Kiểm tra /last_bans rồi bật lại bằng /action ban.",
        cfg.brake_limit, cfg.brake_window,
    )
    loi_nhan = (
        "🛑 <b>Bot đã tự phanh</b>\n\n"
        f"Vừa xử lý <b>{cfg.brake_limit}+</b> người trong {cfg.brake_window} giây — "
        "thường là dấu hiệu một luật đang bắt oan hàng loạt.\n\n"
        "Bot chuyển sang <b>chỉ ghi log</b>, không ban nữa.\n\n"
        "Xem /last_bans để kiểm tra. Đúng thì /action ban để bật lại, "
        "sai thì /undo để gỡ."
    )
    for oid in cfg.owner_ids:
        try:
            await context.bot.send_message(oid, loi_nhan, parse_mode="HTML")
        except TelegramError:
            pass


async def _punish(context: ContextTypes.DEFAULT_TYPE, msg: Message, action: str) -> str:
    """Thực thi hình phạt. Trả về hành động thực tế đã làm."""
    cfg = _cfg(context)
    chat_id = msg.chat_id

    # Luôn xoá tin trước - kể cả khi các bước sau thất bại.
    try:
        await msg.delete()
    except (BadRequest, Forbidden) as exc:
        log.warning("Không xoá được tin nhắn %s: %s", msg.message_id, exc)

    if action == "delete":
        return "delete"

    # Người gửi là một kênh -> chặn cả kênh đó.
    if msg.sender_chat is not None:
        try:
            await context.bot.ban_chat_sender_chat(chat_id, msg.sender_chat.id)
            return "ban"
        except TelegramError as exc:
            log.warning("Không chặn được kênh %s: %s", msg.sender_chat.id, exc)
            return "delete"

    if msg.from_user is None:
        return "delete"
    uid = msg.from_user.id

    try:
        if action == "ban":
            await context.bot.ban_chat_member(chat_id, uid, revoke_messages=True)
            return "ban"
        if action == "mute":
            until = datetime.now(timezone.utc) + timedelta(seconds=cfg.mute_seconds)
            await context.bot.restrict_chat_member(chat_id, uid, MUTED, until_date=until)
            return "mute"
    except (BadRequest, Forbidden) as exc:
        log.warning("Không xử lý được user %s trong %s: %s", uid, chat_id, exc)
        return "delete"
    return action


# ---------------------------------------------------------------------------
# Handler chính
# ---------------------------------------------------------------------------


# Sổ theo dõi nhịp gửi tin, dùng chung cho mọi nhóm. Nằm trong bộ nhớ nên
# khởi động lại là quên hết - đúng ý muốn: không ai bị phạt vì chuyện hôm qua.
_theo_doi = raivai.BoTheoDoi()

# uid -> lúc bị ban. concurrent_updates=16: một acc bắn 20 nhóm trong vài giây
# thì 20 tin được xử lý SONG SONG, tin nào cũng tự ban + tự đuổi khỏi 19 nhóm
# kia = 400 lượt gọi Telegram cho một người. Ban rồi thì các tin còn lại chỉ
# cần xoá, không ban lại.
_vua_ban: dict[int, float] = {}
VUA_BAN_GIAY = 120


async def _xet_chien_dich(
    context: ContextTypes.DEFAULT_TYPE,
    vt: int | None,
    loai: str,
    mau: str,
    user_id: int,
    chat_id: int,
    nguong: int,
) -> tuple[str, int] | None:
    """Bài này đã có bao nhiêu tài khoản KHÁC NHAU đăng, ở bất kỳ nhóm nào?

    Đây là luật không dựa vào nội dung nói gì. Kẻ spam đổi hết từ khoá, bỏ hết
    link, viết lại cả bài vẫn dính - vì cái lộ ra không nằm trong một tin, mà
    nằm ở chỗ nhiều tài khoản cùng đăng một thứ. Vân tay chịu được sửa vặt nên
    xào lại vài chữ, hay nén lại tấm ảnh, cũng vẫn gộp chung.

    Trả về (lý do, vân tay) nếu đủ thành chiến dịch, None nếu chưa.
    """
    if vt is None:
        return None
    db = _db(context)
    vt, so_acc = await db.ghi_noi_dung(vt, mau, user_id, chat_id, loai)
    if so_acc < nguong or await db.noi_dung_duoc_tha(vt, loai):
        return None

    # Acc seeding không tính vào ngưỡng, và bài nào có acc seeding từng đăng là
    # bài của chủ bot - tha luôn, ghi nhớ để lần sau khỏi tra lại. Không có
    # bước này thì quảng cáo của chính chủ bot (5 acc seeding cùng đăng) là
    # một "chiến dịch" vĩnh viễn, ai đăng lại cũng bị ban làm acc thứ 6.
    seeding = (await _chat_rules(chat_id, context)).seeding
    cac_acc = {u for u, _c in await db.acc_cua_noi_dung(vt, loai)}
    if cac_acc & seeding:
        await db.tha_noi_dung(vt, loai)
        log.info("Tha nội dung %s: có acc seeding đã đăng.", vt)
        return None
    so_acc = len(cac_acc - seeding)
    if so_acc < nguong:
        return None
    cai_gi = "một tấm ảnh" if loai == "a" else "bài này"
    return f"{so_acc} tài khoản khác nhau cùng đăng {cai_gi} (chiến dịch rải)", vt


# --- Chống ảnh/video đăng lại (xem trunglap.py) ---

# Tin báo trong nhóm tự xoá sau chừng này giây.
BAO_TRUNG_SONG = 10
# Mỗi người chỉ bị báo một lần trong chừng này giây: đăng lại album 10 tấm là
# 10 tin, báo 10 lần thì nhóm ngập tin của bot.
BAO_TRUNG_CACH = 60
_da_bao_trung: dict[tuple[int, int], float] = {}


def _so_giay(thoi_luong) -> int:
    """Thời lượng video: số giây ở PTB 22, timedelta từ PTB 23."""
    if isinstance(thoi_luong, timedelta):
        return int(thoi_luong.total_seconds())
    return int(thoi_luong or 0)


def _luc_truoc(giay: float) -> str:
    giay = max(0, int(giay))
    if giay < 3600:
        return f"{max(1, giay // 60)} phút trước"
    if giay < 86400:
        return f"{giay // 3600} giờ trước"
    return f"{giay // 86400} ngày trước"


def _link_tin(chat: Chat, message_id: int) -> str:
    """Link tới một tin trong nhóm. Nhóm thường (chưa lên supergroup) không có."""
    if chat.username:
        return f"https://t.me/{chat.username}/{message_id}"
    so = str(chat.id)
    return f"https://t.me/c/{so[4:]}/{message_id}" if so.startswith("-100") else ""


async def _van_tay_video_tin(context: ContextTypes.DEFAULT_TYPE, video) -> list[int | None]:
    """Tải video về file tạm rồi lấy vân tay ba khung. Rỗng nếu không làm được."""
    if not trunglap.AVAILABLE or (video.file_size or 0) > trunglap.TOI_DA_TAI:
        return []
    fd, duong_dan = tempfile.mkstemp(prefix="trung-", suffix=".mp4")
    os.close(fd)
    try:
        try:
            tep = await context.bot.get_file(video.file_id)
            await asyncio.wait_for(
                tep.download_to_drive(duong_dan, read_timeout=VIDEO_READ_TIMEOUT),
                timeout=VIDEO_TOTAL_BUDGET,
            )
        except (TelegramError, asyncio.TimeoutError, OSError) as exc:
            log.warning("Không tải được video %s để so trùng: %s", video.file_unique_id, exc)
            return []
        return await trunglap.van_tay_video(duong_dan, _so_giay(video.duration))
    finally:
        with contextlib.suppress(OSError):
            os.remove(duong_dan)


async def _bao_trung(
    context: ContextTypes.DEFAULT_TYPE, msg: Message, cai_gi: str, mid_cu: int, ts_cu: int
) -> None:
    """Một tin ngắn trong nhóm cho người vừa bị xoá biết vì sao, tự xoá sau
    BAO_TRUNG_SONG giây."""
    user = msg.from_user
    uid = msg.sender_chat.id if msg.sender_chat else (user.id if user else 0)
    now = time.time()
    if _da_bao_trung.get((msg.chat_id, uid), 0) > now - BAO_TRUNG_CACH:
        return
    _da_bao_trung[(msg.chat_id, uid)] = now
    if len(_da_bao_trung) > 5000:
        for k in [k for k, t in _da_bao_trung.items() if t < now - BAO_TRUNG_CACH]:
            _da_bao_trung.pop(k, None)

    if msg.sender_chat is None and user is not None:
        ai = f'<a href="tg://user?id={user.id}">{html.escape(user.full_name)}</a>'
    elif msg.sender_chat is not None and msg.sender_chat.id == msg.chat_id:
        ai = "<b>Admin ẩn danh</b>"
    else:
        ai = f"<b>{html.escape(msg.sender_chat.title if msg.sender_chat else '?')}</b>"
    link = _link_tin(msg.chat, mid_cu)
    goc = f' (<a href="{link}">bản gốc</a>)' if link else ""
    text = (
        f"♻️ {ai}: {cai_gi} này đã có trong nhóm từ {_luc_truoc(now - ts_cu)}{goc}, "
        "bot đã xoá bản đăng lại."
    )
    try:
        sent = await context.bot.send_message(
            msg.chat_id, text, parse_mode="HTML", disable_web_page_preview=True,
            disable_notification=True,
            message_thread_id=msg.message_thread_id if msg.is_topic_message else None,
        )
    except TelegramError as exc:
        log.warning("Không gửi được tin báo trùng ở %s: %s", msg.chat_id, exc)
        return
    if context.job_queue:
        context.job_queue.run_once(
            _delete_later, BAO_TRUNG_SONG, data=(msg.chat_id, [sent.message_id])
        )


async def _bao_tuong_dong(
    context: ContextTypes.DEFAULT_TYPE, msg: Message, cai_gi: str, mid_cu: int, ts_cu: int,
    do_lech: int,
) -> None:
    """Reply thẳng vào tin chỉ GIỐNG (chưa chắc trùng) để admin xem tay. Tin
    này không tự xoá: nó là dấu để admin tìm lại."""
    link = _link_tin(msg.chat, mid_cu)
    goc = f'<a href="{link}">bản đã đăng</a>' if link else "bản đã đăng"
    giong = 100 - round(do_lech * 100 / 63)
    try:
        await msg.reply_html(
            f"⚠️ {cai_gi.capitalize()} này giống ~{giong}% {goc} {_luc_truoc(time.time() - ts_cu)}"
            " — bot không xoá, admin kiểm tra giúp.",
            do_quote=True, disable_web_page_preview=True, disable_notification=True,
        )
    except TelegramError as exc:
        log.warning("Không reply được tin nghi trùng ở %s: %s", msg.chat_id, exc)


async def _xet_trung_lap(
    context: ContextTypes.DEFAULT_TYPE, msg: Message, vt_anh: int | None
) -> str | None:
    """Ảnh/video này đã có trong nhóm mấy ngày qua chưa?

    Trùng (cùng file, hoặc vân tay lệch <= CHONG_TRUNG_LECH_XOA) thì xoá. Chỉ
    giống (lệch <= CHONG_TRUNG_LECH) thì giữ lại và reply cho admin xem tay -
    hai tấm chụp liền nhau cùng một dáng cũng lệch chừng đó, xoá thì oan.

    Áp dụng với MỌI người, kể cả admin, admin ẩn danh, acc seeding: chủ bot
    muốn vậy ở những nhóm bật chống trùng. Chỉ xoá chứ không bao giờ ban.
    vt_anh là vân tay ảnh đã tính sẵn (None nếu là video hay ảnh phẳng).

    Trả về "xoa", "giong", hoặc None nếu chưa từng thấy.
    """
    cfg, db = _cfg(context), _db(context)
    uid = msg.sender_chat.id if msg.sender_chat else (msg.from_user.id if msg.from_user else 0)
    if msg.photo:
        loai, media, thoi_luong, cai_gi = "photo", msg.photo[-1], 0, "ảnh"
    else:
        loai, media, cai_gi = "video", msg.video, "video"
        thoi_luong = _so_giay(msg.video.duration)
    chung = dict(
        chat_id=msg.chat_id, message_id=msg.message_id, user_id=uid, loai=loai,
        file_uid=media.file_unique_id, thoi_luong=thoi_luong,
        giu_giay=cfg.chong_trung_ngay * 86400,
        lech_toi_da=cfg.chong_trung_lech, lech_xoa=cfg.chong_trung_lech_xoa,
    )

    cu = None
    if loai == "photo":
        cac_vt = [vt_anh]
    else:
        # Gửi lại đúng file cũ thì tra file_unique_id là đủ - khỏi tải 20MB.
        cu = await db.media_trung_hoac_ghi(**chung, ghi=False)
        cac_vt = [] if cu else await _van_tay_video_tin(context, msg.video)
    if cu is None:
        cu = await db.media_trung_hoac_ghi(
            **chung, file_hash=trunglap.ma_hoa(cac_vt),
            so=trunglap.bo_so(cac_vt, thoi_luong),
        )
    if cu is None:
        return None

    mid_cu, _uid_cu, ts_cu, do_lech = cu
    xoa = do_lech <= cfg.chong_trung_lech_xoa
    che_do = await control.effective_action(db, cfg)
    if che_do != "report":
        if not xoa:
            await _bao_tuong_dong(context, msg, cai_gi, mid_cu, ts_cu, do_lech)
        else:
            try:
                await msg.delete()
            except TelegramError as exc:
                # Không xoá được thì đừng báo là đã xoá.
                log.warning("Không xoá được %s trùng %s: %s", cai_gi, msg.message_id, exc)
                return "xoa"
            if await control.get_flag(db, cfg, "chong_trung_bao"):
                await _bao_trung(context, msg, cai_gi, mid_cu, ts_cu)

    # Link trần trong lý do: Telegram tự biến thành link bấm được ở kênh log.
    khi = _luc_truoc(time.time() - ts_cu)
    if xoa:
        ly_do = f"{cai_gi} đăng lại, trùng tin {mid_cu} từ {khi}"
    else:
        ly_do = (
            f"{cai_gi} giống tin {mid_cu} ({khi}), lệch {do_lech}/63 - chưa xoá, cần xem: "
            f"{_link_tin(msg.chat, msg.message_id) or msg.message_id}"
        )
    hanh_dong = "report" if che_do == "report" else ("delete" if xoa else "nghi trùng")
    await _report(
        context, msg.chat, msg, Verdict(reasons=[ly_do]), hanh_dong, kind=log_channels.SOURCE
    )
    return "xoa" if xoa else "giong"


async def on_media_trung(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Chống ảnh/video đăng lại - handler riêng ở nhóm 2, chạy SAU scan().

    Tách khỏi scan() vì scan() bỏ qua ngay người được miễn, còn ở đây thì không
    ai được miễn. Tin scan() đã xử lý vì spam thì không tới được đây (scan() dừng
    chuỗi handler bằng ApplicationHandlerStop), nên không bị ghi nhớ.
    """
    msg, chat = update.effective_message, update.effective_chat
    cfg, db = _cfg(context), _db(context)
    if msg is None or chat is None or chat.id not in cfg.chong_trung_nhom:
        return
    if not await control.get_flag(db, cfg, "chong_trung"):
        return
    dang_ngung, _ = await control.is_paused(db)
    if dang_ngung:
        return
    vt_anh = None
    if msg.photo:
        _, _, _, vt_anh = await _scan_image(msg, context, chi_van_tay=True)
    await _xet_trung_lap(context, msg, vt_anh)


async def scan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    chat = update.effective_chat
    if msg is None or chat is None or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    # Chạy một lần cho mỗi nhóm: báo ngay nếu bot thiếu quyền.
    await _warn_if_crippled(chat, context)

    if await _is_exempt(msg, context):
        return

    # Vừa bị ban ở nhóm khác trong ít giây trước: _ban_moi_nhom đang lo phần
    # còn lại. Chỉ xoá tin này, không chấm lại, không ban lại.
    if msg.from_user and _vua_ban.get(msg.from_user.id, 0) > time.time() - VUA_BAN_GIAY:
        try:
            await msg.delete()
        except TelegramError:
            pass
        raise ApplicationHandlerStop   # tin đã xoá: chống trùng khỏi xét

    # Đang tạm ngưng (bấm nút hoặc /pause) thì bỏ qua hết, kể cả quét ảnh -
    # ngưng là ngưng hẳn, đỡ tốn băng thông và CPU.
    dang_ngung, _ = await control.is_paused(_db(context))
    if dang_ngung:
        return

    # Chưa biết ai là admin (mạng lỗi, chưa lấy được lần nào) thì KHÔNG xử phạt.
    # Thà để lọt vài tin trong ít giây còn hơn ban nhầm admin - ban thì phải gỡ
    # tay, mà admin bị ban còn mất luôn quyền gỡ.
    if not await _admins_known(chat.id, context):
        return

    cfg = _cfg(context)
    db = _db(context)
    rules = await _chat_rules(chat.id, context)

    # Kiểm tra blacklist sớm — ghi đè cả trạng thái "tin cậy".
    sender_id = msg.sender_chat.id if msg.sender_chat else (
        msg.from_user.id if msg.from_user else None
    )
    force_punish = sender_id is not None and sender_id in rules.blocked
    force_reason = "trong danh sách chặn cứng"
    fwd_exempt = False
    # Khác None khi bắt được chiến dịch rải: dùng để hốt cả ổ sau khi ban.
    van_tay_chien_dich: int | None = None
    loai_chien_dich = "t"
    theo_doi_rai = False

    # --- Chống rải hàng loạt ---
    # Xét trước mọi thứ khác vì đây là luật về HÀNH VI, không phải nội dung:
    # nó bắt được cả những tin mà đọc riêng từng cái thì hoàn toàn vô hại.
    # Acc seeding của mình đăng trùng nhau là chuyện bình thường nên bỏ qua.
    if (
        not force_punish
        and msg.sender_chat is None
        and msg.from_user is not None
        and msg.from_user.id not in rules.seeding
        and await control.get_flag(db, cfg, "chong_rai")
    ):
        # Tin ĐÃ SỬA vẫn được quét nội dung (Telegram gửi lại cả tin), nhưng
        # không tính vào nhịp gửi: sửa lỗi chính tả 4 lần trong 2 phút mà bị
        # ban vì "gửi lại cùng nội dung 4 lần" thì oan.
        ly_do_rai = None if update.edited_message is not None else _theo_doi.ghi(
            chat.id,
            msg.from_user.id,
            " ".join(filter(None, [msg.text, msg.caption])),
            msg.photo[-1].file_unique_id if msg.photo else "",
            cfg,
        )
        if ly_do_rai:
            force_punish = True
            force_reason = ly_do_rai

        # Bộ nhớ nội dung xuyên nhóm - xem _xet_chien_dich.
        if not force_punish:
            chu_goc = " ".join(filter(None, [msg.text, msg.caption]))
            kq = await _xet_chien_dich(
                context, vantay.van_tay(chu_goc), "t",
                chu_goc, msg.from_user.id, chat.id, cfg.raid_users,
            )
            if kq:
                force_punish, force_reason, van_tay_chien_dich = True, kq[0], kq[1]
        theo_doi_rai = not force_punish

    is_new = False
    offences = 0
    if msg.sender_chat is None and msg.from_user is not None:
        first_seen, msg_count, trusted = await db.touch_member(chat.id, msg.from_user.id)
        if trusted and not force_punish:
            return
        is_new = (time.time() - first_seen) < cfg.new_member_seconds or msg_count <= 3
        offences = await db.count_offences(chat.id, msg.from_user.id)
        if not force_punish:
            fwd_exempt = msg.from_user.id in rules.seeding

    # Nhóm bật chống trùng: tính luôn vân tay ở lượt tải này để on_media_trung
    # khỏi tải ảnh lần hai.
    has_qr, qr_payloads, ocr_text, vt_anh = await _scan_image(
        msg, context, can_van_tay=chat.id in cfg.chong_trung_nhom and bool(msg.photo)
    )

    # Vân tay ẢNH: bắt chiến dịch rải bằng ảnh, thứ mà bộ nhớ chữ mù hoàn toàn.
    # Ngưỡng cao hơn chữ một bậc: ba người cùng đăng lại một tấm meme trong
    # nhóm đông là chuyện thường, ba người cùng gõ y hệt một đoạn chữ dài thì
    # không.
    if theo_doi_rai and vt_anh is not None:
        kq = await _xet_chien_dich(
            context, vt_anh, "a", "", msg.from_user.id, chat.id, cfg.raid_users_anh,
        )
        if kq:
            force_punish, force_reason = True, kq[0]
            van_tay_chien_dich, loai_chien_dich = kq[1], "a"

    # Người HỎI "nhóm này có lừa đảo không?" là người cẩn thận, không phải spam.
    # Chỉ miễn khi tin nhắn thuần chữ: không link, không ảnh, không QR, không @.
    # Nếu không, kẻ spam chỉ cần thêm dấu ? vào cuối là thoát hết mọi luật.
    plain_text = not (
        msg.photo or msg.video or msg.document or msg.animation or msg.sticker
        or msg.entities or msg.caption_entities or msg.reply_markup or has_qr
    )
    benign_question = plain_text and looks_like_question(msg.text or "")

    # Từ cấm: soi sau khi có QR + OCR để gộp cả chữ nằm trong ảnh.
    if not force_punish and rules.keywords:
        combined = " ".join(filter(None, [msg.text, msg.caption, *qr_payloads, ocr_text]))
        if combined:
            khop = _khop_tu_cam(rules.keywords, combined)
            if khop:
                # Khớp chuỗi thôi chưa đủ. Xét xem người viết đang nhắm vào ai:
                # tố cáo nhóm này, hay chỉ kể chuyện phim / trích tin / đặt câu
                # hỏi. Đây là chỗ khác biệt so với bot chỉ so chuỗi đơn thuần.
                matched, bo_qua = ngucanh.loc(combined, khop)
                if matched:
                    force_punish = True
                    force_reason = f"từ bị cấm: {', '.join(sorted(matched)[:3])}"
                elif bo_qua:
                    log.debug("Bỏ qua từ cấm theo ngữ cảnh: %s", "; ".join(bo_qua[:3]))

    facts = _extract_facts(
        msg, is_new, offences, has_qr, qr_payloads, fwd_exempt=fwd_exempt,
        ocr_text=ocr_text, is_question=benign_question,
        sender_name=(
            msg.from_user.full_name if msg.from_user
            else (msg.sender_chat.title if msg.sender_chat else "")
        ) or "",
    )

    if force_punish:
        verdict = Verdict(reasons=[force_reason])
    else:
        # rules.cfg đã gộp sẵn whitelist domain + @ của admin nhóm.
        verdict = analyse(facts, rules.cfg)

    if not verdict.is_spam:
        return

    # Chế độ lúc chạy (đổi bằng /action hoặc do phanh tự động) đè lên .env.
    che_do = await control.effective_action(db, cfg)

    action = "report" if che_do == "report" else await _punish(context, msg, che_do)

    uid = msg.sender_chat.id if msg.sender_chat else (msg.from_user.id if msg.from_user else 0)
    ten = (
        msg.from_user.full_name if msg.from_user
        else (msg.sender_chat.title if msg.sender_chat else "")
    )
    await db.log_offence(
        chat.id, uid, len(verdict.reasons), action, "; ".join(verdict.reasons),
        msg.text or msg.caption or "", ten or "",
        van_tay_chien_dich or 0, loai_chien_dich if van_tay_chien_dich else "",
    )
    await _report(context, chat, msg, verdict, action)

    if action == "ban":
        if msg.sender_chat is None:
            _vua_ban[uid] = time.time()
            if len(_vua_ban) > 5000:
                han = time.time() - VUA_BAN_GIAY
                for u in [u for u, t in _vua_ban.items() if t < han]:
                    _vua_ban.pop(u, None)
        # Bi ban roi thi khong con la thanh vien - xoa khoi bang members de
        # khong hien trong danh sach va khong tinh vao thong ke nua.
        await db.forget_member(chat.id, uid)
        _theo_doi.quen(chat.id, uid)
        # Đuổi luôn khỏi các nhóm còn lại. Chạy nền để không giữ chân tin
        # nhắn kế tiếp - ban 15 nhóm mất vài giây.
        if await control.get_flag(db, cfg, "ban_all_groups") and msg.sender_chat is None:
            asyncio.create_task(_ban_moi_nhom(context, uid, chat.id, ten or str(uid)))
        # Nếu đây là chiến dịch rải, hốt luôn những acc đã đăng cùng bài đó.
        if van_tay_chien_dich is not None:
            asyncio.create_task(
                _hot_ca_o(context, van_tay_chien_dich, loai_chien_dich, chat.id, uid)
            )
    if action in ("ban", "mute"):
        await _check_brake(context)
    # Tin rác đã bị xoá: dừng ở đây để on_media_trung (nhóm 2) không ghi nhớ nó.
    # Chế độ report thì tin còn nguyên, cứ để chống trùng xét tiếp.
    if action != "report":
        raise ApplicationHandlerStop


# Tin nhắn dịch vụ: thuộc tính trên Message ứng với từng nhóm.
SERVICE_FIELDS: dict[str, tuple[str, ...]] = {
    "join": ("new_chat_members",),
    "leave": ("left_chat_member",),
    "pin": ("pinned_message",),
    "title": ("new_chat_title",),
    "photo": ("new_chat_photo", "delete_chat_photo"),
    "videochat": (
        "video_chat_started",
        "video_chat_ended",
        "video_chat_scheduled",
        "video_chat_participants_invited",
    ),
    "forum": (
        "forum_topic_created",
        "forum_topic_edited",
        "forum_topic_closed",
        "forum_topic_reopened",
        "general_forum_topic_hidden",
        "general_forum_topic_unhidden",
    ),
    "other": (
        "message_auto_delete_timer_changed",
        "proximity_alert_triggered",
        "write_access_allowed",
        "users_shared",
        "chat_shared",
        "giveaway_created",
        "giveaway_completed",
        "chat_background_set",
        "boost_added",
        "group_chat_created",
        "supergroup_chat_created",
        "channel_chat_created",
    ),
}


def _service_kind(msg: Message) -> str | None:
    """Tin này thuộc nhóm dịch vụ nào (nếu có)."""
    for kind, fields in SERVICE_FIELDS.items():
        if any(getattr(msg, f, None) for f in fields):
            return kind
    return None


# ---------------------------------------------------------------------------
# Captcha khi vào nhóm (xem captcha.py)
# ---------------------------------------------------------------------------

_so_captcha = captcha.SoCaptcha()


async def _quyen_mac_dinh(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> ChatPermissions:
    """Quyền mặc định của nhóm, để trả lại đúng như cũ sau khi qua captcha.

    Không dùng "cho hết mọi quyền": nhóm có thể đã tắt poll hay sticker cho
    tất cả thành viên, trả kiểu đó là vô tình cấp thêm quyền cho người mới.
    """
    cache: dict[int, tuple[float, ChatPermissions]] = context.bot_data.setdefault("quyen_nhom", {})
    hit = cache.get(chat_id)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    chat = await context.bot.get_chat(chat_id)
    quyen = chat.permissions or ChatPermissions.all_permissions()
    if group_hours.is_closed(quyen):
        # Nhóm đang đóng (theo giờ hay admin tự đóng): trả quyền lúc MỞ. Trả
        # đúng quyền hiện tại là khoá người qua captcha ban đêm luôn cả khi
        # sáng nhóm mở lại. Nhóm còn đóng thì họ vẫn chưa nhắn được: quyền
        # riêng của một người không vượt được quyền chung của nhóm.
        quyen = group_hours.OPEN
    cache[chat_id] = (time.time(), quyen)
    return quyen


async def _captcha_mien(chat_id: int, user, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Ai không bao giờ bị hỏi captcha."""
    cfg, db = _cfg(context), _db(context)
    if user.is_bot or user.id in cfg.owner_ids:
        return True
    if user.id in await _bot_admin_ids(context) or user.id in await _admin_ids(chat_id, context):
        return True
    if user.id in (await _chat_rules(chat_id, context)).seeding:
        return True
    if await db.is_trusted(chat_id, user.id):
        return True
    # Đã qua captcha ở nhóm khác: 20 nhóm hỏi 20 lần là tự đuổi khách.
    return await db.da_qua_captcha(user.id, captcha.NHO_NGAY)


async def _captcha_bat_dau(chat: Chat, user, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Khoá người mới và treo nút xác nhận. Không bấm kịp thì mời ra."""
    cfg = _cfg(context)
    if await _captcha_mien(chat.id, user, context):
        return
    try:
        await context.bot.restrict_chat_member(chat.id, user.id, captcha.KHOA)
    except TelegramError as exc:
        # Thiếu quyền hạn chế thành viên thì captcha vô nghĩa. Báo một lần rồi thôi.
        da_bao = context.bot_data.setdefault("captcha_loi", set())
        if chat.id not in da_bao:
            da_bao.add(chat.id)
            log.warning("Captcha ở %s không khoá được người mới (%s) - bot cần quyền "
                        "'Hạn chế thành viên'.", chat.title or chat.id, exc)
        return

    try:
        sent = await chat.send_message(
            captcha.noi_dung(user.full_name, cfg.captcha_seconds),
            parse_mode="HTML",
            reply_markup=captcha.ban_phim(user.id),
            disable_notification=True,
        )
    except TelegramError as exc:
        log.warning("Không gửi được captcha ở %s: %s", chat.id, exc)
        return

    _so_captcha.them(captcha.DangCho(
        chat.id, user.id, sent.message_id,
        time.time() + cfg.captcha_seconds, user.full_name or "",
    ))
    if context.job_queue:
        context.job_queue.run_once(
            _captcha_het_gio, cfg.captcha_seconds,
            data=(chat.id, user.id), name=f"cap:{chat.id}:{user.id}",
        )


async def _captcha_xong(chat_id: int, user_id: int, context: ContextTypes.DEFAULT_TYPE,
                        qua: bool) -> None:
    """Dọn dẹp sau captcha: xoá tin, huỷ job, mở khoá (nếu qua) hoặc mời ra."""
    cho = _so_captcha.xoa(chat_id, user_id)
    if cho is None:
        return
    if context.job_queue:
        for job in context.job_queue.get_jobs_by_name(f"cap:{chat_id}:{user_id}"):
            job.schedule_removal()
    try:
        await context.bot.delete_message(chat_id, cho.message_id)
    except TelegramError:
        pass

    db = _db(context)
    if qua:
        try:
            await context.bot.restrict_chat_member(
                chat_id, user_id, await _quyen_mac_dinh(chat_id, context)
            )
        except TelegramError as exc:
            log.warning("Không mở khoá được %s ở %s sau captcha: %s", user_id, chat_id, exc)
        await db.ghi_qua_captcha(user_id)
        _so_captcha.quen_truot(user_id)
        return

    # Trượt: mời ra nhưng gỡ ban ngay để vào lại thử tiếp. Trượt tới lần thứ
    # TRUOT_TOI_DA thì không còn là người vô ý nữa - ban thật, đuổi khỏi mọi nhóm.
    so_lan = _so_captcha.ghi_truot(user_id)
    ban_that = so_lan >= captcha.TRUOT_TOI_DA
    try:
        await context.bot.ban_chat_member(chat_id, user_id)
        if not ban_that:
            await context.bot.unban_chat_member(chat_id, user_id, only_if_banned=True)
    except TelegramError as exc:
        log.warning("Không mời ra được %s ở %s: %s", user_id, chat_id, exc)
        return
    if ban_that:
        await db.log_offence(chat_id, user_id, 1, "ban",
                             f"trượt captcha {so_lan} lần liên tiếp", "", cho.ten)
        await db.forget_member(chat_id, user_id)
        if await control.get_flag(db, _cfg(context), "ban_all_groups"):
            asyncio.create_task(_ban_moi_nhom(context, user_id, chat_id, cho.ten or str(user_id)))
        log.info("Captcha: ban %s (%s) sau %d lần trượt.", cho.ten, user_id, so_lan)


async def _captcha_dang_bat(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Captcha còn hiệu lực với nhóm này không (công tắc chính hoặc tự bật)?"""
    db, cfg = _db(context), _cfg(context)
    if await control.get_flag(db, cfg, "captcha"):
        return True
    tam = context.bot_data.get("captcha_tam", {})
    return (await control.get_flag(db, cfg, "captcha_tu_dong")
            and tam.get(chat_id, 0) > time.time())


async def _captcha_het_gio(context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id, user_id = context.job.data
    # Admin tắt captcha trong lúc người này đang chờ -> thả ra, không đá.
    # Tắt captcha là "thôi không kiểm nữa", không phải "đá hết người đang chờ".
    qua = not await _captcha_dang_bat(chat_id, context)
    await _captcha_xong(chat_id, user_id, context, qua=qua)


async def _captcha_tha_het(context: ContextTypes.DEFAULT_TYPE) -> int:
    """Thả mọi người đang chờ captcha (gọi khi admin tắt công tắc). Trả về số người."""
    context.bot_data.get("captcha_tam", {}).clear()
    cho = list(_so_captcha.dang_cho.values())
    for c in cho:
        await _captcha_xong(c.chat_id, c.user_id, context, qua=True)
    return len(cho)


async def on_captcha_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if q is None or q.message is None:
        return
    try:
        cho_ai = int((q.data or "")[4:])
    except ValueError:
        await q.answer()
        return
    if q.from_user.id != cho_ai:
        await q.answer("Nút này dành cho người vừa vào nhóm.", show_alert=True)
        return
    await q.answer("Cảm ơn, chào mừng bạn!")
    await _captcha_xong(q.message.chat_id, cho_ai, context, qua=True)


async def on_service(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Ghi mốc gia nhập, chạy captcha, rồi xoá tin dịch vụ theo cấu hình."""
    msg = update.effective_message
    if msg is None or msg.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    await _warn_if_crippled(msg.chat, context)

    # Ghi mốc thời gian vào nhóm TRƯỚC khi xoá - cần để biết ai là thành viên mới.
    if msg.new_chat_members:
        db = _db(context)
        cfg = _cfg(context)
        bat_captcha = await control.get_flag(db, cfg, "captcha")

        # Đợt vào dồn dập = bot army đang đổ bộ. Tự bật captcha cho nhóm này
        # một lúc, dù công tắc chung đang tắt. Đây là cách giữ bot im lặng ngày
        # thường mà vẫn có cửa chắn đúng lúc cần - Rose bắt admin tự bật tay.
        tam = context.bot_data.setdefault("captcha_tam", {})
        if cfg.captcha_auto_joins > 0 and await control.get_flag(db, cfg, "captcha_tu_dong"):
            hang = context.bot_data.setdefault("dot_vao", {}).setdefault(
                msg.chat_id, deque(maxlen=200)
            )
            n = 0
            for m in msg.new_chat_members:
                if not m.is_bot:
                    n = captcha.ghi_luot_vao(hang, time.time(), captcha.CUA_SO_DOT_VAO)
            if n >= cfg.captcha_auto_joins and tam.get(msg.chat_id, 0) < time.time():
                tam[msg.chat_id] = time.time() + cfg.captcha_auto_minutes * 60
                log.warning(
                    "%d người vào %s trong %d giây - tự bật captcha %d phút.",
                    n, msg.chat.title or msg.chat_id, captcha.CUA_SO_DOT_VAO,
                    cfg.captcha_auto_minutes,
                )
                await _send_log(
                    context, log_channels.BOT,
                    f"🔐 <b>{html.escape(msg.chat.title or str(msg.chat_id))}</b>: "
                    f"{n} người vào trong {captcha.CUA_SO_DOT_VAO}s → tự bật captcha "
                    f"{cfg.captcha_auto_minutes} phút.",
                )
        if not bat_captcha and tam.get(msg.chat_id, 0) > time.time():
            bat_captcha = True

        for member in msg.new_chat_members:
            if not member.is_bot:
                await db.mark_joined(msg.chat_id, member.id)
                if bat_captcha:
                    await _captcha_bat_dau(msg.chat, member, context)

    # Rời nhóm khi đang chờ captcha thì dọn luôn, khỏi treo nút vô chủ.
    if msg.left_chat_member and _so_captcha.lay(msg.chat_id, msg.left_chat_member.id):
        cho = _so_captcha.xoa(msg.chat_id, msg.left_chat_member.id)
        if cho:
            try:
                await context.bot.delete_message(msg.chat_id, cho.message_id)
            except TelegramError:
                pass

    kinds = await _service_kinds_for(msg.chat_id, context)
    if not kinds:
        return
    kind = _service_kind(msg)
    if kind is None or kind not in kinds:
        return
    try:
        await msg.delete()
    except (BadRequest, Forbidden) as exc:
        log.warning("Không xoá được tin dịch vụ (%s) trong %s: %s", kind, msg.chat_id, exc)


# ---------------------------------------------------------------------------
# Lệnh quản trị (im lặng: tự xoá sau SELF_DESTRUCT giây)
# ---------------------------------------------------------------------------


async def _delete_later(context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id, message_ids = context.job.data
    for mid in message_ids:
        try:
            await context.bot.delete_message(chat_id, mid)
        except TelegramError:
            pass


def _chia_tin(text: str, toi_da: int = TIN_TOI_DA) -> list[str]:
    """Cắt tin dài thành nhiều tin, ưu tiên cắt ở dòng trống rồi tới xuống dòng.

    /status với 21 nhóm dài hơn 4096 ký tự: Telegram từ chối "Message is too
    long" và người gõ lệnh không nhận được gì - đã xảy ra thật. Thẻ HTML trong
    bot luôn đóng ngay trong dòng, nên cắt theo dòng không làm hỏng định dạng.
    """
    if len(text) <= toi_da:
        return [text]
    phan: list[str] = []
    while len(text) > toi_da:
        cat = text.rfind("\n\n", 0, toi_da)
        if cat < toi_da // 2:
            cat = text.rfind("\n", 0, toi_da)
        if cat < toi_da // 2:
            cat = toi_da   # một dòng dài bất thường: đành cắt ngang
        phan.append(text[:cat].rstrip("\n"))
        text = text[cat:].lstrip("\n")
    if text:
        phan.append(text)
    return phan


async def _quiet_reply(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    """Trả lời rồi tự xoá sau SELF_DESTRUCT giây, để nhóm luôn sạch.

    Trong chat riêng thì giữ lại - người dùng cần đọc và copy nội dung.
    Tin dài quá giới hạn Telegram được cắt thành nhiều tin nối tiếp.
    """
    # Điểm chốt duy nhất để làm mới cache: mọi lệnh đều kết thúc ở đây, nên
    # lệnh vừa sửa danh sách sẽ có hiệu lực ngay. Đặt ở một chỗ thay vì rải
    # _invalidate_rules() ra 15 chỗ ghi - thêm lệnh mới không lo quên.
    # Lệnh chỉ đọc cũng xoá cache, nhưng dựng lại chỉ tốn ~60µs nên không sao.
    _invalidate_rules(context)

    msg = update.effective_message
    ids = [msg.message_id]
    try:
        for phan in _chia_tin(text):
            sent = await msg.reply_html(phan, disable_web_page_preview=True)
            ids.append(sent.message_id)
    except TelegramError as exc:
        log.warning("Không trả lời được lệnh: %s", exc)

    if msg.chat.type == ChatType.PRIVATE:
        return
    if context.job_queue:
        context.job_queue.run_once(_delete_later, SELF_DESTRUCT, data=(msg.chat_id, ids))


def _require_owner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Chỉ owner (OWNER_IDS) — dùng cho lệnh /add_admin, /delete_admin, /set_group."""
    user = update.effective_user
    return user is not None and user.id in _cfg(context).owner_ids


async def _require_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """True nếu người dùng là owner, bot admin (DB), hoặc admin Telegram của nhóm."""
    msg = update.effective_message
    user = update.effective_user
    if msg is None or user is None:
        return False
    # Owner luôn được phép.
    if user.id in _cfg(context).owner_ids:
        return True
    # Bot admin toàn cục (được thêm bởi /add_admin).
    if await _db(context).is_bot_admin(user.id):
        return True
    # Trong chat riêng chỉ owner/bot_admin mới được; những người khác bị chặn im lặng.
    if msg.chat.type == ChatType.PRIVATE:
        return False
    # Trong nhóm: admin Telegram của nhóm cũng được.
    ids, _, known = await _fetch_admins(msg.chat_id, context)
    if user.id in ids:
        return True
    if not known:
        # Chưa biết ai là admin thì đừng xoá lệnh của người ta - có thể họ
        # đúng là admin. Im lặng bỏ qua, họ gõ lại sau vài giây là được.
        return False
    # Không đủ quyền: xoá lệnh, không phản hồi.
    try:
        await msg.delete()
    except TelegramError:
        pass
    return False


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _require_admin(update, context):
        return
    cfg = _cfg(context)
    db = _db(context)

    targets = await _target_chat_ids(update, context)
    if not targets:
        await _quiet_reply(
            update, context,
            "Chưa đăng ký nhóm nào.\nDùng: <code>/set_group -100XXXXXXXXX</code>",
        )
        return

    # Phần cấu hình chung — giống nhau cho mọi nhóm.
    header = (
        "🛡 <b>Trạng thái chống spam</b>\n"
        f"Hành động: <code>{cfg.action}</code>"
        + (f" ({cfg.mute_seconds}s)" if cfg.action == "mute" else "")
        + "\n"
        f"Chặn forward: <code>{cfg.block_forwards}</code> · link: <code>{cfg.block_links}</code> · "
        f"kênh: <code>{cfg.block_channel_senders}</code> · "
        f"@: <code>{cfg.block_mentions}</code> · "
        f"QR: <code>{cfg.scan_qr and qrscan.AVAILABLE}</code> · "
        f"OCR: <code>{cfg.scan_ocr and ocr.AVAILABLE}</code>"
        + (f" (nhớ {ocr.cache_stats()[0]} ảnh)" if ocr.AVAILABLE else "")
        + "\n"
    )

    # Danh sách dùng chung cho mọi nhóm.
    g_kw = await db.count_keywords(GLOBAL)
    g_fw = await db.count_fwd_whitelist(GLOBAL)
    g_link = len(await db.get_whitelist_own(GLOBAL))
    g_at = await db.count_usernames(GLOBAL)
    header += (
        f"<b>Chung mọi nhóm</b> — từ cấm: <code>{g_kw}</code> · "
        f"acc seeding: <code>{g_fw}</code> · domain: <code>{g_link}</code> · "
        f"@: <code>{g_at}</code>\n"
    )

    blocks: list[str] = []
    for gid in targets:
        try:
            g = await context.bot.get_chat(gid)
            title = html.escape(g.title or str(gid))
        except TelegramError:
            title = str(gid)

        is_admin, can_delete, can_restrict, anon = await _bot_rights(gid, context)
        if not is_admin:
            quyen = "⚠️ bot chưa là admin"
        else:
            thieu = []
            if not can_delete:
                thieu.append("Delete messages")
            if not can_restrict and cfg.action in ("ban", "mute"):
                thieu.append("Ban users")
            quyen = f"⚠️ thiếu: {', '.join(thieu)}" if thieu else "✅ đủ quyền"
            quyen += " · ẩn danh: " + ("✅" if anon else "❌ chưa bật")

        total, bans, last_day = await db.stats(gid)
        kw = await db.count_keywords(gid)
        fw = await db.count_fwd_whitelist(gid)
        bl = await db.count_blacklist(gid)
        svc = await _service_kinds_for(gid, context)
        blocks.append(
            f"\n<b>{title}</b> (<code>{gid}</code>)\n"
            f"  {quyen}\n"
            f"  riêng nhóm — từ cấm: <code>{kw}</code> · seeding: <code>{fw}</code> · "
            f"chặn cứng: <code>{bl}</code>\n"
            f"  xoá tin dịch vụ: <code>{', '.join(sorted(svc)) or 'tắt'}</code>\n"
            f"  đã xử lý: <b>{total}</b> (ban: {bans}, 24h: {last_day})"
        )

    await _quiet_reply(update, context, header + "".join(blocks))


async def cmd_check(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Chấm điểm thử một tin nhắn (reply vào tin đó) mà không xử lý."""
    if not await _require_admin(update, context):
        return
    target = update.effective_message.reply_to_message
    if target is None:
        await _quiet_reply(update, context, "Hãy reply vào tin nhắn cần kiểm tra.")
        return
    cfg = _cfg(context)
    db = _db(context)
    uid = target.from_user.id if target.from_user else 0
    sender_id = target.sender_chat.id if target.sender_chat else uid
    offences = await db.count_offences(target.chat_id, uid) if uid else 0
    is_bl = await db.in_blacklist(target.chat_id, sender_id) if sender_id else False
    is_fwd = await db.in_fwd_whitelist(target.chat_id, uid) if uid else False
    has_qr, qr_payloads, ocr_text, _vt_anh = await _scan_image(target, context)
    facts = _extract_facts(target, False, offences, has_qr, qr_payloads, ocr_text=ocr_text)
    verdict = analyse(facts, cfg)
    verdict_text = "SPAM" if verdict.is_spam else "sạch"
    reasons = html.escape("; ".join(verdict.reasons) or "không có dấu hiệu nào")
    # Nói rõ vì sao ảnh không bị bắt, thay vì chỉ báo "sạch" khó hiểu.
    co_anh = bool(target.photo or target.sticker or (
        target.document and (target.document.mime_type or "").startswith("image/")
    ))
    qr_note = ""
    if has_qr and qr_payloads:
        decoded = html.escape(" | ".join(qr_payloads)[:200])
        qr_note = f"\nQR: <code>{decoded}</code>"
    elif co_anh:
        if not cfg.scan_qr:
            qr_note = "\n⚠️ <b>Quét QR đang TẮT</b> (SCAN_QR=false) — ảnh không được kiểm tra."
        elif not qrscan.AVAILABLE:
            qr_note = (
                "\n⚠️ <b>Quét QR KHÔNG chạy được</b> — thiếu OpenCV: "
                f"<code>{html.escape(str(qrscan.UNAVAILABLE_REASON or 'không rõ'))}</code>\n"
                "Cài lại: <code>pip install opencv-python-headless</code>"
            )
        else:
            qr_note = "\nQR: không tìm thấy mã QR nào trong ảnh."

    if co_anh:
        if ocr_text:
            qr_note += f"\nOCR đọc được: <code>{html.escape(ocr_text[:250])}</code>"
        elif not cfg.scan_ocr:
            qr_note += "\n⚠️ <b>OCR đang TẮT</b> (SCAN_OCR=false) — chữ trong ảnh không được soi."
        elif not ocr.AVAILABLE:
            qr_note += (
                "\n⚠️ <b>OCR KHÔNG chạy được</b>: "
                f"<code>{html.escape(str(ocr.UNAVAILABLE_REASON or 'không rõ'))}</code>\n"
                "Cài: <code>apt install tesseract-ocr tesseract-ocr-vie</code>"
            )
        else:
            qr_note += "\nOCR: không đọc được chữ nào trong ảnh."
    # Từ cấm cũng phải được phản ánh, nếu không /check sẽ báo "sạch" cho tin sẽ bị ban.
    kw_list = await db.get_keywords_effective(target.chat_id)
    combined = " ".join(filter(None, [target.text, target.caption, *qr_payloads, ocr_text]))
    # Dùng chung hàm với scan() để /check luôn cho cùng kết quả với lúc chạy thật.
    khop_kw = _khop_tu_cam([(k, *_dang_tu_cam(k)) for k in kw_list], combined)
    matched_kw, kw_bo_qua = ngucanh.loc(combined, khop_kw)

    list_note = ""
    if kw_bo_qua:
        # Cho admin thấy bot ĐÃ thấy từ cấm nhưng cố tình bỏ qua, và vì sao.
        # Không hiện thì admin tưởng bot mù, rồi lại thêm luật thừa.
        list_note += (
            "\nℹ️ Có từ cấm nhưng <b>bỏ qua theo ngữ cảnh</b>: "
            + html.escape("; ".join(kw_bo_qua[:3]))
        )
    if matched_kw:
        hits = html.escape(", ".join(sorted(matched_kw)[:5]))
        list_note = f"\n⛔ <b>Chứa từ cấm</b>: <code>{hits}</code> — sẽ bị ban ngay"
        verdict_text = "SPAM (từ cấm)"
    elif is_bl:
        list_note = "\n⛔ <b>Đang trong danh sách chặn cứng</b> — sẽ bị xử lý bất kể nội dung"
        verdict_text = "SPAM (chặn cứng)"
    elif is_fwd:
        list_note = "\n✅ <b>Được phép chuyển tiếp</b> — forward sẽ không bị chặn"
    await _quiet_reply(
        update,
        context,
        f"Kết quả: <b>{verdict_text}</b>\n{reasons}{qr_note}{list_note}",
    )


async def cmd_allow_content(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Tha một nội dung khỏi luật "nhiều tài khoản cùng đăng" (reply).

    Cần khi nhóm có bài đăng lặp lại hợp lệ mà nhiều người cùng chép: nội quy,
    thông báo định kỳ, mẫu đăng ký sự kiện. Tha rồi thì bao nhiêu người đăng
    lại cũng không sao; các luật khác vẫn soi bình thường.
    """
    if not await _require_admin(update, context):
        return
    msg = update.effective_message
    goc = msg.reply_to_message
    if goc is None:
        await _quiet_reply(
            update, context,
            "Hãy reply vào tin nhắn cần tha.\n"
            "Bot sẽ nhớ <b>nội dung</b> đó, không phải người gửi.",
        )
        return

    chu = " ".join(filter(None, [goc.text, goc.caption]))
    vt, loai, nhan = vantay.van_tay(chu), "t", f"<i>{html.escape(chu[:80])}</i>"
    if vt is None and (goc.photo or goc.sticker):
        # Reply vào một tấm ảnh thì tha chính tấm ảnh đó.
        _, _, _, vt = await _scan_image(goc, context)
        loai, nhan = "a", "🖼 tấm ảnh này"
    if vt is None:
        await _quiet_reply(
            update, context,
            f"Tin này quá ngắn (dưới {vantay.TOI_THIEU} ký tự), hoặc là ảnh quá "
            "phẳng để lấy vân tay — nên vốn đã không bị luật chiến dịch đụng tới.",
        )
        return

    # Bài này có thể đã được gộp vào một vân tay có sẵn (vì gần giống bài cũ).
    # Phải tha đúng vân tay ĐANG DÙNG, nếu không tha xong vẫn bị chặn.
    db = _db(context)
    vt = await db.tim_van_tay(vt, loai) or vt
    await db.tha_noi_dung(vt, loai)
    await _quiet_reply(
        update, context,
        f"✅ Đã tha nội dung này — nhiều người cùng đăng cũng không bị chặn.\n{nhan}",
    )


async def cmd_campaigns(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Liệt kê các chiến dịch rải bot đã nhận ra."""
    if not await _require_admin(update, context):
        return
    db = _db(context)
    cds = await db.cac_chien_dich(_cfg(context).raid_users, 10)
    if not cds:
        await _quiet_reply(update, context, "Chưa phát hiện chiến dịch rải nào.")
        return
    dong = [
        f"<b>{n}</b> acc · {g} nhóm — "
        + (f"<i>{html.escape(mau[:60])}</i>" if loai == "t" else "🖼 một tấm ảnh")
        for n, g, mau, loai in cds
    ]
    await _quiet_reply(
        update, context,
        "📡 <b>Chiến dịch rải đã nhận ra</b>\n" + "\n".join(dong),
    )


async def cmd_learned(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Bot đã học được gì từ những lần bạn gỡ ban.

    `/learned reset` xoá sạch bộ đếm, `/learned reset <tên luật>` xoá một luật.
    """
    if not await _require_admin(update, context):
        return
    db, cfg = _db(context), _cfg(context)

    if context.args and context.args[0].lower() in ("reset", "xoa", "xoá"):
        ten = " ".join(context.args[1:]).strip() or None
        n = await db.xoa_phan_hoi(ten)
        await _quiet_reply(update, context, f"Đã xoá {n} mục ghi nhớ.")
        return

    ph = await db.cac_phan_hoi(15)
    if not ph:
        await _quiet_reply(
            update, context,
            "Chưa học được gì — bạn chưa gỡ lượt ban nào.\n"
            "Mỗi lần <code>/undo</code> là một phiếu “luật này bắt sai”.",
        )
        return

    dong = []
    for luat, so_lan, _khi, vi_du in ph:
        ct = tuhoc.CONG_TAC_CUA_LUAT.get(luat)
        con = max(0, cfg.tu_hoc_nguong - so_lan)
        if not ct:
            ghi = "— luật này bot không tự tắt được"
        elif con:
            ghi = f"— còn {con} lần nữa thì tự tắt <code>{ct}</code>"
        else:
            ghi = f"— đã đủ ngưỡng, <code>{ct}</code> sẽ tắt ở lần gỡ tới"
        dong.append(f"• <b>{html.escape(luat)}</b>: gỡ {so_lan} lần {ghi}")
        if vi_du:
            dong.append(f"   <i>{html.escape(vi_du[:60])}</i>")

    await _quiet_reply(
        update, context,
        f"🧠 <b>Bot học từ {len(ph)} luật bạn từng gỡ</b>"
        f" (ngưỡng tự tắt: {cfg.tu_hoc_nguong})\n" + "\n".join(dong),
    )


async def cmd_who(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/who <id|@user|reply> — acc này đang được bot đối xử ra sao, ở đâu.

    Trước đây không có cách nào hỏi "acc X có được miễn ở nhóm Y không" - /check
    chấm TIN chứ không chấm NGƯỜI. Muốn biết vì sao acc seeding vẫn bị ban thì
    phải mở database. Giờ một lệnh trả lời hết.
    """
    if not await _require_admin(update, context):
        return
    ids, hong = await _parse_ids(update, context)
    if not ids:
        await _quiet_reply(update, context,
                           "Dùng: <code>/who 123456789</code>, <code>/who @nick</code>, "
                           "hoặc reply vào tin của người đó." + _bao_hong(hong))
        return
    db, cfg = _db(context), _cfg(context)
    nhom = await _managed_groups(context)
    bot_admins = await _bot_admin_ids(context)
    seed_g = set(await db.get_fwd_whitelist(GLOBAL))
    block_g = set(await db.get_blacklist(GLOBAL))
    ten_st = {u: (t, tag) for u, t, tag, _ in await db.get_starters()}
    ra = []
    for uid in ids[:5]:
        seed_nhom = [g for g in nhom if uid in await db.get_fwd_whitelist(g)]
        trusted = [g for g in nhom if await db.is_trusted(g, uid)]
        admin_o = [g for g in nhom if uid in await _admin_ids(g, context)]
        ban = [(c, t) for c, u, t in await db.ban_cua(uid)]
        t, tag = ten_st.get(uid, ("", ""))
        dong = [f"👤 <b>{html.escape(t) if t else uid}</b>"
                + (f" @{tag}" if tag else "") + f" (<code>{uid}</code>)"]
        if uid in cfg.owner_ids: dong.append("• 👑 owner — miễn mọi luật")
        if uid in bot_admins: dong.append("• 🛡 bot admin — miễn mọi luật")
        if uid in seed_g: dong.append("• ✅ seeding <b>mọi nhóm</b> — miễn mọi luật")
        elif seed_nhom: dong.append(f"• ✅ seeding ở {len(seed_nhom)}/{len(nhom)} nhóm — "
                                    "<b>các nhóm khác vẫn quét</b>. Muốn mọi nhóm: nhắn riêng bot /add_user")
        if trusted: dong.append(f"• 🤝 trusted ở {len(trusted)}/{len(nhom)} nhóm")
        if admin_o: dong.append(f"• 👮 admin ở {len(admin_o)} nhóm")
        if uid in block_g: dong.append("• ⛔ <b>chặn cứng</b> mọi nhóm")
        if not (uid in cfg.owner_ids or uid in bot_admins or uid in seed_g or seed_nhom or trusted):
            dong.append("• ▫️ người thường — mọi luật áp dụng")
        dong.append("• đã bấm Start với bot" if uid in ten_st else "• chưa bấm Start với bot")
        if ban:
            khi = datetime.fromtimestamp(max(t for _, t in ban)).strftime("%H:%M %d/%m")
            dong.append(f"• 🔨 đang có <b>{len(ban)}</b> lượt ban trong lịch sử, gần nhất {khi}"
                        f" — gỡ hết: <code>/unban {uid}</code>")
        else:
            dong.append("• không có lượt ban nào")
        ra.append("\n".join(dong))
    await _quiet_reply(update, context, "\n\n".join(ra) + _bao_hong(hong))


async def cmd_trust(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Đánh dấu một người là tin cậy (bot bỏ qua hoàn toàn).

    Trong nhóm: reply vào tin nhắn của người đó.
    Trong chat riêng: /trust <user_id>
    """
    if not await _require_admin(update, context):
        return
    msg = update.effective_message
    targets = await _target_chat_ids(update, context)
    if not targets:
        await _quiet_reply(update, context, "Chưa đăng ký nhóm nào. Dùng /set_group")
        return

    uid: int | None = None
    if context.args:
        try:
            uid = int(context.args[0])
        except ValueError:
            pass
    if uid is None and msg.reply_to_message and msg.reply_to_message.from_user:
        uid = msg.reply_to_message.from_user.id

    if uid is None:
        await _quiet_reply(
            update, context,
            "Hãy reply vào tin nhắn của người cần tin cậy,\n"
            "hoặc dùng: <code>/trust &lt;user_id&gt;</code>",
        )
        return
    db = _db(context)
    for gid in targets:
        await db.set_trusted(gid, uid, True)
        await db.clear_offences(gid, uid)
    where = "nhóm này" if len(targets) == 1 else f"{len(targets)} nhóm"
    await _quiet_reply(
        update, context, f"Đã tin cậy <code>{uid}</code> ở {where} và xoá lịch sử vi phạm."
    )


async def cmd_unban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/unban <user_id> hoặc reply vào tin của người đó."""
    if not await _require_admin(update, context):
        return
    msg = update.effective_message
    targets = await _target_chat_ids(update, context)
    if not targets:
        await _quiet_reply(update, context, "Chưa đăng ký nhóm nào. Dùng /set_group")
        return
    uid: int | None = None
    if context.args:
        try:
            uid = int(context.args[0])
        except ValueError:
            uid = None
    elif msg.reply_to_message and msg.reply_to_message.from_user:
        uid = msg.reply_to_message.from_user.id
    if uid is None:
        await _quiet_reply(update, context, "Dùng: <code>/unban &lt;user_id&gt;</code> hoặc reply.")
        return

    db = _db(context)
    ok, failed = 0, 0
    for gid in targets:
        try:
            await context.bot.unban_chat_member(gid, uid, only_if_banned=True)
            await db.clear_offences(gid, uid)
            ok += 1
        except TelegramError:
            failed += 1
    tail = f" ({failed} nhóm không gỡ được)" if failed else ""
    await _quiet_reply(update, context, f"Đã gỡ chặn <code>{uid}</code> ở {ok} nhóm{tail}.")


async def cmd_ban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/ban <id | @user | reply> — xoá ngay một người khỏi MỌI nhóm, ghi manual logs.

    Dùng khi bot chưa xoá kịp: spam lọt luật, hoặc admin đã xoá tay ở một nhóm
    mà bot chưa lan sang nhóm khác (công tắc tắt, đang tạm ngưng...). Gõ trong
    nhóm kèm reply thì xoá luôn tin được reply.
    """
    if not await _require_admin(update, context):
        return
    msg = update.effective_message
    if not await _managed_groups(context):
        await _quiet_reply(update, context, "Chưa đăng ký nhóm nào. Dùng /set_group")
        return
    ids, hong = await _parse_ids(update, context)
    # ID âm là kênh/nhóm; tài khoản hệ thống (Channel_Bot của tin kênh, admin
    # ẩn danh) thì không phải người thật - ban vào đó là ban nhầm cả loạt.
    khong_hop = [i for i in ids if i <= 0 or i in log_channels.SYSTEM_ACCOUNTS]
    ids = [i for i in ids if i not in khong_hop]
    loi_them = ""
    if khong_hop:
        loi_them += (
            "\n\n⚠️ Bỏ qua kênh / tài khoản hệ thống: "
            + ", ".join(f"<code>{i}</code>" for i in khong_hop)
            + ". Chặn kênh thì dùng <code>/block_user</code>."
        )
    if hong:
        loi_them += (
            f"\n\n⚠️ Không tra được: {', '.join(f'<code>{html.escape(h)}</code>' for h in hong)}"
            "\nTelegram không cho bot tra @username của người thường. Reply vào tin "
            "của họ rồi gõ <code>/ban</code>, hoặc dùng ID."
        )
    if not ids:
        await _quiet_reply(
            update, context,
            "Dùng: <code>/ban 123456789</code>, <code>/ban @nick</code>, hoặc reply vào "
            "tin của người đó rồi gõ <code>/ban</code>.\n"
            "Người đó bị xoá khỏi <b>mọi nhóm</b> bot đang quản lý." + loi_them,
        )
        return

    trong_nhom = msg.chat.type != ChatType.PRIVATE
    goc = msg.reply_to_message
    ten_cua: dict[int, tuple[str, str]] = {}
    if goc is not None and goc.from_user is not None:
        ten_cua[goc.from_user.id] = (goc.from_user.full_name or "", goc.from_user.username or "")
        if trong_nhom and goc.from_user.id in ids:
            with contextlib.suppress(TelegramError):
                await goc.delete()

    admin = update.effective_user
    dong: list[str] = []
    for uid in ids:
        ten, at = ten_cua.get(uid, ("", ""))
        xong, mien, loi = await _xu_ly_xoa_tay(
            context, chat_id=msg.chat_id if trong_nhom else 0,
            chat_title=(msg.chat.title or "") if trong_nhom else "",
            uid=uid, name=ten, username=at,
            admin_id=admin.id if admin else 0,
            admin_name=(admin.full_name or "") if admin else "",
            how="command",
        )
        ai = f"<b>{html.escape(ten)}</b> (<code>{uid}</code>)" if ten else f"<code>{uid}</code>"
        phu = []
        if mien:
            phu.append(f"miễn {len(mien)} nhóm")
        if loi:
            phu.append(f"không xoá được ở {len(loi)} nhóm")
        dong.append(
            f"🔨 {ai}: đã xoá ở <b>{len(xong)}</b> nhóm"
            + (f" ({', '.join(phu)})" if phu else "")
        )
        for gid, e in loi[:5]:
            dong.append(
                f"   ✗ <code>{gid}</code>: {html.escape(log_channels.ban_error_hint(e))}"
            )
    await _quiet_reply(
        update, context,
        "\n".join(dong) + "\n<i>Đã ghi vào manual logs. Gỡ: /unban &lt;id&gt;</i>" + loi_them,
    )


async def cmd_manual_bans(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/manual_bans — admin đã tự tay xoá những ai (cả bằng Telegram lẫn /ban)."""
    if not await _require_admin(update, context):
        return
    rows = await _db(context).recent_manual_bans(15)
    if not rows:
        await _quiet_reply(update, context, "Chưa có lượt admin xoá tay nào.")
        return
    ra = ["👮 <b>Admin xoá tay gần đây</b>\n"]
    for ts, chat_id, chat_title, uid, name, admin_id, admin_name, how, so_nhom in rows:
        khi = datetime.fromtimestamp(ts).strftime("%H:%M %d/%m")
        ai = html.escape(name) if name else "?"
        noi = html.escape(chat_title) if chat_title else (
            f"<code>{chat_id}</code>" if chat_id else "chat riêng"
        )
        boi = "admin ẩn danh" if admin_id == log_channels.ANONYMOUS_ADMIN else (
            html.escape(admin_name) if admin_name else f"<code>{admin_id}</code>"
        )
        ra.append(
            f"• {khi} — {ai} (<code>{uid}</code>)\n"
            f"   {log_channels.HOW.get(how, how)} · {noi} · bởi {boi} · "
            f"xoá ở {so_nhom} nhóm"
        )
    ra.append("\nGỡ một người ở mọi nhóm: <code>/unban &lt;user_id&gt;</code> (nhắn riêng bot)")
    await _quiet_reply(update, context, "\n".join(ra))


async def _parse_ids(
    update: Update, context: ContextTypes.DEFAULT_TYPE, kenh: bool = False
) -> tuple[list[int], list[str]]:
    """Đọc danh sách ID từ lệnh. Trả về (ID lấy được, những phần không hiểu).

    Nhận bốn cách, trộn lẫn thoải mái:
        /add_user 111, 222            - ID trực tiếp
        /add_user @acc1, @acc2        - theo @username, bot tự tra ra ID
        /add_user            (reply)  - lấy từ tin nhắn được reply
        /add_user            (forward)- lấy từ người gốc của tin chuyển tiếp

    Cách @username đỡ hẳn việc bắt từng acc bấm Start rồi gõ /id rồi copy.
    """
    raw = " ".join(context.args or []).replace(",", " ").replace(";", " ")
    ra: list[int] = []
    hong: list[str] = []

    for phan in raw.split():
        if phan.lstrip("@").lstrip("-").isdigit():
            so = int(phan.lstrip("@"))
            if so not in ra:
                ra.append(so)
            continue
        # Không phải số -> coi là @username. Tra CỤC BỘ trước: ai đã bấm Start
        # với bot đều có username trong bảng starters. Bot API getChat chỉ tra
        # được @ của kênh/nhóm/bot, KHÔNG tra được người thường - trước đây
        # /add_user @nick_seeding luôn thất bại và báo sai là "viết sai tên".
        ten = phan.lstrip("@")
        uid_cuc_bo = await _db(context).tim_uid_theo_username(ten)
        if uid_cuc_bo:
            ra.append(uid_cuc_bo)
            continue
        try:
            chat = await context.bot.get_chat(f"@{ten}")
            if chat.id not in ra:
                ra.append(chat.id)
        except TelegramError:
            hong.append(phan)

    if ra or hong:
        return ra, hong

    target = update.effective_message.reply_to_message
    if target:
        if kenh and target.sender_chat:
            return [target.sender_chat.id], []
        if target.from_user:
            return [target.from_user.id], []
        # Tin được reply lại là tin chuyển tiếp: lấy người gốc.
        goc = getattr(target, "forward_origin", None)
        nguoi = getattr(goc, "sender_user", None) if goc else None
        if nguoi:
            return [nguoi.id], []
    return [], []


def _danh_sach(ids: list[int]) -> str:
    return "\n".join(f"• <code>{i}</code>" for i in ids)


def _bao_hong(hong: list[str]) -> str:
    """Phần đuôi liệt kê những @username tra không ra."""
    if not hong:
        return ""
    return (
        f"\n\n⚠️ Không tra được: {', '.join(f'<code>{html.escape(h)}</code>' for h in hong)}\n"
        "Telegram không cho bot tra @username của người thường. Ba cách chắc ăn:\n"
        "• bảo acc đó bấm <b>Start</b> với bot rồi gõ lại lệnh này\n"
        "• reply vào một tin của họ rồi gõ <code>/add_user</code>\n"
        "• chuyển tiếp tin của họ cho bot (chat riêng), bấm nút ➕"
    )


# ---------------------------------------------------------------------------
# Chặn cứng người/kênh — /block_user /unblock_user /list_blocked
# ---------------------------------------------------------------------------


async def cmd_blockuser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/block_user [id|reply] — chặn cứng người/kênh, ban bất kể điểm số."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    ids, hong = await _parse_ids(update, context, kenh=True)
    if not ids:
        await _quiet_reply(
            update, context,
            "Reply vào tin của người/kênh đó, hoặc:\n"
            "<code>/block_user 111, 222</code>\n\n"
            "Nhắn riêng bot → chặn ở <b>mọi nhóm</b>.",
        )
        return
    db = _db(context)
    for eid in ids:
        await db.add_blacklist(scope, eid)
    await _quiet_reply(
        update, context,
        f"⛔ Chặn cứng <b>{len(ids)}</b> người/kênh ở {_scope_label(scope)}:\n{_danh_sach(ids)}\n"
        "Mọi tin nhắn của họ sẽ bị xoá và ban ngay.",
    )


async def cmd_unblockuser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/unblock_user [id|reply] — bỏ chặn cứng."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    ids, hong = await _parse_ids(update, context, kenh=True)
    if not ids:
        await _quiet_reply(update, context, "Dùng: <code>/unblock_user 111, 222</code> hoặc reply.")
        return
    db = _db(context)
    bo = [e for e in ids if await db.remove_blacklist(scope, e)]
    await _quiet_reply(
        update, context,
        f"Đã bỏ chặn <b>{len(bo)}</b> ở {_scope_label(scope)}:\n{_danh_sach(bo)}" if bo
        else f"Không có ai trong danh sách chặn của {_scope_label(scope)}.",
    )


async def cmd_blocked(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/list_blocked — danh sách bị chặn cứng (chung + riêng nhóm)."""
    if not await _require_admin(update, context):
        return
    db = _db(context)
    shared = await db.get_blacklist(GLOBAL)
    block = f"<b>Chặn ở mọi nhóm</b> ({len(shared)}):\n" + (
        "\n".join(f"• <code>{e}</code>" for e in sorted(shared)) or "  (trống)"
    )
    msg = update.effective_message
    if msg.chat.type != ChatType.PRIVATE:
        own = await db.get_blacklist(msg.chat_id)
        block += f"\n\n<b>Riêng nhóm này</b> ({len(own)}):\n" + (
            "\n".join(f"• <code>{e}</code>" for e in sorted(own)) or "  (trống)"
        )
    await _quiet_reply(update, context, block)



async def cmd_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Xem chat_id và user_id. Ai cũng dùng được.

    Trong nhóm thì cả lệnh lẫn phản hồi tự xoá sau 20 giây; nhắn riêng cho bot
    thì phản hồi được giữ lại để copy.
    """
    msg = update.effective_message
    user = update.effective_user
    uid = user.id if user else "?"
    if msg.chat.type == ChatType.PRIVATE:
        await _quiet_reply(update, context, f"ID của bạn: <code>{uid}</code>")
        return
    await _quiet_reply(
        update,
        context,
        f"chat_id: <code>{msg.chat_id}</code>\nuser_id: <code>{uid}</code>",
    )


# ---------------------------------------------------------------------------
# Acc seeding (forward whitelist) — /add_user /delete_user /list_users
# ---------------------------------------------------------------------------


def _scope_label(scope: int) -> str:
    return "mọi nhóm" if scope == GLOBAL else f"nhóm <code>{scope}</code>"


async def cmd_adduser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/add_user [user_id|reply] — thêm acc seeding được phép chuyển tiếp."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    ids, hong = await _parse_ids(update, context)
    if not ids:
        await _quiet_reply(
            update, context,
            "Ba cách, chọn cách nào cũng được:\n\n"
            "<b>1.</b> <code>/add_user @acc1, @acc2</code>  ← nhanh nhất\n"
            "<b>2.</b> Reply vào tin của acc đó rồi gõ <code>/add_user</code>\n"
            "<b>3.</b> Chuyển tiếp tin của acc đó cho bot (chat riêng)\n\n"
            "Có sẵn ID thì: <code>/add_user 111, 222</code>"
            + _bao_hong(hong),
        )
        return
    db = _db(context)
    for uid in ids:
        await db.add_fwd_whitelist(scope, uid)
    await control.danh_dau_doi(db)
    _invalidate_rules(context)
    # Bài họ đã đăng trước đó không còn là "chiến dịch" nữa.
    da_tha = await db.tha_noi_dung_cua(set(ids))
    await _quiet_reply(
        update, context,
        f"✅ Thêm <b>{len(ids)}</b> acc seeding ở {_scope_label(scope)}:\n{_danh_sach(ids)}"
        + (f"\n<i>Đã tha {da_tha} nội dung họ từng đăng.</i>" if da_tha else "")
        + _bao_hong(hong),
    )


async def cmd_deluser(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/delete_user [user_id|reply] — xoá acc seeding."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    ids, hong = await _parse_ids(update, context)
    if not ids:
        await _quiet_reply(update, context, "Dùng: <code>/delete_user 111, 222</code> hoặc reply.")
        return
    db = _db(context)
    bo = [u for u in ids if await db.remove_fwd_whitelist(scope, u)]
    await _quiet_reply(
        update, context,
        f"Đã xoá <b>{len(bo)}</b> acc khỏi {_scope_label(scope)}:\n{_danh_sach(bo)}" if bo
        else f"Không có acc nào trong danh sách của {_scope_label(scope)}.",
    )


async def cmd_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/list_users — danh sách acc seeding (chung + riêng nhóm)."""
    if not await _require_admin(update, context):
        return
    db = _db(context)
    shared = await db.get_fwd_whitelist(GLOBAL)
    block = f"<b>Chung mọi nhóm</b> ({len(shared)}):\n" + (
        "\n".join(f"• <code>{u}</code>" for u in sorted(shared)) or "  (trống)"
    )
    msg = update.effective_message
    if msg.chat.type != ChatType.PRIVATE:
        own = await db.get_fwd_whitelist(msg.chat_id)
        block += f"\n\n<b>Riêng nhóm này</b> ({len(own)}):\n" + (
            "\n".join(f"• <code>{u}</code>" for u in sorted(own)) or "  (trống)"
        )
    await _quiet_reply(update, context, block)


# ---------------------------------------------------------------------------
# Bot admin — /add_admin /delete_admin /list_admins  (chỉ owner mới thêm/xoá được)
# ---------------------------------------------------------------------------


async def cmd_addadm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/add_admin [user_id|reply] — thêm bot admin (chỉ owner)."""
    if not _require_owner(update, context):
        try:
            await update.effective_message.delete()
        except TelegramError:
            pass
        return
    ids, hong = await _parse_ids(update, context)
    if not ids:
        await _quiet_reply(
            update, context,
            "Reply vào tin nhắn của người đó, hoặc:\n"
            "<code>/add_admin 111, 222</code>\n"
            "Người đó gõ /id để lấy ID của mình.",
        )
        return

    db = _db(context)
    cfg = _cfg(context)
    them: list[str] = []
    bo_qua: list[str] = []
    chua_start: list[int] = []

    for uid in ids:
        if uid in cfg.owner_ids:
            bo_qua.append(f"<code>{uid}</code> đã là owner")
            continue

        # Không nhận tài khoản bot: bot không nhắn riêng cho bot khác được,
        # nên chúng không thể dùng bảng điều khiển.
        ten = f"<code>{uid}</code>"
        try:
            info = await context.bot.get_chat(uid)
            if getattr(info, "is_bot", False) or info.type != ChatType.PRIVATE:
                bo_qua.append(f"<code>{uid}</code> không phải nick người")
                continue
            ho_ten = html.escape(info.full_name or info.first_name or str(uid))
            ten = f"<b>{ho_ten}</b> (<code>{uid}</code>)"
        except TelegramError:
            pass  # Chưa từng chat với bot — vẫn thêm được, chỉ không hiện tên.

        await db.add_bot_admin(uid)
        if not await _apply_admin_menu(context.bot, uid, is_owner=False):
            chua_start.append(uid)
        them.append(ten)

    _invalidate_rules(context)
    phan: list[str] = []
    if them:
        phan.append(f"✅ Đã thêm <b>{len(them)}</b> bot admin:\n" + "\n".join(f"• {t}" for t in them))
    if bo_qua:
        phan.append("Bỏ qua:\n" + "\n".join(f"• {t}" for t in bo_qua))
    if chua_start:
        phan.append(
            "⚠️ Chưa bấm Start với bot nên chưa thấy menu: "
            + ", ".join(f"<code>{u}</code>" for u in chua_start)
            + "\nBảo họ mở chat riêng bấm Start — lệnh vẫn gõ tay được ngay."
        )
    await _quiet_reply(update, context, "\n\n".join(phan) or "Không thêm được ai.")


async def cmd_deladm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/delete_admin [user_id|reply] — xoá bot admin (chỉ owner)."""
    if not _require_owner(update, context):
        try:
            await update.effective_message.delete()
        except TelegramError:
            pass
        return
    ids, hong = await _parse_ids(update, context)
    if not ids:
        await _quiet_reply(update, context, "Dùng: <code>/delete_admin 111, 222</code> hoặc reply.")
        return
    db = _db(context)
    bo: list[int] = []
    for uid in ids:
        if await db.remove_bot_admin(uid):
            await _clear_admin_menu(context.bot, uid)
            bo.append(uid)
    _invalidate_rules(context)
    await _quiet_reply(
        update, context,
        f"Đã xoá <b>{len(bo)}</b> bot admin:\n{_danh_sach(bo)}" if bo
        else "Không ai trong số đó là bot admin.",
    )


async def cmd_admins(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/list_admins — danh sách bot admin."""
    if not await _require_admin(update, context):
        return
    ids = await _db(context).get_bot_admins()
    owner_list = ", ".join(f"<code>{o}</code>" for o in sorted(_cfg(context).owner_ids))
    if not ids:
        adm_text = "Bot admin: <b>trống</b>"
    else:
        rows = []
        for uid in ids:
            try:
                info = await context.bot.get_chat(uid)
                ten = html.escape(info.full_name or info.first_name or "?")
                tag = f" @{info.username}" if info.username else ""
                rows.append(f"• {ten}{tag} — <code>{uid}</code>")
            except TelegramError:
                rows.append(f"• <code>{uid}</code> — <i>chưa bấm Start với bot</i>")
        adm_text = f"Bot admin ({len(ids)} người):\n" + "\n".join(rows)
    await _quiet_reply(update, context, f"Owner: {owner_list or 'chưa đặt'}\n{adm_text}")


# ---------------------------------------------------------------------------
# Keyword blacklist — /add_word /delete_word /list_words
# ---------------------------------------------------------------------------


async def cmd_addblacklist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/add_word <cụm từ>[, <cụm từ>...] — thêm từ ban ngay khi gửi.

    Nhắn riêng bot → áp dụng mọi nhóm. Gõ trong nhóm → chỉ nhóm đó.
    Nhiều cụm một lúc: ngăn cách bằng dấu phẩy.
    """
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    if not context.args:
        await _quiet_reply(
            update, context,
            "Dùng: <code>/add_word lừa đảo</code>\n"
            "Nhiều cụm: <code>/add_word lừa đảo, scam, tuyển ctv</code>\n\n"
            "Nhắn riêng bot → cấm ở <b>mọi nhóm</b>.\n"
            "Gõ trong nhóm → chỉ cấm ở nhóm đó.",
        )
        return
    phrases = [p.strip() for p in " ".join(context.args).split(",") if p.strip()]
    if not phrases:
        await _quiet_reply(update, context, "Không có cụm từ nào hợp lệ.")
        return
    db = _db(context)
    for p in phrases:
        await db.add_keyword(scope, p)
    listed = "\n".join(f"• <code>{html.escape(p)}</code>" for p in phrases)
    await _quiet_reply(
        update, context,
        f"⛔ Đã cấm {len(phrases)} cụm ở {_scope_label(scope)}:\n{listed}\n\n"
        "Ai gửi tin chứa các cụm này sẽ bị xoá tin và ban ngay.",
    )


async def cmd_delblacklist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/delete_word <cụm từ>[, <cụm từ>...] — xoá từ khỏi danh sách cấm."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    if not context.args:
        await _quiet_reply(update, context, "Dùng: <code>/delete_word &lt;cụm từ&gt;</code>")
        return
    phrases = [p.strip() for p in " ".join(context.args).split(",") if p.strip()]
    db = _db(context)
    removed = [p for p in phrases if await db.remove_keyword(scope, p)]
    missing = [p for p in phrases if p not in removed]
    parts = []
    if removed:
        parts.append(
            f"Đã xoá khỏi {_scope_label(scope)}:\n"
            + "\n".join(f"• <code>{html.escape(p)}</code>" for p in removed)
        )
    if missing:
        parts.append(
            "Không tìm thấy:\n"
            + "\n".join(f"• <code>{html.escape(p)}</code>" for p in missing)
        )
    await _quiet_reply(update, context, "\n\n".join(parts))


async def cmd_preset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/preset [tên...] — nạp bộ từ cấm dựng sẵn."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    db = _db(context)
    args = [a.lower().strip(",") for a in (context.args or [])]

    if not args:
        rows = []
        for key, (label, phrases) in presets.PRESETS.items():
            rows.append(f"• <code>{key}</code> — {label} ({len(phrases)} cụm)")
        await _quiet_reply(
            update, context,
            "<b>Bộ từ cấm dựng sẵn</b>\n" + "\n".join(rows) + "\n\n"
            "<code>/preset all</code> — nạp bộ khuyến nghị\n"
            "<code>/preset cobac dautu</code> — nạp bộ chọn\n"
            "<code>/preset xem cobac</code> — xem nội dung trước khi nạp\n\n"
            "Đã bỏ dấu tự động: thêm <i>lừa đảo</i> là bắt luôn <i>lua dao, LỪA ĐẢO</i>.",
        )
        return

    # Xem trước nội dung một bộ.
    if args[0] in ("xem", "show", "list"):
        if len(args) < 2 or args[1] not in presets.PRESETS:
            await _quiet_reply(update, context, "Dùng: <code>/preset xem cobac</code>")
            return
        label, phrases = presets.PRESETS[args[1]]
        listed = "\n".join(f"• <code>{html.escape(p)}</code>" for p in phrases)
        await _quiet_reply(update, context, f"<b>{label}</b> ({len(phrases)} cụm)\n{listed}")
        return

    if args[0] in ("all", "tatca", "khuyennghi"):
        names = list(presets.DEFAULT_SET)
    else:
        names = [a for a in args if a in presets.PRESETS]
        unknown = [a for a in args if a not in presets.PRESETS]
        if unknown:
            await _quiet_reply(
                update, context,
                f"Không có bộ: <code>{html.escape(', '.join(unknown))}</code>\n"
                f"Gõ <code>/preset</code> để xem danh sách.",
            )
            return
    if not names:
        await _quiet_reply(update, context, "Chưa chọn bộ nào. Gõ <code>/preset</code> để xem.")
        return

    phrases = presets.all_phrases(names)
    existing = set(await db.get_keywords(scope))
    added = [p for p in phrases if p not in existing]
    for p in added:
        await db.add_keyword(scope, p)

    labels = ", ".join(presets.PRESETS[n][0] for n in names)
    canh_bao = ""
    if "tocao" in names:
        canh_bao = (
            "\n\n⚠️ <b>Bộ 'tocao' đã được nạp.</b> Đây là từ người dùng nói khi "
            "cảnh báo nhau về lừa đảo. Từ giờ ai nhắn <i>\"cái này lừa đảo đấy\"</i> "
            "sẽ bị ban ngay, kể cả khi họ đang nói đúng và giúp nhóm.\n"
            "Gỡ bằng: <code>/delete_preset tocao</code>"
        )
    await _quiet_reply(
        update, context,
        f"✅ Đã nạp <b>{labels}</b> vào {_scope_label(scope)}\n"
        f"Thêm mới: <b>{len(added)}</b> cụm (đã có sẵn: {len(phrases) - len(added)})\n"
        f"Xem tất cả: /list_words{canh_bao}",
    )


async def cmd_unpreset(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/delete_preset <tên> — gỡ một bộ từ cấm đã nạp."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    args = [a.lower().strip(",") for a in (context.args or [])]
    names = [a for a in args if a in presets.PRESETS]
    if not names:
        await _quiet_reply(
            update, context,
            "Dùng: <code>/delete_preset cobac</code>\nGõ <code>/preset</code> để xem danh sách.",
        )
        return
    db = _db(context)
    removed = 0
    for p in presets.all_phrases(names):
        removed += await db.remove_keyword(scope, p)
    labels = ", ".join(presets.PRESETS[n][0] for n in names)
    await _quiet_reply(
        update, context, f"Đã gỡ <b>{labels}</b> khỏi {_scope_label(scope)} — {removed} cụm."
    )


async def cmd_bwords(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/list_words — danh sách từ cấm (chung + riêng nhóm)."""
    if not await _require_admin(update, context):
        return
    db = _db(context)
    shared = await db.get_keywords(GLOBAL)
    block = f"<b>Cấm ở mọi nhóm</b> ({len(shared)}):\n" + (
        "\n".join(f"• <code>{html.escape(p)}</code>" for p in shared) or "  (trống)"
    )
    msg = update.effective_message
    if msg.chat.type != ChatType.PRIVATE:
        own = await db.get_keywords(msg.chat_id)
        block += f"\n\n<b>Riêng nhóm này</b> ({len(own)}):\n" + (
            "\n".join(f"• <code>{html.escape(p)}</code>" for p in own) or "  (trống)"
        )
    await _quiet_reply(update, context, block)


# ---------------------------------------------------------------------------
# Domain whitelist — /add_link /delete_link /list_links
# ---------------------------------------------------------------------------


def _clean_domain(raw: str) -> str:
    """Chuẩn hoá một mục whitelist. GIỮ đường dẫn nếu có.

    "example.com"      -> "example.com"      (cho phép cả tên miền)
    "t.me/kenh-abc"    -> "t.me/kenh-abc"    (chỉ cho phép đúng link đó)
    """
    d = raw.strip().lower().lstrip(".")
    d = d.removeprefix("https://").removeprefix("http://").removeprefix("www.")
    d = d.split("?")[0].split("#")[0].rstrip("/")
    return d


async def cmd_addlink(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/add_link <domain>[, <domain>...] — thêm domain được phép xuất hiện."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    if not context.args:
        await _quiet_reply(
            update, context,
            "Dùng: <code>/add_link example.com</code>\n"
            "Nhiều domain: <code>/add_link shopee.vn, tiki.vn</code>\n\n"
            "Nhắn riêng bot → cho phép ở <b>mọi nhóm</b>.",
        )
        return
    raw_parts = " ".join(context.args).replace(",", " ").split()
    domains = [d for d in (_clean_domain(p) for p in raw_parts) if d and "." in d]
    if not domains:
        await _quiet_reply(update, context, "Domain không hợp lệ. VD: <code>/add_link example.com</code>")
        return
    db = _db(context)
    for d in domains:
        await db.add_whitelist(scope, d)
    listed = "\n".join(f"• <code>{html.escape(d)}</code>" for d in domains)
    await _quiet_reply(
        update, context, f"✅ Cho phép {len(domains)} domain ở {_scope_label(scope)}:\n{listed}"
    )


async def cmd_dellink(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/delete_link <domain>[, <domain>...] — xoá domain khỏi whitelist."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    if not context.args:
        await _quiet_reply(update, context, "Dùng: <code>/delete_link example.com</code>")
        return
    raw_parts = " ".join(context.args).replace(",", " ").split()
    domains = [d for d in (_clean_domain(p) for p in raw_parts) if d]
    db = _db(context)
    removed = [d for d in domains if await db.remove_whitelist(scope, d)]
    if removed:
        listed = "\n".join(f"• <code>{html.escape(d)}</code>" for d in removed)
        await _quiet_reply(update, context, f"Đã xoá khỏi {_scope_label(scope)}:\n{listed}")
    else:
        await _quiet_reply(update, context, f"Không có domain nào trong {_scope_label(scope)}.")


async def cmd_links(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/list_links — danh sách domain được phép (chung + riêng nhóm + config)."""
    if not await _require_admin(update, context):
        return
    db = _db(context)
    shared = await db.get_whitelist_own(GLOBAL)
    block = f"<b>Cho phép ở mọi nhóm</b> ({len(shared)}):\n" + (
        "\n".join(f"• <code>{d}</code>" for d in sorted(shared)) or "  (trống)"
    )
    msg = update.effective_message
    if msg.chat.type != ChatType.PRIVATE:
        own = await db.get_whitelist_own(msg.chat_id)
        block += f"\n\n<b>Riêng nhóm này</b> ({len(own)}):\n" + (
            "\n".join(f"• <code>{d}</code>" for d in sorted(own)) or "  (trống)"
        )
    cfg_domains = ", ".join(f"<code>{d}</code>" for d in sorted(_cfg(context).whitelist_domains))
    block += f"\n\n<b>Từ file cấu hình</b>: {cfg_domains or '(trống)'}"
    await _quiet_reply(update, context, block)


# ---------------------------------------------------------------------------
# Tin nhắn dịch vụ — /services
# ---------------------------------------------------------------------------

_KIND_LABELS = {
    "join": "vào nhóm",
    "leave": "rời nhóm",
    "pin": "ghim tin",
    "title": "đổi tên nhóm",
    "photo": "đổi ảnh nhóm",
    "videochat": "gọi nhóm",
    "forum": "chủ đề forum",
    "other": "khác (boost, giveaway…)",
}


async def cmd_services(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/services — chọn loại tin dịch vụ cần tự xoá.

    /services                  → xem cài đặt hiện tại
    /services all              → xoá tất cả
    /services off              → không xoá gì
    /services join,leave,pin   → chỉ xoá các loại này
    """
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    db = _db(context)
    args = context.args or []

    if not args:
        # Hiện trạng thái thực tế đang áp dụng.
        msg = update.effective_message
        if msg.chat.type == ChatType.PRIVATE:
            raw = await db.get_setting(f"svc:{GLOBAL}")
            active = (
                {k for k in raw.split(",") if k} if raw is not None
                else _cfg(context).delete_service
            )
            nguon = "cài chung" if raw is not None else "file .env"
        else:
            active = await _service_kinds_for(msg.chat_id, context)
            own = await db.get_setting(f"svc:{msg.chat_id}")
            nguon = "riêng nhóm này" if own is not None else "cài chung / .env"

        lines = "\n".join(
            f"{'✅' if k in active else '⬜'} <code>{k}</code> — {v}"
            for k, v in _KIND_LABELS.items()
        )
        await _quiet_reply(
            update, context,
            f"<b>Tự xoá tin dịch vụ</b> (nguồn: {nguon})\n{lines}\n\n"
            "<code>/services all</code> — xoá tất cả\n"
            "<code>/services off</code> — không xoá gì\n"
            "<code>/services join,leave,pin</code> — chọn loại\n\n"
            + ("Nhắn riêng bot → áp dụng <b>mọi nhóm</b>."
               if update.effective_message.chat.type == ChatType.PRIVATE
               else "Cài ở đây chỉ áp dụng nhóm này."),
        )
        return

    raw = " ".join(args).lower().replace(" ", "")
    if raw in ("all", "on", "tatca", "tất cả", "true", "1"):
        chosen = set(_KIND_LABELS)
    elif raw in ("off", "none", "khong", "không", "false", "0", "tat", "tắt"):
        chosen = set()
    else:
        parts = [p for p in raw.replace(";", ",").split(",") if p]
        invalid = [p for p in parts if p not in _KIND_LABELS]
        if invalid:
            await _quiet_reply(
                update, context,
                f"Không hiểu: <code>{html.escape(', '.join(invalid))}</code>\n"
                f"Chọn trong: <code>{', '.join(_KIND_LABELS)}</code>",
            )
            return
        chosen = set(parts)

    await db.set_setting(f"svc:{scope}", ",".join(sorted(chosen)))
    if chosen:
        listed = ", ".join(f"<code>{k}</code>" for k in sorted(chosen))
        await _quiet_reply(
            update, context, f"✅ Sẽ tự xoá {listed} ở {_scope_label(scope)}."
        )
    else:
        await _quiet_reply(
            update, context, f"✅ Không xoá tin dịch vụ nào ở {_scope_label(scope)}."
        )


async def _show_groups(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    groups = await _managed_groups(context)
    if not groups:
        await _quiet_reply(
            update, context,
            "Chưa đăng ký nhóm nào.\n\n"
            "<code>/set_group -100111 -100222</code> — đặt danh sách\n"
            "<code>/set_group add -100333</code> — thêm một nhóm\n"
            "<code>/set_group del -100333</code> — bỏ một nhóm\n\n"
            "Lấy chat_id bằng cách gõ /id trong nhóm đó.",
        )
        return
    lines = []
    for gid in groups:
        try:
            g = await context.bot.get_chat(gid)
            lines.append(f"• <code>{gid}</code> — {html.escape(g.title or '?')}")
        except TelegramError:
            lines.append(f"• <code>{gid}</code> — <i>không truy cập được</i>")
    await _quiet_reply(
        update, context,
        f"<b>Nhóm đang quản lý</b> ({len(groups)}):\n" + "\n".join(lines) +
        "\n\n<code>/set_group add|del &lt;chat_id&gt;</code> để sửa danh sách.",
    )


# ---------------------------------------------------------------------------
# @username được phép — /add_username /delete_username /list_usernames
# ---------------------------------------------------------------------------


def _clean_at(raw: str) -> str:
    return raw.strip().lstrip("@").rstrip(",").lower()


async def cmd_addat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/add_username @user [@user2...] — cho phép nhắc tới các @ này."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    msg = update.effective_message

    raws = " ".join(context.args or []).replace(",", " ").split()
    names = [n for n in (_clean_at(r) for r in raws) if n]
    # Reply vào tin của ai đó thì lấy luôn @ của họ.
    if not names and msg.reply_to_message and msg.reply_to_message.from_user:
        u = msg.reply_to_message.from_user.username
        if u:
            names = [u.lower()]
    if not names:
        await _quiet_reply(
            update, context,
            "Dùng: <code>/add_username @kenhcuaban</code>\n"
            "Nhiều cái: <code>/add_username @a, @b</code>\n"
            "Hoặc reply vào tin nhắn của người đó.\n\n"
            "@ của admin nhóm đã tự được phép, không cần thêm.",
        )
        return
    db = _db(context)
    for n in names:
        await db.add_username(scope, n)
    listed = ", ".join(f"<code>@{html.escape(n)}</code>" for n in names)
    await _quiet_reply(update, context, f"✅ Cho phép nhắc {listed} ở {_scope_label(scope)}.")


async def cmd_delat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/delete_username @user — bỏ khỏi danh sách @ được phép."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    raws = " ".join(context.args or []).replace(",", " ").split()
    names = [n for n in (_clean_at(r) for r in raws) if n]
    if not names:
        await _quiet_reply(update, context, "Dùng: <code>/delete_username @kenhcuaban</code>")
        return
    db = _db(context)
    removed = [n for n in names if await db.remove_username(scope, n)]
    if removed:
        listed = ", ".join(f"<code>@{html.escape(n)}</code>" for n in removed)
        await _quiet_reply(update, context, f"Đã bỏ {listed} khỏi {_scope_label(scope)}.")
    else:
        await _quiet_reply(update, context, f"Không có @ nào trong {_scope_label(scope)}.")


async def cmd_ats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/list_usernames — danh sách @ được phép nhắc."""
    if not await _require_admin(update, context):
        return
    db = _db(context)
    msg = update.effective_message
    shared = await db.get_usernames_own(GLOBAL)
    block = f"<b>Cho phép ở mọi nhóm</b> ({len(shared)}):\n" + (
        "\n".join(f"• <code>@{n}</code>" for n in sorted(shared)) or "  (trống)"
    )
    if msg.chat.type != ChatType.PRIVATE:
        own = await db.get_usernames_own(msg.chat_id)
        block += f"\n\n<b>Riêng nhóm này</b> ({len(own)}):\n" + (
            "\n".join(f"• <code>@{n}</code>" for n in sorted(own)) or "  (trống)"
        )
        adm = await _admin_usernames(msg.chat_id, context)
        block += f"\n\n<b>Admin nhóm</b> (tự động, {len(adm)}):\n" + (
            "\n".join(f"• <code>@{n}</code>" for n in sorted(adm)) or "  (không ai đặt @)"
        )
    cfg_ats = ", ".join(f"<code>@{n}</code>" for n in sorted(_cfg(context).allowed_usernames))
    block += f"\n\n<b>Từ file cấu hình</b>: {cfg_ats or '(trống)'}"
    await _quiet_reply(update, context, block)


async def cmd_anon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/anon — kiểm tra trạng thái ẩn danh của bot và hướng dẫn bật."""
    if not await _require_admin(update, context):
        return
    targets = await _target_chat_ids(update, context)
    if not targets:
        await _quiet_reply(update, context, "Chưa đăng ký nhóm nào. Dùng /set_group")
        return

    huong_dan = (
        "\n<b>Cách bật</b> (Telegram không cho bot tự làm):\n"
        "Mở nhóm → <b>Quản trị viên</b> → chọn con bot này →\n"
        "bật <b>Ẩn danh</b> (Remain Anonymous) → Lưu.\n\n"
        "Sau khi bật, tên bot biến mất khỏi danh sách admin mà thành viên thường thấy."
    )

    rows = []
    for gid in targets:
        try:
            g = await context.bot.get_chat(gid)
            title = html.escape(g.title or str(gid))
        except TelegramError:
            title = str(gid)
        is_admin, _, _, anon = await _bot_rights(gid, context)
        if not is_admin:
            rows.append(f"• {title}: ⚠️ bot chưa là admin")
        elif anon:
            rows.append(f"• {title}: ✅ đã ẩn danh")
        else:
            rows.append(f"• {title}: ❌ chưa ẩn danh")

    can_thiet = any("❌" in r for r in rows)
    await _quiet_reply(
        update, context,
        "<b>Trạng thái ẩn danh của bot</b>\n" + "\n".join(rows)
        + (huong_dan if can_thiet else ""),
    )


# ---------------------------------------------------------------------------
# Bảng điều khiển bằng nút bấm — /panel
# ---------------------------------------------------------------------------


async def _panel_text(context: ContextTypes.DEFAULT_TYPE) -> str:
    cfg = _cfg(context)
    db = _db(context)
    dang_ngung, con_lai = await control.is_paused(db)
    che_do = await control.effective_action(db, cfg)
    so_ban = await db.count_recent_bans(3600)
    brake = await control.brake_info(db)

    if dang_ngung:
        phut = con_lai // 60
        trang_thai = (
            f"⏸ <b>ĐANG TẠM NGƯNG</b> — còn {phut} phút" if phut < 5000
            else "⏸ <b>ĐANG TẠM NGƯNG</b> (vô thời hạn)"
        )
    elif che_do == "report":
        trang_thai = "🧪 <b>CHẾ ĐỘ THỬ</b> — chỉ ghi log, không ban ai"
    else:
        trang_thai = f"✅ <b>ĐANG BẢO VỆ</b> — chế độ <code>{che_do}</code>"

    canh_bao = ""
    if brake and time.time() - brake < 86400:
        khi = datetime.fromtimestamp(brake).strftime("%H:%M %d/%m")
        canh_bao = f"\n\n🛑 Bot đã tự phanh lúc {khi}. Kiểm tra /last_bans trước khi bật lại."

    return (
        f"🛡 <b>Bảng điều khiển</b>\n\n{trang_thai}\n"
        f"Đã xử lý 1 giờ qua: <b>{so_ban}</b> người{canh_bao}"
    )


def _panel_keyboard(dang_ngung: bool, che_do: str) -> InlineKeyboardMarkup:
    hang1 = (
        [InlineKeyboardButton("▶️ Bật lại", callback_data="p:resume")]
        if dang_ngung
        else [
            InlineKeyboardButton("⏸ Ngưng 30'", callback_data="p:pause:30"),
            InlineKeyboardButton("⏸ Ngưng 2h", callback_data="p:pause:120"),
        ]
    )
    hang2 = (
        [InlineKeyboardButton("🔨 Bật ban lại", callback_data="p:act:ban")]
        if che_do == "report"
        else [InlineKeyboardButton("🧪 Chế độ thử (không ban)", callback_data="p:act:report")]
    )
    return InlineKeyboardMarkup([
        hang1,
        hang2,
        [
            InlineKeyboardButton("📋 Ban gần đây", callback_data="p:last"),
            InlineKeyboardButton("↩️ Gỡ ban vừa rồi", callback_data="p:undo"),
        ],
        [
            InlineKeyboardButton("⚙️ Bật/tắt chức năng", callback_data="p:congtac"),
            InlineKeyboardButton("🔄 Làm mới", callback_data="p:refresh"),
        ],
    ])


def _congtac_keyboard(co: dict[str, bool]) -> InlineKeyboardMarkup:
    """Mỗi công tắc một nút; bấm là đảo trạng thái ngay."""
    hang = [
        [InlineKeyboardButton(
            f"{'✅' if co[ten] else '⬜'}  {nhan}", callback_data=f"p:cong:{ten}"
        )]
        for ten, nhan in control.CONG_TAC.items()
    ]
    hang.append([InlineKeyboardButton("← Quay lại", callback_data="p:refresh")])
    return InlineKeyboardMarkup(hang)


# ---------------------------------------------------------------------------
# Menu nút bấm (xem menu.py). Mọi thao tác đều đi từ /start.
# ---------------------------------------------------------------------------

# Bao lâu thì câu hỏi "gửi ID..." hết hạn. Người dùng bấm ➕ rồi bỏ đi, mấy
# tiếng sau nhắn gì đó cho bot mà bị hiểu thành ID thì rất khó chịu.
NHAP_HET_HAN = 300


async def _tom_tat(context: ContextTypes.DEFAULT_TYPE) -> menu.TomTat:
    db, cfg = _db(context), _cfg(context)
    dang_ngung, _ = await control.is_paused(db)
    return menu.TomTat(
        so_nhom=len(await _managed_groups(context)),
        che_do=await control.effective_action(db, cfg),
        dang_ngung=dang_ngung,
        ban_24h=await db.count_recent_bans(86400),
        so_tu_cam=await db.count_keywords(GLOBAL),
        so_seeding=len(await db.get_fwd_whitelist(GLOBAL)),
        so_chien_dich=len(await db.cac_chien_dich(cfg.raid_users, 999)),
        captcha=await control.get_flag(db, cfg, "captcha"),
    )


async def _man_hinh(man: str, context: ContextTypes.DEFAULT_TYPE, la_owner: bool,
                    tham: str = ""):
    """Dựng (văn bản, bàn phím) cho một màn hình menu."""
    db, cfg = _db(context), _cfg(context)

    if man == "main":
        return menu.man_chinh(await _tom_tat(context), la_owner)

    if man == "seed":
        ids = sorted(await db.get_fwd_whitelist(GLOBAL))
        ten = {u: (t or tag) for u, t, tag, _ in await db.get_starters()}
        return menu.man_seeding(ids, ten)

    if man == "starters":
        chu, moi = await _van_ban_starters(context)
        return menu.man_starters(chu, len(moi))

    if man == "tucam":
        co = set(await db.get_keywords(GLOBAL))
        bo = {
            khoa: (nhan, all(p in co for p in cum), len(cum))
            for khoa, (nhan, cum) in presets.PRESETS.items()
        }
        return menu.man_tu_cam(len(co), bo)

    if man == "link":
        return menu.man_link(
            sorted(await db.get_whitelist_own(GLOBAL)),
            sorted(await db.get_usernames_own(GLOBAL)),
            sorted(await db.get_phones_own(GLOBAL)),
        )

    if man == "ct":
        return menu.man_cong_tac(await control.all_flags(db, cfg), control.CONG_TAC)

    if man == "tt":
        return menu.man_van_ban(await _panel_text(context), [[menu._nut("🔄 Làm mới", "tt")]])

    if man == "cd":
        cds = await db.cac_chien_dich(cfg.raid_users, 10)
        if not cds:
            chu = "📡 Chưa phát hiện chiến dịch rải nào."
        else:
            chu = "📡 <b>Chiến dịch rải đã nhận ra</b>\n" + "\n".join(
                f"• <b>{n}</b> acc · {g} nhóm — "
                + (f"<i>{html.escape(m[:50])}</i>" if lo == "t" else "🖼 một tấm ảnh")
                for n, g, m, lo in cds
            )
        return menu.man_van_ban(chu)

    if man == "hoc":
        ph = await db.cac_phan_hoi(10)
        if not ph:
            chu = ("🧠 Chưa học được gì — bạn chưa gỡ lượt ban nào.\n"
                   "Mỗi lần <b>↩️ Gỡ ban</b> là một phiếu “luật này bắt sai”.")
        else:
            dong = []
            for luat, so_lan, _k, vi_du in ph:
                ct = tuhoc.CONG_TAC_CUA_LUAT.get(luat)
                con = max(0, cfg.tu_hoc_nguong - so_lan)
                ghi = ("— bot không tự tắt được" if not ct
                       else f"— còn {con} lần thì tự tắt <code>{ct}</code>" if con
                       else f"— sẽ tắt <code>{ct}</code> ở lần gỡ tới")
                dong.append(f"• <b>{html.escape(luat)}</b>: gỡ {so_lan} lần {ghi}")
            chu = f"🧠 <b>Bot học từ {len(ph)} luật bạn từng gỡ</b>\n" + "\n".join(dong)
        return menu.man_van_ban(chu, [[menu._nut("🗑 Xoá bộ đếm", "hocxoa")]])

    if man == "hd":
        return menu.man_van_ban(_huong_dan_ngan())

    if man == "ban":
        return menu.man_van_ban(await _bans_text(context))

    if man == "gio":
        lich = await _doc_lich(db)
        so = len(lich.nhom(await _managed_groups(context)))
        return menu.man_gio(group_hours.mo_ta(lich, so, await db.get_setting("gio:cuoi")), lich.bat)

    if man == "gion":
        trang = int(tham) if tham.isdigit() else 0
        return menu.man_gio_ds(await _nhom_gio(context, await _managed_groups(context)), trang)

    if man == "gion1":
        try:
            gid = int(tham)
        except ValueError:
            gid = 0
        if gid not in await _managed_groups(context):
            return menu.man_van_ban("Nhóm này không còn trong danh sách bot quản lý.",
                                    [[menu._nut("◀️ Danh sách nhóm", "gion")]])
        return menu.man_gio_nhom((await _nhom_gio(context, [gid]))[0])

    return menu.man_van_ban("Màn hình không tồn tại.")


def _huong_dan_ngan() -> str:
    return (
        "📖 <b>Hướng dẫn nhanh</b>\n\n"
        "<b>1. Thêm bot vào nhóm</b> làm admin với quyền <i>xoá tin, chặn người, hạn chế thành viên</i>. "
        "Bot tự nhận nhóm, không cần gõ gì.\n\n"
        "<b>2. Acc seeding</b> — nick của bạn được miễn mọi luật. Bảo từng acc bấm Start với bot, "
        "rồi vào 👥 → 🔍 Quét: acc nào có mặt ở nhiều nhóm là acc của bạn.\n\n"
        "<b>3. Từ cấm</b> — vào 🚫, bấm chọn bộ dựng sẵn. Bot xét ngữ cảnh: hỏi “có lừa đảo không?” "
        "hay kể chuyện phim thì không bị.\n\n"
        "<b>4. Ban oan?</b> Bấm ↩️ Gỡ ban. Bot nhớ và tự tắt luật hay bắt sai.\n\n"
        "<b>5. Bị bot army?</b> Vào ⚙️ bật <i>Captcha khi vào nhóm</i>. Người thật bấm một nút, "
        "tài khoản ảo thì không.\n\n"
        "<b>Trong nhóm</b>: reply tin rồi gõ <code>/check</code> để xem bot nghĩ gì về nó. "
        "Gõ lệnh trong nhóm = chỉ áp dụng nhóm đó.\n\n"
        "Gõ /help để xem đủ mọi lệnh."
    )


async def _mo_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, man: str = "main") -> None:
    """Gửi một màn hình menu mới (từ /start, /menu, /panel)."""
    cfg = _cfg(context)
    la_owner = update.effective_user is not None and update.effective_user.id in cfg.owner_ids
    chu, kb = await _man_hinh(man, context, la_owner)
    msg = update.effective_message
    try:
        sent = await msg.reply_html(chu, reply_markup=kb)
    except TelegramError as exc:
        log.warning("Không mở được menu: %s", exc)
        return
    if msg.chat.type != ChatType.PRIVATE and context.job_queue:
        context.job_queue.run_once(
            _delete_later, SELF_DESTRUCT * 3, data=(msg.chat_id, [msg.message_id, sent.message_id])
        )


async def on_menu_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Xử lý mọi nút "m:...". Hành động xong thì vẽ lại màn hình phù hợp."""
    q = update.callback_query
    if q is None or q.message is None:
        return
    cfg, db = _cfg(context), _db(context)
    user = q.from_user
    la_owner = user.id in cfg.owner_ids
    duoc = la_owner or await db.is_bot_admin(user.id)
    if not duoc and q.message.chat.type != ChatType.PRIVATE:
        duoc = user.id in await _admin_ids(q.message.chat_id, context)
    if not duoc:
        await q.answer("Bạn không có quyền dùng menu này.", show_alert=True)
        return

    data = (q.data or "")[2:]
    man, _, tham = data.partition(":")
    bao = ""

    # Đóng/mở nhóm đụng tới MỌI nhóm: admin của riêng một nhóm không được bấm.
    if man.startswith("gio") and not (la_owner or await db.is_bot_admin(user.id)):
        await q.answer("Chỉ owner hoặc bot admin mới đóng/mở được mọi nhóm.", show_alert=True)
        return

    # --- Hành động: làm rồi chọn màn hình để vẽ lại ---
    if man == "pause":
        await control.pause(db, int(tham or 30)); bao = f"Đã ngưng {tham} phút"; man = "main"
    elif man == "resume":
        await control.resume(db); bao = "Đã bật lại"; man = "main"
    elif man == "act":
        await control.set_action(db, tham); man = "main"
        bao = "Chuyển sang chế độ thử" if tham == "report" else "Đã bật ban lại"
    elif man == "cong":
        if tham in control.CONG_TAC:
            moi = not await control.get_flag(db, cfg, tham)
            await control.set_flag(db, tham, moi)
            _invalidate_rules(context)
            bao = f"{control.CONG_TAC[tham]}: {'BẬT' if moi else 'TẮT'}"
            if not moi and tham in ("captcha", "captcha_tu_dong"):
                n = await _captcha_tha_het(context)
                if n:
                    bao += f" · đã thả {n} người đang chờ"
        man = "ct"
    elif man == "preset":
        co = set(await db.get_keywords(GLOBAL))
        nhan, cum = presets.PRESETS.get(tham, ("", []))
        if cum:
            if all(p in co for p in cum):
                for p in cum:
                    await db.remove_keyword(GLOBAL, p)
                bao = f"Đã gỡ bộ {nhan}"
            else:
                for p in cum:
                    await db.add_keyword(GLOBAL, p)
                bao = f"Đã nạp bộ {nhan}"
                if tham == "tocao":
                    bao = "⚠️ Bộ này ban cả người CẢNH BÁO lừa đảo. Cân nhắc gỡ nếu bắt oan."
            _invalidate_rules(context)
        man = "tucam"
    elif man == "undo":
        kq = await _undo_last(context)
        await q.answer("Đã gỡ" if "Đã gỡ" in kq else "Không gỡ được")
        try:
            await q.message.reply_html(kq)
        except TelegramError:
            pass
        return
    elif man == "seedall":
        _chu, moi = await _van_ban_starters(context)
        for uid in moi:
            await db.add_fwd_whitelist(GLOBAL, uid)
        await control.danh_dau_doi(db)
        _invalidate_rules(context)
        await db.tha_noi_dung_cua(set(moi))
        bao = f"Đã thêm {len(moi)} acc làm seeding"; man = "seed"
    elif man == "giohoi" and tham in group_hours.TEN:
        lich = await _doc_lich(db)
        chu, kb = menu.man_gio_xac_nhan(tham, len(lich.nhom(await _managed_groups(context))))
        await q.answer()
        with contextlib.suppress(TelegramError):
            await q.edit_message_text(chu, parse_mode="HTML", reply_markup=kb)
        return
    elif man == "giolam" and tham in group_hours.TEN:
        kq = await _gio_lam(context, tham, None,
                            f"bấm từ menu bởi {html.escape(user.full_name or str(user.id))}")
        with contextlib.suppress(TelegramError):
            await q.message.reply_html(kq)
        bao = f"Xong: {group_hours.TEN[tham]} nhóm"; man = "gio"
    elif man == "giog":
        # Đóng / mở riêng một nhóm từ màn hình chọn nhóm. Một nhóm thì không hỏi lại.
        viec, _, g = tham.partition(":")
        tham = g
        man = "gion1"
        try:
            gid = int(g)
        except ValueError:
            gid = 0
        if viec in group_hours.TEN and gid in await _managed_groups(context):
            _chu, so, loi = await _gio_lam_kq(
                context, viec, [gid],
                f"bấm từ menu bởi {html.escape(user.full_name or str(user.id))}",
            )
            if not so:
                ly_do = loi[0][1] if loi else "không rõ"
                await q.answer(f"Không {group_hours.TEN[viec]} được: {ly_do}"[:190],
                               show_alert=True)
                bao = None
            else:
                bao = f"{group_hours.ICON[viec]} Đã {group_hours.TEN[viec]} nhóm"
    elif man == "giol":
        try:
            gid = int(tham)
        except ValueError:
            gid = 0
        lich = await _doc_lich(db)
        if gid in lich.bo:
            lich.bo.discard(gid)
            bao = "Nhóm này theo lịch trở lại"
        else:
            lich.bo.add(gid)
            bao = "Nhóm này không theo lịch nữa"
        await _luu_lich(db, lich)
        man = "gion1"
    elif man == "giobat":
        lich = await _doc_lich(db)
        lich.bat = not lich.bat
        await _luu_lich(db, lich)
        _gio_len_lich(context.job_queue, lich)
        bao = "Đã bật lịch" if lich.bat else "Đã tắt lịch"; man = "gio"
    elif man == "hocxoa":
        n = await db.xoa_phan_hoi(None); bao = f"Đã xoá {n} mục"; man = "hoc"
    elif man == "scan":
        await q.answer("Đang quét...")
        context.args = []
        await cmd_scan_accounts(update, context)
        return
    elif man == "ds":
        await q.answer()
        context.args = []
        await {"word": cmd_bwords}.get(tham, cmd_bwords)(update, context)
        return
    elif man == "nhap":
        if tham not in menu.NHAP:
            await q.answer(); return
        # Ghi vào DB, không phải user_data: VPS khởi động lại bot mỗi lần
        # push, user_data (RAM) mất, người dùng gửi ID vào khoảng không.
        await db.set_setting(f"nhap:{user.id}", f"{tham}:{int(time.time())}")
        await q.answer()
        try:
            await q.message.reply_html(menu.cau_hoi_nhap(tham), reply_markup=ForceReply(selective=True))
        except TelegramError:
            pass
        return

    # --- Vẽ màn hình ---
    chu, kb = await _man_hinh(man, context, la_owner, tham)
    if bao is not None:   # None = đã trả lời (báo lỗi) ở trên, trả lời lần hai Telegram từ chối
        await q.answer(bao or None)
    try:
        await q.edit_message_text(chu, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            log.debug("Không vẽ lại menu: %s", exc)
    except TelegramError:
        pass


# Mỗi loại nhập liệu ứng với đúng lệnh gõ tay - dùng chung một hàm xử lý để
# menu và lệnh không bao giờ lệch nhau.
_LENH_NHAP = {
    "user": "cmd_adduser", "deluser": "cmd_deluser",
    "word": "cmd_addblacklist", "delword": "cmd_delblacklist",
    "link": "cmd_addlink", "dellink": "cmd_dellink",
    "at": "cmd_addat", "delat": "cmd_delat",
    "phone": "cmd_addphone", "block": "cmd_blockuser",
    "gio": "cmd_schedule",
}


async def on_nhap_private(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Người dùng vừa trả lời câu hỏi "gửi ID..." của menu."""
    msg = update.effective_message
    user = update.effective_user
    if user is None:
        return
    db, cfg = _db(context), _cfg(context)
    chu = (msg.text or "").strip()
    raw = await db.get_setting(f"nhap:{user.id}")
    if not raw:
        # Không có phiên nhập. Người thường nhắn linh tinh thì im (bot ẩn).
        # Nhưng admin gửi thứ trông như ID/@/domain thì rõ ràng định thêm
        # gì đó - nói cho họ biết đường, đừng nuốt im lặng như trước.
        la_admin = user.id in cfg.owner_ids or await db.is_bot_admin(user.id)
        giong_id = re.search(r"\d{7,}|^@\w{4,}|\w+\.[a-z]{2,}", chu)
        if la_admin and giong_id and len(chu) < 200:
            await _quiet_reply(
                update, context,
                "Bạn muốn thêm gì? Mở /menu rồi bấm nút ➕ tương ứng, hoặc gõ thẳng:\n"
                f"<code>/add_user {html.escape(chu[:60])}</code> · "
                f"<code>/add_link ...</code> · <code>/add_username ...</code>",
            )
        return
    loai, _, luc = raw.partition(":")
    await db.set_setting(f"nhap:{user.id}", "")
    if loai not in menu.NHAP:
        return
    if time.time() - int(luc or 0) > NHAP_HET_HAN:
        await _quiet_reply(
            update, context,
            "Phiên nhập đã hết hạn (5 phút). Bấm lại nút ➕ trong /menu rồi gửi lại.",
        )
        return
    if chu.lower() in ("huy", "huỷ", "hủy", "cancel", "/cancel"):
        await _quiet_reply(update, context, "Đã bỏ.")
        return
    ham = globals().get(_LENH_NHAP.get(loai, ""))
    if ham is None:
        return
    # Mọi lệnh đích đều tự tách dấu phẩy / khoảng trắng, nên chỉ cần đưa
    # nguyên văn dưới dạng args như khi gõ tay.
    context.args = chu.split()
    await ham(update, context)
    # Quay lại màn hình liên quan để thấy kết quả ngay.
    await _mo_menu(update, context, menu.NHAP[loai].ve)


async def cmd_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/panel, /menu — mở menu nút bấm."""
    if not await _require_admin(update, context):
        return
    await _mo_menu(update, context)


async def _bans_text(context: ContextTypes.DEFAULT_TYPE, limit: int = 10) -> str:
    rows = await _db(context).recent_bans(limit)
    if not rows:
        return "Chưa có lượt xử lý nào."
    ra = ["<b>Các lượt xử lý gần nhất</b>\n"]
    for _id, chat_id, uid, ts, score, reasons, excerpt, name, _vt, _lo in rows:
        khi = datetime.fromtimestamp(ts).strftime("%H:%M %d/%m")
        ai = html.escape(name) if name else f"<code>{uid}</code>"
        ly_do = html.escape(reasons[:90])
        noi_dung = html.escape((excerpt or "").strip()[:60])
        ra.append(
            f"• {khi} — {ai} (<code>{uid}</code>)\n"
            f"   {ly_do}\n"
            + (f"   “{noi_dung}”\n" if noi_dung else "")
        )
    ra.append("\nGỡ một người: <code>/unban &lt;user_id&gt;</code>")
    return "\n".join(ra)


async def cmd_lastbans(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/last_bans — xem các lượt xử lý gần nhất kèm lý do."""
    if not await _require_admin(update, context):
        return
    await _quiet_reply(update, context, await _bans_text(context))


async def _undo_last(context: ContextTypes.DEFAULT_TYPE) -> str:
    """Gỡ lượt ban gần nhất. Trả về câu thông báo kết quả."""
    db = _db(context)
    rows = await db.recent_bans(60)
    if not rows:
        return "Chưa có lượt ban nào để gỡ."
    _id, chat_id, uid, ts, score, reasons, excerpt, name, vt, loai_vt = rows[0]
    ai = html.escape(name) if name else str(uid)

    # Một acc đăng 20 nhóm bị ban 20 lượt trong vài giây: "gỡ lượt vừa rồi"
    # phải gỡ trọn người đó ở mọi nhóm, không phải bắt bấm 20 lần - và tính
    # MỘT phiếu tự học, không phải 20 (5 phiếu là bot tự tắt chống rải).
    cac_nhom = {r[1] for r in rows if r[2] == uid and abs(r[3] - ts) <= 600}
    cac_nhom |= {c for c, u in await db.banned_pairs() if u == uid}
    _vua_ban.pop(uid, None)
    xong, loi = 0, ""
    for gid in sorted(cac_nhom):
        try:
            await context.bot.unban_chat_member(gid, uid, only_if_banned=True)
            xong += 1
        except TelegramError as exc:
            loi = str(exc)
        await db.clear_offences(gid, uid)
    if not xong:
        return f"Không gỡ được <code>{uid}</code>: {html.escape(loi or 'không rõ')}"

    hoc = await _hoc_tu_go(context, reasons, excerpt, vt, loai_vt)
    return (
        f"↩️ Đã gỡ <b>{ai}</b> (<code>{uid}</code>) ở <b>{xong}</b> nhóm và xoá lịch sử vi phạm.\n"
        f"Lý do bị ban: {html.escape(reasons[:120])}" + hoc
        + "\n<i>Là người của mình? Thêm làm seeding để không bị lại: "
        f"<code>/add_user {uid}</code></i>"
    )


async def _hoc_tu_go(
    context: ContextTypes.DEFAULT_TYPE, reasons: str, excerpt: str,
    vt: int, loai_vt: str,
) -> str:
    """Học từ một lần gỡ ban. Trả về đoạn kể lại bot đã học được gì.

    Xem tuhoc.py để hiểu vì sao chỉ đếm-và-tắt chứ không học trọng số.
    """
    db, cfg = _db(context), _cfg(context)
    if not cfg.tu_hoc:
        return ""

    ke: list[str] = []

    # 1. Tha ngay ĐÚNG nội dung vừa bắt sai. Hành động hẹp nên gần như không
    # thể sai: chỉ đụng tới bài mà admin vừa tự tay tuyên là oan.
    vt_tha, loai_tha = (vantay.tu_sqlite(vt), loai_vt or "t") if vt else (None, "t")
    if vt_tha is None and excerpt and "chiến dịch" in reasons:
        vt_chu = vantay.van_tay(excerpt)
        if vt_chu is not None:
            vt_tha = await db.tim_van_tay(vt_chu) or vt_chu
    if vt_tha is not None:
        await db.tha_noi_dung(vt_tha, loai_tha)
        ke.append("đã tha nội dung này — lần sau ai đăng lại cũng không bị bắt")

    # 2. Đếm phiếu cho từng luật; tới ngưỡng thì tự tắt công tắc tương ứng.
    for luat in tuhoc.ten_luat(reasons):
        so_lan = await db.ghi_phan_hoi(luat, excerpt)
        cong_tac = tuhoc.CONG_TAC_CUA_LUAT.get(luat)
        if so_lan < cfg.tu_hoc_nguong or not cong_tac:
            continue
        if not await control.get_flag(db, cfg, cong_tac):
            continue  # đã tắt sẵn rồi
        await control.set_flag(db, cong_tac, False)
        await db.xoa_phan_hoi(luat)
        loi = (
            f"Luật <b>{html.escape(luat)}</b> đã bị gỡ {so_lan} lần → "
            f"đã <b>TẮT</b> công tắc <code>{cong_tac}</code>. Bật lại trong /panel."
        )
        ke.append(loi)
        log.warning(
            "TU HOC: tat cong tac %s sau %d lan go ban vi '%s'.", cong_tac, so_lan, luat
        )

    return ("\n🧠 " + "\n🧠 ".join(ke)) if ke else ""


async def cmd_undo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/undo — gỡ lượt ban gần nhất."""
    if not await _require_admin(update, context):
        return
    await _quiet_reply(update, context, await _undo_last(context))


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/pause [số phút] — tạm ngưng xử phạt. Không ghi số thì ngưng vô thời hạn."""
    if not await _require_admin(update, context):
        return
    phut = 0
    if context.args:
        try:
            phut = int(context.args[0])
        except ValueError:
            phut = 0
    await control.pause(_db(context), phut)
    khi = f"{phut} phút" if phut > 0 else "vô thời hạn"
    await _quiet_reply(
        update, context,
        f"⏸ Đã tạm ngưng xử phạt ({khi}). Bật lại bằng /resume hoặc /panel.",
    )


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/resume — bật lại sau khi tạm ngưng."""
    if not await _require_admin(update, context):
        return
    await control.resume(_db(context))
    await _quiet_reply(update, context, "▶️ Đã bật lại. Bot đang bảo vệ nhóm.")


async def cmd_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/action ban|mute|delete|report — đổi cách xử lý ngay, không cần khởi động lại."""
    if not await _require_admin(update, context):
        return
    db = _db(context)
    cfg = _cfg(context)
    if not context.args:
        hien_tai = await control.effective_action(db, cfg)
        await _quiet_reply(
            update, context,
            f"Chế độ hiện tại: <code>{hien_tai}</code>\n\n"
            "<code>/action ban</code> — xoá tin + cấm vĩnh viễn\n"
            "<code>/action mute</code> — xoá tin + cấm chat tạm thời\n"
            "<code>/action delete</code> — chỉ xoá tin\n"
            "<code>/action report</code> — chỉ ghi log, không đụng ai (chế độ thử)\n"
            "<code>/action mac dinh</code> — quay về cài trong .env",
        )
        return
    che_do = context.args[0].strip().lower()
    if che_do in ("macdinh", "mac", "default", "reset"):
        await control.clear_action(db)
        await _quiet_reply(
            update, context, f"Đã quay về cài trong .env: <code>{cfg.action}</code>"
        )
        return
    if che_do not in VALID_ACTIONS:
        await _quiet_reply(
            update, context,
            f"Không hiểu <code>{html.escape(che_do)}</code>. "
            f"Chọn: {', '.join(VALID_ACTIONS)}",
        )
        return
    await control.set_action(db, che_do)
    ghi_chu = " — bot sẽ KHÔNG ban ai, chỉ ghi log" if che_do == "report" else ""
    await _quiet_reply(update, context, f"Đã đổi sang <code>{che_do}</code>{ghi_chu}.")


async def on_panel_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Xử lý nút bấm trên bảng điều khiển."""
    q = update.callback_query
    if q is None:
        return
    user = q.from_user
    cfg = _cfg(context)
    db = _db(context)

    # Nút chỉ dành cho owner / bot admin — người khác bấm thì báo và thôi.
    duoc = user.id in cfg.owner_ids or await db.is_bot_admin(user.id)
    if not duoc and q.message and q.message.chat.type != ChatType.PRIVATE:
        duoc = user.id in await _admin_ids(q.message.chat_id, context)
    if not duoc:
        await q.answer("Bạn không có quyền dùng bảng này.", show_alert=True)
        return

    data = (q.data or "")[2:]  # bỏ tiền tố "p:"
    thong_bao = "Xong"

    if data.startswith("pause:"):
        phut = int(data.split(":")[1])
        await control.pause(db, phut)
        thong_bao = f"Đã tạm ngưng {phut} phút"
    elif data == "resume":
        await control.resume(db)
        thong_bao = "Đã bật lại"
    elif data.startswith("act:"):
        che_do = data.split(":")[1]
        await control.set_action(db, che_do)
        thong_bao = "Chuyển sang chế độ thử" if che_do == "report" else "Đã bật ban lại"
    elif data == "last":
        await q.answer()
        try:
            await q.message.reply_html(await _bans_text(context))
        except TelegramError:
            pass
        return
    elif data.startswith("seedall:"):
        try:
            toi_thieu = int(data.split(":", 1)[1])
        except ValueError:
            await q.answer("Ngưỡng không hợp lệ", show_alert=True)
            return
        nhom = await _managed_groups(context)
        da_co = await db.get_fwd_whitelist(GLOBAL)
        bot_admins = await _bot_admin_ids(context)
        await q.answer("Đang thêm...")
        them: list[str] = []
        for uid, ten, tag, _ts in await db.get_starters():
            if uid in cfg.owner_ids or uid in bot_admins or uid in da_co:
                continue
            if await _dem_nhom_chung(context, uid, nhom) >= toi_thieu:
                await db.add_fwd_whitelist(GLOBAL, uid)
                them.append(f"• {html.escape(ten or str(uid))} (<code>{uid}</code>)")
        _invalidate_rules(context)
        try:
            await q.edit_message_reply_markup(reply_markup=None)
            await q.message.reply_html(
                f"✅ Đã thêm <b>{len(them)}</b> acc seeding cho mọi nhóm:\n"
                + "\n".join(them[:30])
                + (f"\n<i>...và {len(them) - 30} acc nữa</i>" if len(them) > 30 else "")
                if them else "Không có acc nào đủ điều kiện."
            )
        except TelegramError:
            pass
        return
    elif data.startswith("seed:") or data.startswith("blk:"):
        # Nút trên tin chuyển tiếp: thêm thẳng vào danh sách, phạm vi GLOBAL
        # (mọi nhóm) vì bấm từ chat riêng.
        loai, uid = data.split(":", 1)
        try:
            uid = int(uid)
        except ValueError:
            await q.answer("ID không hợp lệ", show_alert=True)
            return
        if loai == "seed":
            await db.add_fwd_whitelist(GLOBAL, uid)
            xong = "Đã thêm làm acc seeding (mọi nhóm)"
        else:
            await db.add_blacklist(GLOBAL, uid)
            xong = "Đã chặn cứng ở mọi nhóm"
        _invalidate_rules(context)
        await q.answer(xong)
        try:
            await q.edit_message_reply_markup(reply_markup=None)
            await q.message.reply_html(f"✅ {xong}: <code>{uid}</code>")
        except TelegramError:
            pass
        return
    elif data == "congtac":
        co = await control.all_flags(db, cfg)
        await q.answer()
        try:
            await q.edit_message_text(
                "⚙️ <b>Bật/tắt chức năng</b>\n\n"
                "Bấm để đảo trạng thái. Có hiệu lực ngay, không cần khởi động lại.",
                parse_mode="HTML", reply_markup=_congtac_keyboard(co),
            )
        except TelegramError:
            pass
        return
    elif data.startswith("cong:"):
        ten = data.split(":", 1)[1]
        if ten in control.CONG_TAC:
            moi = not await control.get_flag(db, cfg, ten)
            await control.set_flag(db, ten, moi)
            _invalidate_rules(context)
            if not moi and ten in ("captcha", "captcha_tu_dong"):
                await _captcha_tha_het(context)
            await q.answer(f"{control.CONG_TAC[ten]}: {'BẬT' if moi else 'TẮT'}")
            try:
                await q.edit_message_reply_markup(
                    reply_markup=_congtac_keyboard(await control.all_flags(db, cfg))
                )
            except TelegramError:
                pass
        else:
            await q.answer()
        return
    elif data == "undo":
        ket_qua = await _undo_last(context)
        await q.answer("Đã gỡ" if "Đã gỡ" in ket_qua else "Không gỡ được", show_alert=False)
        try:
            await q.message.reply_html(ket_qua)
        except TelegramError:
            pass
        return

    await q.answer(thong_bao)
    # Vẽ lại bảng cho khớp trạng thái mới.
    dang_ngung, _ = await control.is_paused(db)
    hien_tai = await control.effective_action(db, cfg)
    try:
        await q.edit_message_text(
            await _panel_text(context),
            parse_mode="HTML",
            reply_markup=_panel_keyboard(dang_ngung, hien_tai),
        )
    except TelegramError:
        pass  # nội dung không đổi thì Telegram báo lỗi, bỏ qua


def _clean_phone(raw: str) -> str:
    return re.sub(r"[\s.\-()]", "", raw.strip())


async def cmd_addphone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/add_phone <số> — cho phép số điện thoại này xuất hiện."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    raws = " ".join(context.args or []).replace(",", " ").split()
    so = [s for s in (_clean_phone(r) for r in raws) if s]
    if not so:
        await _quiet_reply(
            update, context,
            "Dùng: <code>/add_phone 0912345678</code>\n"
            "Nhiều số: <code>/add_phone 0912345678, 0987654321</code>\n\n"
            "Mọi số KHÔNG có trong danh sách sẽ bị chặn.",
        )
        return
    db = _db(context)
    for s in so:
        await db.add_phone(scope, s)
    listed = ", ".join(f"<code>{html.escape(s)}</code>" for s in so)
    await _quiet_reply(update, context, f"✅ Cho phép {listed} ở {_scope_label(scope)}.")


async def cmd_delphone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/delete_phone <số> — bỏ số khỏi danh sách được phép."""
    if not await _require_admin(update, context):
        return
    scope = _write_scope(update)
    raws = " ".join(context.args or []).replace(",", " ").split()
    so = [s for s in (_clean_phone(r) for r in raws) if s]
    if not so:
        await _quiet_reply(update, context, "Dùng: <code>/delete_phone 0912345678</code>")
        return
    db = _db(context)
    bo = [s for s in so if await db.remove_phone(scope, s)]
    await _quiet_reply(
        update, context,
        f"Đã bỏ {', '.join(f'<code>{s}</code>' for s in bo)}." if bo
        else f"Không có số nào trong {_scope_label(scope)}.",
    )


async def cmd_phones(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/list_phones — danh sách số điện thoại được phép."""
    if not await _require_admin(update, context):
        return
    db = _db(context)
    msg = update.effective_message
    chung = await db.get_phones_own(GLOBAL)
    khoi = f"<b>Cho phép ở mọi nhóm</b> ({len(chung)}):\n" + (
        "\n".join(f"• <code>{s}</code>" for s in sorted(chung)) or "  (trống)"
    )
    if msg.chat.type != ChatType.PRIVATE:
        rieng = await db.get_phones_own(msg.chat_id)
        khoi += f"\n\n<b>Riêng nhóm này</b> ({len(rieng)}):\n" + (
            "\n".join(f"• <code>{s}</code>" for s in sorted(rieng)) or "  (trống)"
        )
    cfg_so = ", ".join(f"<code>{s}</code>" for s in sorted(_cfg(context).allowed_phones))
    khoi += f"\n\n<b>Từ file cấu hình</b>: {cfg_so or '(trống)'}"
    khoi += (
        f"\n\nChặn số lạ: <code>{_cfg(context).block_phones}</code> "
        "(đổi bằng BLOCK_PHONES trong .env)"
    )
    await _quiet_reply(update, context, khoi)


# ---------------------------------------------------------------------------
# Quét lại và đuổi người đã bị ban khỏi mọi nhóm — /purge_all
# ---------------------------------------------------------------------------


async def _chay_quet_lai(context: ContextTypes.DEFAULT_TYPE, chat_id: int, msg_id: int) -> None:
    """Đuổi mọi người từng bị ban khỏi tất cả nhóm. Chạy nền, báo tiến độ.

    Đây là việc dài (hàng nghìn lệnh gọi API) nên phải:
      * bỏ qua cặp (người, nhóm) đã ban rồi - đỡ được vài trăm lệnh
      * giới hạn số lệnh chạy cùng lúc, tránh đụng trần tốc độ của Telegram
      * sửa lại chính tin nhắn tiến độ thay vì gửi tin mới
      * dừng được giữa chừng bằng /stop_purge
    """
    bd = context.application.bot_data
    db = _db(context)
    cfg = _cfg(context)
    nhom = await _managed_groups(context)
    da_ban = await db.banned_pairs()          # {(chat_id, user_id)} đã ban rồi
    nguoi = await db.banned_user_ids()
    if not nhom or not nguoi:
        await context.bot.edit_message_text(
            "Không có gì để quét.", chat_id=chat_id, message_id=msg_id
        )
        bd.pop("quet_dang_chay", None)
        return

    # Người của mình ở từng nhóm - admin, seeding, trusted - tha hết. Quét
    # lại là lấy danh sách "từng bị ban" ra đuổi; acc seeding từng bị ban oan
    # mà không tha ở đây là đuổi họ khỏi cả 20 nhóm một lượt.
    admin_nhom: dict[int, set[int]] = {}
    for gid in nhom:
        rules = await _chat_rules(gid, context)
        admin_nhom[gid] = set(await _admin_ids(gid, context)) | rules.seeding
    seeding_moi_nhom = set(await db.get_fwd_whitelist(GLOBAL))
    nguoi = [u for u in nguoi if u not in seeding_moi_nhom and u not in cfg.owner_ids]

    tong = len(nguoi)
    gioi_han = asyncio.Semaphore(4)
    duoi_duoc = 0
    da_xet = 0
    bat_dau = time.monotonic()

    async def lam_mot(uid: int) -> int:
        nonlocal duoi_duoc
        so = 0
        for gid in nhom:
            if bd.get("quet_dung"):
                return so
            if (gid, uid) in da_ban or uid in admin_nhom.get(gid, ()):
                continue
            if await db.is_trusted(gid, uid):
                continue
            async with gioi_han:
                try:
                    await context.bot.ban_chat_member(gid, uid, revoke_messages=True)
                    await db.forget_member(gid, uid)
                    so += 1
                except TelegramError:
                    pass
        duoi_duoc += so
        return so

    for i, uid in enumerate(nguoi, 1):
        if bd.get("quet_dung"):
            break
        await lam_mot(uid)
        da_xet = i
        # Cập nhật tiến độ mỗi 15 người, đủ để thấy chạy mà không spam API.
        if i % 15 == 0 or i == tong:
            phut = (time.monotonic() - bat_dau) / 60
            con = (phut / i) * (tong - i) if i else 0
            o = 20 * i // tong
            try:
                await context.bot.edit_message_text(
                    f"🧹 <b>Đang quét lại</b>\n"
                    f"<code>[{'█' * o}{'░' * (20 - o)}]</code> {i * 100 // tong}%\n"
                    f"Đã xét: <b>{i}</b>/{tong} người\n"
                    f"Đã đuổi thêm: <b>{duoi_duoc}</b> lượt\n"
                    f"Còn khoảng {con:.0f} phút\n\n"
                    f"Dừng giữa chừng: /stop_purge",
                    chat_id=chat_id, message_id=msg_id, parse_mode="HTML",
                )
            except TelegramError:
                pass

    bd.pop("quet_dang_chay", None)
    dung_som = bd.pop("quet_dung", False)
    phut = (time.monotonic() - bat_dau) / 60
    try:
        await context.bot.edit_message_text(
            ("⏹ <b>Đã dừng giữa chừng</b>\n" if dung_som else "✅ <b>Quét xong</b>\n")
            + f"Đã xét <b>{da_xet}</b>/{tong} người trong {phut:.0f} phút.\n"
            f"Đuổi thêm <b>{duoi_duoc}</b> lượt khỏi các nhóm họ còn sót lại.",
            chat_id=chat_id, message_id=msg_id, parse_mode="HTML",
        )
    except TelegramError:
        pass
    log.info("Quét lại xong: %d/%d người, đuổi thêm %d lượt.", da_xet, tong, duoi_duoc)


async def cmd_quetlai(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/purge_all — đuổi mọi người từng bị ban khỏi tất cả nhóm đang quản lý."""
    if not _require_owner(update, context):
        try:
            await update.effective_message.delete()
        except TelegramError:
            pass
        return
    bd = context.application.bot_data
    if bd.get("quet_dang_chay"):
        await _quiet_reply(update, context, "Đang quét rồi. Dừng bằng /stop_purge.")
        return

    db = _db(context)
    nguoi = await db.banned_user_ids()
    nhom = await _managed_groups(context)
    if not nguoi or not nhom:
        await _quiet_reply(update, context, "Chưa có ai bị ban, hoặc chưa đăng ký nhóm nào.")
        return

    # Xác nhận trước: đây là việc dài và không có nút hoàn tác.
    if not context.args or context.args[0].lower() not in ("ok", "dongy", "yes"):
        con_lai = len(nguoi) * len(nhom) - len(await db.banned_pairs())
        await _quiet_reply(
            update, context,
            f"🧹 <b>Quét lại và đuổi hết</b>\n\n"
            f"Sẽ xét <b>{len(nguoi)}</b> người từng bị ban, trên <b>{len(nhom)}</b> nhóm.\n"
            f"Tối đa khoảng <b>{max(con_lai, 0):,}</b> lệnh, mất chừng "
            f"<b>{max(con_lai, 0) / 600:.0f}-{max(con_lai, 0) / 300:.0f} phút</b>.\n\n"
            f"Người là admin nhóm sẽ được tha.\n"
            f"Việc này <b>không hoàn tác được</b>.\n\n"
            f"Chắc chắn thì gõ: <code>/purge_all ok</code>".replace(",", "."),
        )
        return

    bd["quet_dang_chay"] = True
    bd["quet_dung"] = False
    msg = await update.effective_message.reply_html("🧹 Bắt đầu quét lại...")
    asyncio.create_task(_chay_quet_lai(context, msg.chat_id, msg.message_id))


async def cmd_dungquet(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/stop_purge — dừng việc quét lại đang chạy."""
    if not _require_owner(update, context):
        return
    bd = context.application.bot_data
    if not bd.get("quet_dang_chay"):
        await _quiet_reply(update, context, "Không có việc quét nào đang chạy.")
        return
    bd["quet_dung"] = True
    await _quiet_reply(update, context, "Đang dừng... đợi lệnh hiện tại xong.")


# ---------------------------------------------------------------------------
# Nhận diện acc seeding — /scan_accounts
# ---------------------------------------------------------------------------

CO_TRONG_NHOM = frozenset({
    ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR,
    ChatMemberStatus.OWNER, ChatMemberStatus.RESTRICTED,
})


async def _dem_nhom_chung(
    context: ContextTypes.DEFAULT_TYPE, uid: int, nhom: list[int]
) -> int:
    """Người này đang ở bao nhiêu nhóm trong số nhóm bot quản lý."""
    gioi_han = asyncio.Semaphore(6)
    dem = 0

    async def hoi(gid: int) -> None:
        nonlocal dem
        async with gioi_han:
            try:
                tv = await context.bot.get_chat_member(gid, uid)
                if tv.status in CO_TRONG_NHOM:
                    dem += 1
            except TelegramError:
                pass

    await asyncio.gather(*(hoi(g) for g in nhom))
    return dem


async def _van_ban_starters(context: ContextTypes.DEFAULT_TYPE) -> tuple[str, list[int]]:
    """Ai đã bấm Start với bot, kèm ID để copy. Trả về (văn bản, ID chưa là seeding).

    Khác /scan_accounts: không gọi Telegram đếm nhóm chung, nên hiện ngay.
    Kẻ spam không bao giờ bấm Start với bot chống spam, nên danh sách này gần
    như chỉ gồm người của mình - đủ để thêm thẳng làm seeding.
    """
    db, cfg = _db(context), _cfg(context)
    st = await db.get_starters()
    da_co = set(await db.get_fwd_whitelist(GLOBAL))
    bo_qua = set(cfg.owner_ids) | await _bot_admin_ids(context)
    dong, moi = [], []
    for uid, ten, tag, _ts in st:
        if uid in bo_qua:
            continue
        if uid not in da_co:
            moi.append(uid)
        dong.append(
            f"{'✅' if uid in da_co else '▫️'} <code>{uid}</code> "
            f"{html.escape((ten or '')[:24])}{(' @' + tag) if tag else ''}"
        )
    if not dong:
        return (
            "Chưa ai bấm Start với bot.\n\n"
            "Bảo từng acc seeding mở chat riêng với bot rồi bấm <b>Start</b> "
            "(chỉ một lần) - quay lại đây là thấy ID.", [],
        )
    chu = (
        f"👥 <b>Đã bấm Start</b> ({len(dong)}) — ✅ đã là seeding\n"
        + "\n".join(dong[:60])
        + (f"\n<i>...còn {len(dong) - 60} acc nữa</i>" if len(dong) > 60 else "")
    )
    if moi:
        chu += (
            f"\n\n<b>ID chưa là seeding</b> ({len(moi)}) — bấm để copy:\n"
            f"<code>{', '.join(map(str, moi))}</code>"
        )
    return chu, moi


async def cmd_starters(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/starters — ai đã bấm Start với bot, kèm ID để copy vào whitelist."""
    if not await _require_admin(update, context):
        return
    chu, moi = await _van_ban_starters(context)
    nut = None
    if moi:
        nut = InlineKeyboardMarkup([[InlineKeyboardButton(
            f"➕ Thêm cả {len(moi)} acc làm seeding", callback_data="m:seedall"
        )]])
    try:
        await update.effective_message.reply_html(chu, reply_markup=nut)
    except TelegramError as exc:
        log.warning("Không hiện được danh sách Start: %s", exc)


async def cmd_scan_accounts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/scan_accounts [số nhóm tối thiểu] — tìm acc seeding của mình.

    Cách hoạt động: mọi acc đã bấm Start với bot đều được ghi lại. Kẻ spam
    không bao giờ làm việc đó, nên danh sách này gần như chỉ gồm người của
    mình. Đếm thêm số nhóm chung để chắc chắn: acc có mặt ở gần hết các nhóm
    thì đúng là acc seeding.
    """
    if not await _require_admin(update, context):
        return
    db = _db(context)
    cfg = _cfg(context)
    nhom = await _managed_groups(context)
    if not nhom:
        await _quiet_reply(update, context, "Chưa đăng ký nhóm nào. Dùng /set_group")
        return

    starters = await db.get_starters()
    # Bỏ owner và bot admin - họ đã có quyền, không cần vào danh sách seeding.
    bot_admins = await _bot_admin_ids(context)
    ung_vien = [s for s in starters if s[0] not in cfg.owner_ids and s[0] not in bot_admins]
    if not ung_vien:
        await _quiet_reply(
            update, context,
            "Chưa có acc nào bấm Start với bot.\n\n"
            "Bảo từng acc seeding mở chat riêng với bot rồi bấm <b>Start</b> "
            "(chỉ một lần). Sau đó gõ lại lệnh này là thấy hết.",
        )
        return

    toi_thieu = len(nhom) * 2 // 3          # mặc định: ở ít nhất 2/3 số nhóm
    if context.args:
        try:
            toi_thieu = max(1, int(context.args[0]))
        except ValueError:
            pass

    cho = await update.effective_message.reply_html(
        f"🔎 Đang kiểm tra <b>{len(ung_vien)}</b> acc trên <b>{len(nhom)}</b> nhóm..."
    )

    da_co = await db.get_fwd_whitelist(GLOBAL)
    ket: list[tuple[int, str, str, int]] = []
    for uid, ten, tag, _ts in ung_vien:
        ket.append((uid, ten, tag, await _dem_nhom_chung(context, uid, nhom)))
    ket.sort(key=lambda x: -x[3])

    dat = [k for k in ket if k[3] >= toi_thieu and k[0] not in da_co]
    dong = []
    for uid, ten, tag, so in ket:
        dau = "✅" if uid in da_co else ("⭐" if so >= toi_thieu else "▫️")
        ten_hien = html.escape(ten or str(uid))
        dong.append(
            f"{dau} {ten_hien}{f' @{tag}' if tag else ''} <code>{uid}</code>"
            f" — <b>{so}</b>/{len(nhom)} nhóm"
        )

    nut = None
    if dat:
        nut = InlineKeyboardMarkup([[InlineKeyboardButton(
            f"➕ Thêm {len(dat)} acc (≥{toi_thieu} nhóm) làm seeding",
            callback_data=f"p:seedall:{toi_thieu}",
        )]])

    try:
        await cho.edit_text(
            f"🔎 <b>Acc đã bấm Start</b> ({len(ket)})\n"
            f"Ngưỡng: từ <b>{toi_thieu}</b>/{len(nhom)} nhóm trở lên\n\n"
            + "\n".join(dong[:40])
            + (f"\n\n<i>...còn {len(dong) - 40} acc nữa</i>" if len(dong) > 40 else "")
            + "\n\n✅ đã là seeding · ⭐ đủ điều kiện · ▫️ ít nhóm\n"
            + ("Bấm nút dưới để thêm hàng loạt." if dat else "Không có acc mới nào đủ điều kiện.")
            + f"\n\nĐổi ngưỡng: <code>/scan_accounts 5</code>",
            parse_mode="HTML", reply_markup=nut,
        )
    except TelegramError as exc:
        log.warning("Không hiện được kết quả quét: %s", exc)


async def cmd_setgroup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/set_group — quản lý danh sách nhóm (chỉ owner, trong chat riêng).

    /set_group                      → xem danh sách
    /set_group -100111 -100222      → đặt lại toàn bộ danh sách
    /set_group add -100333          → thêm
    /set_group del -100333          → bỏ
    """
    msg = update.effective_message
    if msg is None:
        return
    # Gõ trong nhóm: tiện lợi — tự thêm chính nhóm đó vào danh sách.
    in_group = msg.chat.type != ChatType.PRIVATE
    if not _require_owner(update, context):
        try:
            await msg.delete()
        except TelegramError:
            pass
        return

    db = _db(context)
    args = context.args or []

    if in_group and not args:
        groups = await _managed_groups(context)
        if msg.chat_id not in groups:
            groups.append(msg.chat_id)
            await db.set_setting("home_group", ",".join(str(g) for g in groups))
            await _quiet_reply(update, context, f"✅ Đã thêm nhóm này (<code>{msg.chat_id}</code>).")
        else:
            await _quiet_reply(update, context, "Nhóm này đã có trong danh sách.")
        return

    if not args:
        await _show_groups(update, context)
        return

    sub = args[0].lower()
    groups = await _managed_groups(context)

    if sub in ("add", "them", "thêm", "del", "remove", "xoa", "xoá"):
        raw_ids = args[1:] or ([str(msg.chat_id)] if in_group else [])
        ids: list[int] = []
        for r in raw_ids:
            try:
                ids.append(int(r))
            except ValueError:
                continue
        if not ids:
            await _quiet_reply(update, context, "Thiếu chat_id. VD: <code>/set_group add -100111</code>")
            return
        if sub in ("add", "them", "thêm"):
            added = [i for i in ids if i not in groups]
            groups.extend(added)
            note = f"Đã thêm {len(added)} nhóm." if added else "Các nhóm này đã có sẵn."
        else:
            before = len(groups)
            groups = [g for g in groups if g not in ids]
            note = f"Đã bỏ {before - len(groups)} nhóm."
        await db.set_setting("home_group", ",".join(str(g) for g in groups))
        await _quiet_reply(update, context, f"{note}\nCòn lại: <b>{len(groups)}</b> nhóm.")
        return

    # Đặt lại toàn bộ danh sách: /set_group -100111 -100222 -100333
    ids = []
    for r in args:
        try:
            ids.append(int(r))
        except ValueError:
            await _quiet_reply(
                update, context,
                f"<code>{html.escape(r)}</code> không phải chat_id hợp lệ (dạng -100...).",
            )
            return
    await db.set_setting("home_group", ",".join(str(i) for i in ids))
    listed = "\n".join(f"• <code>{i}</code>" for i in ids)
    await _quiet_reply(update, context, f"✅ Đang quản lý {len(ids)} nhóm:\n{listed}")


# ---------------------------------------------------------------------------
# Bot tự rời nhóm — /leave
# ---------------------------------------------------------------------------


async def _ten_nhom(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> str:
    """Tên nhóm đã thoát HTML, để hiện cạnh chat_id."""
    try:
        g = await context.bot.get_chat(chat_id)
        return html.escape(g.title or "?")
    except TelegramError:
        return "<i>không truy cập được</i>"


async def _roi_nhom(chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> str | None:
    """Rời một nhóm rồi bỏ nó khỏi danh sách quản lý. Trả về lỗi, None là xong.

    Dữ liệu của nhóm (từ cấm, seeding...) vẫn giữ trong DB như khi bị kick -
    thêm bot vào lại là dùng tiếp được.
    """
    try:
        await context.bot.leave_chat(chat_id)
    except Forbidden:
        # Bot vốn không còn trong nhóm. Coi như đã rời, chỉ còn việc dọn danh sách.
        pass
    except TelegramError as exc:
        return str(exc)
    await _drop_group(chat_id, context, "owner cho rời bằng /leave")
    return None


async def cmd_leave(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/leave — bot tự rời nhóm (chỉ owner).

    Trong nhóm:  /leave               → rời chính nhóm đó
    Nhắn riêng:  /leave               → xem danh sách nhóm kèm chat_id
                 /leave -100111       → hỏi lại cho chắc
                 /leave -100111 ok    → rời (ghi được nhiều chat_id một lúc)
    """
    msg = update.effective_message
    if msg is None:
        return
    if not _require_owner(update, context):
        try:
            await msg.delete()
        except TelegramError:
            pass
        return

    args = context.args or []

    if msg.chat.type != ChatType.PRIVATE:
        # Không nhắn gì ra nhóm: xoá lệnh, rời, rồi báo kết quả qua chat riêng.
        # Không hỏi lại - gõ ở nhóm nào thì nhóm đó đã quá rõ.
        try:
            await msg.delete()
        except TelegramError:
            pass
        ten = html.escape(msg.chat.title or str(msg.chat_id))
        if any(a.lower() != "ok" for a in args):
            # /leave -100222 gõ trong nhóm khác: không đoán ý, kẻo rời nhầm nhóm.
            bao = (
                f"Trong nhóm chỉ gõ <code>/leave</code> trần để rời chính nhóm đó "
                f"(<b>{ten}</b> chưa bị rời).\n"
                "Muốn rời nhóm khác thì nhắn ở đây: <code>/leave &lt;chat_id&gt;</code>"
            )
        else:
            loi = await _roi_nhom(msg.chat_id, context)
            bao = (
                f"✅ Đã rời nhóm <b>{ten}</b> (<code>{msg.chat_id}</code>)."
                if loi is None else
                f"⚠️ Không rời được nhóm <b>{ten}</b>: {html.escape(loi)}"
            )
        try:
            await context.bot.send_message(update.effective_user.id, bao, parse_mode="HTML")
        except TelegramError as exc:
            log.debug("Không báo được kết quả /leave cho owner: %s", exc)
        return

    chac = False
    ids: list[int] = []
    for r in args:
        if r.lower() == "ok":
            chac = True
            continue
        try:
            cid = int(r)
        except ValueError:
            cid = 0
        # chat_id của nhóm luôn âm; số dương là ID người dùng.
        if cid >= 0:
            await _quiet_reply(
                update, context,
                f"<code>{html.escape(r)}</code> không phải chat_id hợp lệ (dạng -100...).",
            )
            return
        if cid not in ids:
            ids.append(cid)

    if not ids:
        groups = await _managed_groups(context)
        lines = [f"• <code>{g}</code> — {await _ten_nhom(g, context)}" for g in groups]
        await _quiet_reply(
            update, context,
            (f"<b>Nhóm đang quản lý</b> ({len(groups)}):\n" + "\n".join(lines) + "\n\n"
             if groups else "")
            + "<code>/leave &lt;chat_id&gt;</code> — bot rời nhóm đó.\n"
            "Hoặc gõ <code>/leave</code> ngay trong nhóm muốn rời.",
        )
        return

    lines = [f"• <code>{i}</code> — {await _ten_nhom(i, context)}" for i in ids]
    if not chac:
        await _quiet_reply(
            update, context,
            f"⚠️ Bot sẽ rời <b>{len(ids)}</b> nhóm:\n" + "\n".join(lines) + "\n\n"
            "Rời rồi bot không tự vào lại được — phải có người thêm lại và cấp "
            "quyền admin. Dữ liệu của nhóm (từ cấm, seeding...) vẫn giữ.\n\n"
            f"Chắc chắn thì gõ: <code>/leave {' '.join(str(i) for i in ids)} ok</code>",
        )
        return

    xong: list[str] = []
    hong: list[str] = []
    for i, dong in zip(ids, lines):
        loi = await _roi_nhom(i, context)
        if loi is None:
            xong.append(dong)
        else:
            hong.append(f"{dong}: {html.escape(loi)}")
    text = ""
    if xong:
        text += f"✅ Đã rời <b>{len(xong)}</b> nhóm:\n" + "\n".join(xong) + "\n\n"
    if hong:
        text += "⚠️ Không rời được:\n" + "\n".join(hong) + "\n\n"
    text += f"Còn lại: <b>{len(await _managed_groups(context))}</b> nhóm."
    await _quiet_reply(update, context, text)


async def on_forward_private(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Chuyển tiếp tin của ai đó cho bot (chat riêng) -> hiện ID kèm nút thêm.

    Đây là cách nhanh nhất để lấy ID acc seeding: khỏi bắt từng acc bấm Start
    rồi gõ /id rồi copy số. Chỉ cần chuyển tiếp một tin bất kỳ của họ.
    """
    msg = update.effective_message
    if msg is None or msg.chat.type != ChatType.PRIVATE:
        return
    user = update.effective_user
    if user is None:
        return
    cfg = _cfg(context)
    if user.id not in cfg.owner_ids and not await _db(context).is_bot_admin(user.id):
        return

    goc = msg.forward_origin
    nguoi = getattr(goc, "sender_user", None) if goc else None
    if nguoi is None:
        # Người gửi bật "ẩn tài khoản khi chuyển tiếp" thì Telegram không kèm ID.
        ten_an = getattr(goc, "sender_user_name", None) if goc else None
        ten_kenh = getattr(getattr(goc, "chat", None), "title", None) if goc else None
        if ten_an or ten_kenh:
            await _quiet_reply(
                update, context,
                f"Tin này từ <b>{html.escape(ten_an or ten_kenh)}</b> nhưng "
                "Telegram không kèm ID — họ đã bật ẩn tài khoản khi bị chuyển tiếp.\n\n"
                "Cách khác: reply vào tin của họ ngay trong nhóm rồi gõ "
                "<code>/add_user</code>.",
            )
        return

    ten = html.escape(nguoi.full_name or str(nguoi.id))
    tag = f"\n@{nguoi.username}" if nguoi.username else ""
    nut = InlineKeyboardMarkup([[
        InlineKeyboardButton("➕ Acc seeding", callback_data=f"p:seed:{nguoi.id}"),
        InlineKeyboardButton("⛔ Chặn cứng", callback_data=f"p:blk:{nguoi.id}"),
    ]])
    try:
        await msg.reply_html(
            f"👤 <b>{ten}</b>{tag}\nID: <code>{nguoi.id}</code>\n\n"
            "Bấm nút để thêm thẳng, khỏi copy số.",
            reply_markup=nut,
        )
    except TelegramError as exc:
        log.warning("Không trả lời được tin chuyển tiếp: %s", exc)


# ---------------------------------------------------------------------------
# Giờ mở / đóng nhóm (xem group_hours.py)
# ---------------------------------------------------------------------------

_GIO_KHOA = ("gio:on", "gio:mo", "gio:dong", "gio:bo")


async def _doc_lich(db: Storage) -> group_hours.Lich:
    return group_hours.Lich.tu_cai_dat({k: await db.get_setting(k) for k in _GIO_KHOA})


async def _luu_lich(db: Storage, lich: group_hours.Lich) -> None:
    for k, v in lich.ra_cai_dat().items():
        await db.set_setting(k, v)


def _gio_len_lich(job_queue, lich: group_hours.Lich) -> None:
    """Đặt (lại) job hằng ngày: hỏi trước giờ đóng/mở HOI_TRUOC_PHUT phút.

    Gọi lúc khởi động và mỗi lần đổi lịch. Nếu lúc đó đang trong khoảng 10 phút
    trước giờ (VPS tự cập nhật đúng 22:55, hay owner vừa đặt giờ) thì job hôm
    nay đã lỡ: hỏi - hoặc nối lại câu hỏi đang dở - sau vài giây.
    """
    if job_queue is None:
        return
    luc = group_hours.now()
    for viec in (group_hours.MO, group_hours.DONG):
        for ten in (f"gio:{viec}", f"gio:ngay:{viec}", f"gio:lam:{viec}"):
            for job in job_queue.get_jobs_by_name(ten):
                job.schedule_removal()
        if not lich.bat:
            continue
        hm = lich.gio(viec)
        job_queue.run_daily(
            _gio_den, group_hours.as_time(group_hours.gio_hoi(hm)), data=viec, name=f"gio:{viec}"
        )
        if group_hours.lan_toi(hm, luc) - luc <= timedelta(minutes=group_hours.HOI_TRUOC_PHUT):
            # 10 giây chứ không 0: lúc khởi động hàng đợi job chưa chạy, hẹn sát
            # quá thì bị coi là lỡ giờ và bỏ qua.
            job_queue.run_once(_gio_den, 10, data=viec, name=f"gio:ngay:{viec}")


async def _doi_quyen(
    context: ContextTypes.DEFAULT_TYPE, viec: str, nhom: list[int],
) -> tuple[list[int], list[tuple[int, str]]]:
    """Đặt quyền thành viên (đóng/mở) cho từng nhóm. Trả về (xong, [(nhóm, lỗi)])."""
    quyen = group_hours.QUYEN[viec]
    cache = context.application.bot_data.setdefault("quyen_nhom", {})
    gioi_han = asyncio.Semaphore(5)
    xong: list[int] = []
    loi: list[tuple[int, str]] = []

    async def doi(gid: int) -> None:
        async with gioi_han:
            try:
                # Đặt lại đúng quyền đang có là vô hại, thử lại không sợ trùng.
                # Quyền tách riêng từng loại: không thì Telegram tự suy "gửi
                # ảnh" ra cả nhạc, file... - mở ra nhiều hơn nhóm muốn.
                await _thu_lai_mot_lan(lambda: context.bot.set_chat_permissions(
                    gid, quyen, use_independent_chat_permissions=True,
                ))
            except TelegramError as exc:
                # "Chat_not_modified": nhóm vốn đã đúng trạng thái đó - coi là xong.
                if "not modified" not in str(exc).lower().replace("_", " "):
                    loi.append((gid, str(exc)))
                    log.warning("Không %s được nhóm %s: %s", group_hours.TEN[viec], gid, exc)
                    return
            # Captcha trả quyền theo bản lưu tạm này - phải đọc lại.
            cache.pop(gid, None)
            xong.append(gid)

    await asyncio.gather(*(doi(g) for g in nhom))
    return xong, loi


async def _gio_lam_kq(
    context: ContextTypes.DEFAULT_TYPE, viec: str, nhom: list[int] | None, boi: str,
    *, ghi_cuoi: bool | None = None,
) -> tuple[str, int, list[tuple[str, str]]]:
    """Đóng/mở thật, ghi bot logs. Trả về (câu báo kết quả, số nhóm xong, lỗi).

    nhom=None: mọi nhóm theo lịch. ghi_cuoi: có ghi làm "lần đóng/mở gần nhất"
    của lịch không - mặc định chỉ khi đóng/mở cả lịch, đóng riêng một nhóm thì không.
    """
    db = _db(context)
    if ghi_cuoi is None:
        ghi_cuoi = nhom is None
    if nhom is None:
        nhom = (await _doc_lich(db)).nhom(await _managed_groups(context))
    if not nhom:
        return f"Không có nhóm nào để {group_hours.TEN[viec]}.", 0, []
    xong, loi = await _doi_quyen(context, viec, nhom)
    chi_tiet = [
        (f"{await _ten_nhom(g, context)} (<code>{g}</code>)", log_channels.ban_error_hint(e))
        for g, e in loi[:10]
    ] + [(f"<code>{g}</code>", log_channels.ban_error_hint(e)) for g, e in loi[10:]]
    if len(nhom) == 1 and xong:
        # Một nhóm thì ghi luôn tên nhóm, "Đã đóng 1 nhóm" không nói được là nhóm nào.
        boi = f"{await _ten_nhom(nhom[0], context)} · {boi}"
    chu = group_hours.ket_qua(viec, xong=len(xong), loi=chi_tiet, boi=boi)
    if xong and ghi_cuoi:
        await db.set_setting("gio:cuoi", f"{viec}:{int(time.time())}")
    log.info("%s %d/%d nhóm (%s)", group_hours.TEN[viec].capitalize(), len(xong), len(nhom), boi)
    await _send_log(context, log_channels.BOT, chu)
    return chu, len(xong), chi_tiet


async def _gio_lam(
    context: ContextTypes.DEFAULT_TYPE, viec: str, nhom: list[int] | None, boi: str,
    *, ghi_cuoi: bool | None = None,
) -> str:
    """Như _gio_lam_kq, chỉ lấy câu báo kết quả."""
    return (await _gio_lam_kq(context, viec, nhom, boi, ghi_cuoi=ghi_cuoi))[0]


async def _nhom_gio(context: ContextTypes.DEFAULT_TYPE, gids: list[int]) -> list[menu.NhomGio]:
    """Tên + đang đóng/mở của từng nhóm, cho màn hình chọn nhóm. Hỏi song song."""
    lich = await _doc_lich(_db(context))
    gioi_han = asyncio.Semaphore(8)

    async def mot(gid: int) -> menu.NhomGio:
        async with gioi_han:
            try:
                chat = await context.bot.get_chat(gid)
                ten, dong = chat.title or str(gid), group_hours.is_closed(chat.permissions)
            except TelegramError:
                ten, dong = str(gid), None
        return menu.NhomGio(gid, ten, dong, gid not in lich.bo)

    return list(await asyncio.gather(*(mot(g) for g in gids)))


async def _gio_tin(db: Storage, viec: str) -> list[tuple[int, int]]:
    """Các tin hỏi (chat, message_id) của câu hỏi mới nhất. Lưu DB: khởi động lại không mất."""
    out = []
    for p in (await db.get_setting(f"gio:tin:{viec}") or "").split(","):
        c, _, m = p.partition(":")
        with contextlib.suppress(ValueError):
            out.append((int(c), int(m)))
    return out


async def _gio_luu_tin(db: Storage, viec: str, tin: list[tuple[int, int]]) -> None:
    await db.set_setting(f"gio:tin:{viec}", ",".join(f"{c}:{m}" for c, m in tin))


async def _gio_kiem_db(db: Storage, viec: str, ts: int) -> str | None:
    if await db.get_setting(f"gio:xong:{viec}") == str(ts):
        return "Đã xử lý rồi."
    moi_nhat = await db.get_setting(f"gio:hoi:{viec}")
    if (moi_nhat and moi_nhat != str(ts)) or time.time() - ts > group_hours.NUT_HET_HAN:
        return "Câu hỏi này đã cũ."
    return None


async def _gio_kiem(context: ContextTypes.DEFAULT_TYPE, viec: str, ts: int) -> str | None:
    """Câu hỏi (viec, ts) còn trả lời được không (không giành). None = được."""
    if (viec, ts) in context.application.bot_data.setdefault("gio_dang", set()):
        return "Đã xử lý rồi."
    return await _gio_kiem_db(_db(context), viec, ts)


async def _gio_chot(context: ContextTypes.DEFAULT_TYPE, viec: str, ts: int) -> str | None:
    """Giành quyền xử lý dứt điểm câu hỏi (viec, ts). None = được làm; không thì lý do.

    Hai owner bấm cùng lúc, hay owner bấm đúng lúc tới giờ: chỉ một bên được
    làm. Lưu cả vào DB để bot khởi động lại giữa chừng vẫn nhớ câu hỏi nào đã
    xử lý, nút nào đã cũ.
    """
    dang = context.application.bot_data.setdefault("gio_dang", set())
    if (viec, ts) in dang:
        return "Đã xử lý rồi."
    dang.add((viec, ts))   # giành chỗ TRƯỚC mọi lệnh await
    db = _db(context)
    ly_do = await _gio_kiem_db(db, viec, ts)
    if ly_do:
        dang.discard((viec, ts))   # không giành được thì trả chỗ, kẻo báo sai lý do lần sau
        return ly_do
    await db.set_setting(f"gio:xong:{viec}", str(ts))
    return None


async def _gio_sua_cau_hoi(
    context: ContextTypes.DEFAULT_TYPE, viec: str, chu: str, kb: InlineKeyboardMarkup | None = None,
) -> None:
    """Sửa câu hỏi ở mọi owner: thành kết quả (bỏ nút), hoặc "đã đồng ý" (kb mới)."""
    for chat_id, mid in await _gio_tin(_db(context), viec):
        with contextlib.suppress(TelegramError):
            await context.bot.edit_message_text(
                chu, chat_id=chat_id, message_id=mid, parse_mode="HTML", reply_markup=kb,
            )


def _gio_hen_lam(job_queue, viec: str, ts: int, khi: datetime) -> None:
    """Hẹn đúng giờ (khi) thì đóng/mở cho câu hỏi ts."""
    if job_queue is None:
        return
    for job in job_queue.get_jobs_by_name(f"gio:lam:{viec}"):
        job.schedule_removal()
    job_queue.run_once(_gio_toi_gio, khi, data=(viec, ts), name=f"gio:lam:{viec}")


async def _gio_den(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job hằng ngày, chạy TRƯỚC giờ HOI_TRUOC_PHUT phút: hỏi owner, hẹn đúng giờ làm."""
    viec = context.job.data
    cfg, db = _cfg(context), _db(context)
    lich = await _doc_lich(db)
    if not lich.bat:
        return
    nhom = lich.nhom(await _managed_groups(context))
    if not nhom:
        return
    gio = lich.gio(viec)
    luc = group_hours.now()
    khi = group_hours.lan_toi(gio, luc)

    # Đã hỏi cho đúng lần này rồi - bot vừa khởi động lại giữa chừng (VPS tự
    # cập nhật) hoặc owner vừa đặt lại giờ: đừng hỏi lại, chỉ hẹn lại giờ làm.
    cu = await db.get_setting(f"gio:hoi:{viec}")
    som_nhat = khi.timestamp() - (group_hours.HOI_TRUOC_PHUT + 2) * 60
    if cu and cu.isdigit() and som_nhat <= int(cu) < khi.timestamp():
        if await db.get_setting(f"gio:xong:{viec}") != cu:
            _gio_hen_lam(context.job_queue, viec, int(cu), khi)
        return

    ts = int(time.time())
    await db.set_setting(f"gio:hoi:{viec}", str(ts))
    tu_lam = await control.get_flag(db, cfg, "lich_tu_lam")
    con_phut = max(1, round((khi - luc).total_seconds() / 60))
    chu = group_hours.cau_hoi(viec, gio, len(nhom), tu_lam, con_phut)
    kb = group_hours.ban_phim_hoi(viec, gio, ts)

    tin: list[tuple[int, int]] = []
    for uid in sorted(cfg.owner_ids):
        try:
            m = await context.bot.send_message(uid, chu, parse_mode="HTML", reply_markup=kb)
            tin.append((uid, m.message_id))
        except TelegramError as exc:
            log.warning("Không nhắn được owner %s để hỏi %s nhóm: %s",
                        uid, group_hours.TEN[viec], exc)
    if not tin:
        # Owner chưa bấm Start với bot thì không nhắn riêng được: hỏi ở bot logs.
        kenh = log_channels.channel_for(cfg, log_channels.BOT)
        if kenh:
            with contextlib.suppress(TelegramError):
                m = await context.bot.send_message(kenh, chu, parse_mode="HTML", reply_markup=kb)
                tin.append((kenh, m.message_id))
    await _gio_luu_tin(db, viec, tin)
    _gio_hen_lam(context.job_queue, viec, ts, khi)


async def _gio_toi_gio(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Đúng giờ: làm nếu có người đồng ý hoặc không ai bấm (công tắc tự làm bật)."""
    viec, ts = context.job.data
    db, cfg = _db(context), _cfg(context)
    lich = await _doc_lich(db)
    if not lich.bat:
        return   # lịch vừa tắt trong lúc chờ
    if await _gio_chot(context, viec, ts) is not None:
        return   # đã làm ngay / bỏ qua / làm tay rồi
    gio = group_hours.fmt(lich.gio(viec))
    ts_y, _, ai = (await db.get_setting(f"gio:dongy:{viec}") or "").partition("|")
    if ts_y == str(ts):
        chu = await _gio_lam(context, viec, None, f"đúng {gio} theo lịch, {ai} đã đồng ý")
    elif await control.get_flag(db, cfg, "lich_tu_lam"):
        chu = await _gio_lam(
            context, viec, None, f"đúng {gio} theo lịch, tự động vì không ai bấm"
        )
    else:
        chu = group_hours.bo_qua(viec, "không ai bấm ✅ đồng ý")
        await _send_log(context, log_channels.BOT, chu)
    await _gio_sua_cau_hoi(context, viec, chu)


async def on_gio_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Nút trên câu hỏi: đồng ý (đúng giờ làm) / làm ngay / bỏ qua lần này."""
    q = update.callback_query
    if q is None:
        return
    cfg, db = _cfg(context), _db(context)
    user = q.from_user
    if not (user.id in cfg.owner_ids or await db.is_bot_admin(user.id)):
        await q.answer("Chỉ owner hoặc bot admin mới bấm được.", show_alert=True)
        return
    nut = group_hours.doc_nut(q.data or "")
    if nut is None:
        await q.answer()
        return
    hanh, viec, ts = nut
    ai = html.escape(user.full_name or str(user.id))

    # Bot khởi động lại giữa chừng thì tin vừa bấm có thể chưa trong danh sách: thêm vào.
    if q.message:
        tin = await _gio_tin(db, viec)
        if (q.message.chat_id, q.message.message_id) not in tin:
            await _gio_luu_tin(db, viec, tin + [(q.message.chat_id, q.message.message_id)])

    if hanh == group_hours.HEN:
        tu_choi = await _gio_kiem(context, viec, ts)
    else:
        tu_choi = await _gio_chot(context, viec, ts)
    if tu_choi:
        await q.answer(tu_choi, show_alert=True)
        with contextlib.suppress(TelegramError):
            await q.edit_message_reply_markup(reply_markup=None)
        return

    if hanh == group_hours.HEN:
        lich = await _doc_lich(db)
        gio = lich.gio(viec)
        await db.set_setting(f"gio:dongy:{viec}", f"{ts}|{ai}")
        await q.answer(f"Đã đồng ý: {group_hours.fmt(gio)} bot sẽ {group_hours.TEN[viec]}")
        await _gio_sua_cau_hoi(
            context, viec,
            group_hours.da_dong_y(viec, gio, len(lich.nhom(await _managed_groups(context))), ai),
            group_hours.ban_phim_da_dong_y(viec, ts),
        )
        return
    if hanh == group_hours.LAM:
        await q.answer(f"Đang {group_hours.TEN[viec]}…")
        chu = await _gio_lam(context, viec, None, f"{group_hours.TEN[viec]} ngay, bấm bởi {ai}")
    else:
        await q.answer("Đã bỏ qua lần này")
        chu = group_hours.bo_qua(viec, f"bấm bởi {ai}")
        await _send_log(context, log_channels.BOT, chu)
    await _gio_sua_cau_hoi(context, viec, chu)


async def _cmd_dong_mo(update: Update, context: ContextTypes.DEFAULT_TYPE, viec: str) -> None:
    """/close_group, /open_group: trong nhóm = nhóm đó; nhắn riêng = mọi nhóm theo
    lịch, hoặc các chat_id ghi sau lệnh."""
    if not await _require_admin(update, context):
        return
    msg, user, db = update.effective_message, update.effective_user, _db(context)
    lenh = "/close_group" if viec == group_hours.DONG else "/open_group"
    quan_ly = await _managed_groups(context)
    ghi_chu = ""
    ca_lich = False
    if msg.chat.type != ChatType.PRIVATE:
        nhom = [msg.chat_id]
    elif context.args:
        nhom, sai = [], []
        for a in context.args:
            try:
                gid = int(a.strip().rstrip(","))
            except ValueError:
                sai.append(a)
                continue
            (nhom if gid in quan_ly else sai).append(gid)
        if sai:
            await _quiet_reply(
                update, context,
                "Không phải nhóm bot đang quản lý: "
                + ", ".join(f"<code>{html.escape(str(x))}</code>" for x in sai)
                + "\nXem chat_id các nhóm bằng /set_group.",
            )
            return
    else:
        lich = await _doc_lich(db)
        nhom = lich.nhom(quan_ly)
        ca_lich = True
        so_bo = len([g for g in quan_ly if g in lich.bo])
        if so_bo:
            ghi_chu = (f"\n<i>Bỏ qua {so_bo} nhóm không theo lịch — muốn đụng tới thì "
                       f"ghi chat_id: <code>{lenh} -100...</code></i>")
    chu = await _gio_lam(
        context, viec, nhom, f"lệnh tay của {html.escape(user.full_name or str(user.id))}",
        ghi_cuoi=ca_lich,
    )
    if ca_lich:
        # Đang có câu hỏi cùng việc chờ trả lời thì coi như đã trả lời luôn.
        hoi = await db.get_setting(f"gio:hoi:{viec}")
        if hoi and hoi.isdigit() and await _gio_chot(context, viec, int(hoi)) is None:
            await _gio_sua_cau_hoi(context, viec, chu)
    await _quiet_reply(update, context, chu + ghi_chu)


async def cmd_close_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _cmd_dong_mo(update, context, group_hours.DONG)


async def cmd_open_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _cmd_dong_mo(update, context, group_hours.MO)


_LICH_HUONG_DAN = (
    "<code>/schedule 11:00 23:00</code> — mở 11:00, đóng 23:00 mỗi ngày (bật lịch)\n"
    "<code>/schedule off</code> · <code>/schedule on</code> — tắt / bật lịch\n"
    "<code>/schedule off -100...</code> — nhóm đó không theo lịch\n"
    "/close_group · /open_group — đóng / mở mọi nhóm ngay; "
    "kèm <code>-100...</code> = chỉ nhóm đó\n"
    "Bấm nút thì vào /menu → 🕐 Giờ mở/đóng nhóm → 📋 Từng nhóm"
)

_TAT = ("off", "tat", "tắt", "0")
_BAT = ("on", "bat", "bật", "1")


async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/schedule — xem / đặt giờ mở và đóng nhóm."""
    if not await _require_admin(update, context):
        return
    msg, db = update.effective_message, _db(context)
    lich = await _doc_lich(db)
    quan_ly = await _managed_groups(context)
    args = [a.strip().lower() for a in (context.args or []) if a.strip()]

    async def xong(dau: str, them: str = "") -> None:
        chu = group_hours.mo_ta(lich, len(lich.nhom(quan_ly)), await db.get_setting("gio:cuoi"))
        await _quiet_reply(update, context, "\n\n".join(x for x in (dau, chu, them) if x))

    if msg.chat.type != ChatType.PRIVATE:
        # Trong nhóm: chỉ chọn nhóm này có theo lịch hay không. Giờ giấc là
        # chung cho mọi nhóm, đổi ở chat riêng.
        gid = msg.chat_id
        if args and args[0] in _TAT:
            lich.bo.add(gid)
            await _luu_lich(db, lich)
            await xong("Nhóm này <b>không</b> theo lịch nữa: bot không tự đóng/mở nó.")
        elif args and args[0] in _BAT:
            lich.bo.discard(gid)
            await _luu_lich(db, lich)
            await xong("Nhóm này theo lịch trở lại.")
        else:
            theo = "theo lịch" if gid not in lich.bo else "<b>không</b> theo lịch"
            await xong(f"Nhóm này: {theo}. <code>/schedule off</code> / "
                       f"<code>/schedule on</code> để đổi.")
        return

    if not args:
        await xong("", _LICH_HUONG_DAN)
        return

    if args[0] in _TAT + _BAT:
        bat = args[0] in _BAT
        ids = []
        for a in args[1:]:
            try:
                ids.append(int(a.rstrip(",")))
            except ValueError:
                pass
        if ids:
            for gid in ids:
                (lich.bo.discard if bat else lich.bo.add)(gid)
            await _luu_lich(db, lich)
            await xong(f"{len(ids)} nhóm {'theo lịch trở lại' if bat else 'không theo lịch nữa'}.")
            return
        lich.bat = bat
        await _luu_lich(db, lich)
        _gio_len_lich(context.job_queue, lich)
        await xong("⏰ Đã <b>bật</b> lịch." if bat else "Đã <b>tắt</b> lịch: bot không tự hỏi đóng/mở nữa.")
        return

    mo = group_hours.parse_time(args[0])
    dong = group_hours.parse_time(args[1]) if len(args) > 1 else None
    if mo is None or dong is None or mo == dong:
        await _quiet_reply(update, context, "Không hiểu giờ. Ví dụ:\n" + _LICH_HUONG_DAN)
        return
    lich.mo, lich.dong, lich.bat = mo, dong, True
    await _luu_lich(db, lich)
    _gio_len_lich(context.job_queue, lich)
    await xong(f"⏰ Đã đặt lịch. Trước giờ {group_hours.HOI_TRUOC_PHUT} phút bot nhắn riêng "
                "hỏi owner; đúng giờ mới đóng/mở.")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/help — hướng dẫn và danh sách đủ mọi lệnh. Menu nút bấm vẫn là đường chính."""
    if not await _require_admin(update, context):
        return
    trong_nhom = update.effective_message.chat.type != ChatType.PRIVATE
    pham_vi = ("<i>Bạn đang gõ trong nhóm → lệnh chỉ áp dụng nhóm này. "
               "Nhắn riêng bot → áp dụng mọi nhóm.</i>" if trong_nhom else
               "<i>Bạn đang nhắn riêng → lệnh áp dụng MỌI nhóm. "
               "Gõ trong một nhóm → chỉ nhóm đó.</i>")
    await _quiet_reply(update, context, _HELP_TEXT.replace("{pham_vi}", pham_vi))


_HELP_TEXT = """📖 <b>Hướng dẫn</b>

{pham_vi}

<b>Bắt đầu</b>
/menu — mọi thứ bằng nút bấm, nên bắt đầu từ đây
/status — trạng thái từng nhóm · /check — reply một tin để xem bot nghĩ gì
/who &lt;id | @user | reply&gt; — acc này có được miễn không, ở nhóm nào, bị ban chưa

<b>Khi bot chưa xoá kịp</b>
/ban &lt;id | @user | reply&gt; — xoá người đó khỏi MỌI nhóm, ghi vào manual logs
/manual_bans — admin đã tự tay xoá những ai
Admin ban/xoá ai ngay trong Telegram thì bot cũng tự xoá người đó ở mọi nhóm
(công tắc “Admin xoá tay là xoá ở mọi nhóm” trong ⚙️). Người đó còn ở nhóm khác
thì bot nhắn riêng người vừa xoá danh sách các nhóm đó, tick sẵn hết: bỏ tick nhóm
muốn giữ lại rồi bấm xoá. 5 phút không ai bấm thì xoá theo ô đang tick

<b>Giờ mở / đóng nhóm</b>
/schedule 11:00 23:00 — mỗi ngày mở 11:00, đóng 23:00. Trước giờ 10 phút bot nhắn
riêng hỏi owner; đúng giờ mà không ai bấm thì tự làm (công tắc trong ⚙️)
/schedule off · /schedule on — tắt / bật lịch · <code>/schedule off -100...</code> — nhóm
đó không theo lịch
/close_group · /open_group — đóng / mở mọi nhóm ngay; kèm <code>-100...</code> = chỉ nhóm đó.
Đóng = tắt hết quyền thành viên; mở = gửi tin, ảnh, video, tin nhắn video
Bằng nút: /menu → 🕐 → 📋 Từng nhóm

<b>Khi ban oan</b>
/undo — gỡ lượt ban vừa rồi (bot ghi nhớ, tự tắt luật hay bắt sai)
/unban &lt;id&gt; · /trust &lt;id&gt; — tin cậy hoàn toàn, bỏ qua mọi luật
/allow_content — reply một tin để tha nội dung đó khỏi luật chiến dịch
/learned — bot đã học gì · <code>/learned reset</code> xoá bộ đếm

<b>Acc seeding</b> (nick của bạn, miễn mọi luật)
/scan_accounts — tự tìm sau khi các acc bấm Start với bot
/add_user &lt;id | @user, ...&gt; · /delete_user · /list_users

<b>Từ cấm</b> (ban ngay, có xét ngữ cảnh)
/preset — nạp bộ dựng sẵn · /delete_preset &lt;tên&gt;
/add_word &lt;cụm, cụm&gt; · /delete_word · /list_words

<b>Được phép xuất hiện</b>
/add_link &lt;domain&gt; · /delete_link · /list_links
/add_username &lt;@user&gt; · /delete_username · /list_usernames
/add_phone &lt;số&gt; · /delete_phone · /list_phones

<b>Chặn cứng</b>
/block_user &lt;id | @user&gt; · /unblock_user · /list_blocked

<b>Chiến dịch rải</b>
/campaigns — bot đang coi gì là chiến dịch (nhiều acc cùng đăng một bài/ảnh)

<b>Điều khiển</b>
/pause [phút] · /resume · /action ban|mute|delete|report
/services join,leave,pin — tự xoá tin dịch vụ · <code>/services off</code>
/purge_all — đuổi người đã ban khỏi mọi nhóm · /stop_purge
/anon — kiểm tra bot đã ẩn danh chưa · /id — ID của bạn

<b>Chỉ owner</b>
/add_admin &lt;id&gt; · /delete_admin · /list_admins — bot admin (nick thật)
/set_group — danh sách nhóm đang quản lý
/leave — bot tự rời nhóm: gõ trong nhóm đó, hoặc nhắn riêng kèm chat_id

<b>Cách bot quyết định</b>
Mỗi luật tự nó đủ để ban, không cộng điểm. Từ khoá được xét ngữ cảnh: hỏi
"có lừa đảo không?" hay kể chuyện phim thì không bị. Bộ nhớ chiến dịch nhớ vân
tay chữ lẫn ảnh xuyên mọi nhóm — kẻ spam đổi hết từ khoá vẫn dính khi đủ 3 acc
cùng đăng. Bật <i>Captcha</i> trong ⚙️ khi bị bot army: người thật bấm một nút,
tài khoản ảo thì không."""



async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Chào hỏi khi người dùng bấm Start trong chat riêng."""
    msg = update.effective_message
    if msg.chat.type != ChatType.PRIVATE:
        return
    user = update.effective_user
    uid = user.id if user else "?"

    # Ghi lại ai đã bấm Start. Kẻ spam không bao giờ bấm Start với bot chống
    # spam, nên danh sách này gần như chỉ gồm người của mình - /scan_accounts
    # dựa vào đó để nhận ra acc seeding mà không phải copy ID từng cái.
    if user:
        await _db(context).add_starter(user.id, user.full_name or "", user.username or "")

    # Owner / bot admin → mở menu nút bấm. Lệnh gõ vẫn dùng được, xem /help.
    db = _db(context)
    is_owner = user is not None and user.id in _cfg(context).owner_ids
    if is_owner or (user and await db.is_bot_admin(user.id)):
        await _mo_menu(update, context)
        return

    # Người thường → chỉ hiện ID
    await _quiet_reply(
        update,
        context,
        "Đây là bot chống spam cho nhóm. Bot chỉ làm việc bên trong nhóm và không "
        "nhắn gì ra nhóm cả.\n\n"
        f"ID của bạn: <code>{uid}</code>\n\n"
        "Bấm vào dãy số trên để copy. Gõ /id bất cứ lúc nào để xem lại.",
    )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    err = context.error
    # Lỗi thường gặp, in gọn một dòng thay vì cả traceback dài.
    if isinstance(err, Conflict):
        log.error(
            "Đang có một instance khác của bot này chạy song song (cùng BOT_TOKEN). "
            "Tắt bớt đi, chỉ được chạy một bản."
        )
        return
    if isinstance(err, NetworkError):
        # Thư viện tự nối lại và không mất tin nhắn nào, nên đây chỉ là tiếng
        # ồn. Đếm lại rồi báo gộp mỗi 10 phút, thay vì la mỗi lần đứt mạng.
        bd = context.application.bot_data
        bd["net_errors"] = bd.get("net_errors", 0) + 1
        gan_nhat = bd.get("net_report_at", 0.0)
        bay_gio = time.monotonic()
        if bay_gio - gan_nhat >= 600:
            if gan_nhat:  # lần đầu thì im, chỉ báo từ lần tổng kết thứ hai
                log.info(
                    "Mạng tới Telegram chập chờn: %d lần đứt trong 10 phút qua "
                    "(đã tự nối lại, không mất tin nhắn nào).",
                    bd["net_errors"],
                )
            bd["net_report_at"] = bay_gio
            bd["net_errors"] = 0
        log.debug("Lỗi mạng: %s", err)
        return
    log.error("Lỗi khi xử lý update", exc_info=err)


# ---------------------------------------------------------------------------


# Telegram hiện menu theo đúng thứ tự này, nên xếp cái hay dùng lên trước.
_OWNER_CMDS = [
    # Menu nut bam la giao dien chinh; day chi la duong tat cho nguoi da quen.
    # Cac lenh delete_* / list_* van dung duoc, xem /help - khong liet ke o day
    # cho danh sach ngan.
    BotCommand("menu", "🎛 Mở menu nút bấm"),
    BotCommand("help", "📖 Hướng dẫn và mọi lệnh"),
    BotCommand("status", "📊 Trạng thái mọi nhóm"),
    BotCommand("check", "🔍 Thử một tin nhắn (reply)"),
    BotCommand("who", "👤 Acc này được đối xử ra sao? (id/@/reply)"),
    BotCommand("undo", "↩️ Gỡ lượt ban vừa rồi"),
    BotCommand("unban", "🔓 Gỡ chặn theo ID"),
    BotCommand("ban", "🔨 Xoá một người khỏi mọi nhóm (id/@/reply)"),
    BotCommand("manual_bans", "👮 Admin đã xoá tay những ai"),
    BotCommand("close_group", "🔒 Đóng nhóm ngay"),
    BotCommand("open_group", "🔓 Mở nhóm ngay"),
    BotCommand("schedule", "⏰ Giờ mở/đóng nhóm mỗi ngày"),
    BotCommand("trust", "🤝 Tin cậy hoàn toàn (reply/ID)"),
    BotCommand("allow_content", "✅ Tha nội dung hay đăng lại (reply)"),
    BotCommand("add_word", "🚫 Cấm cụm từ"),
    BotCommand("add_user", "👥 Thêm acc seeding"),
    BotCommand("starters", "📋 Ai đã bấm Start (ID để copy)"),
    BotCommand("scan_accounts", "🔎 Tự tìm acc seeding"),
    BotCommand("add_link", "🔗 Cho phép domain"),
    BotCommand("add_username", "@ Cho phép nhắc @"),
    BotCommand("block_user", "⛔ Chặn cứng người/kênh"),
    BotCommand("campaigns", "📡 Chiến dịch rải đã nhận ra"),
    BotCommand("learned", "🧠 Bot đã học gì từ /undo"),
    BotCommand("pause", "⏸ Tạm ngưng xử phạt"),
    BotCommand("resume", "▶️ Bật lại"),
    BotCommand("action", "🔧 Đổi chế độ ban/mute/report"),
    BotCommand("services", "🧽 Tự xoá tin vào/rời/ghim"),
    BotCommand("purge_all", "🧹 Đuổi người đã ban khỏi mọi nhóm"),
    BotCommand("set_group", "🗂 Danh sách nhóm"),
    BotCommand("leave", "🚪 Bot rời một nhóm"),
    BotCommand("add_admin", "👤 Thêm bot admin"),
    BotCommand("id", "🆔 ID Telegram của bạn"),
]

_GROUP_ADMIN_CMDS = [
    BotCommand("menu", "Mở menu nút bấm"),
    BotCommand("help", "Hướng dẫn và mọi lệnh"),
    BotCommand("check", "Thử một tin nhắn (reply)"),
    BotCommand("who", "Acc này được đối xử ra sao? (id/@/reply)"),
    BotCommand("undo", "Gỡ lượt ban vừa rồi"),
    BotCommand("ban", "Xoá khỏi mọi nhóm (reply/ID)"),
    BotCommand("add_word", "Cấm cụm từ ở nhóm này"),
    BotCommand("add_user", "Thêm acc seeding (reply/ID)"),
    BotCommand("add_link", "Cho phép domain ở nhóm này"),
    BotCommand("add_username", "Cho phép nhắc @username"),
    BotCommand("block_user", "Chặn cứng (reply/ID)"),
    BotCommand("trust", "Tin cậy hoàn toàn (reply/ID)"),
    BotCommand("allow_content", "Tha nội dung hay đăng lại (reply)"),
    BotCommand("services", "Tự xoá tin vào/rời/ghim"),
]


# Lệnh chỉ owner mới dùng được — ẩn khỏi menu của bot admin thường.
_OWNER_ONLY = {"add_admin", "delete_admin", "set_group", "leave", "purge_all", "stop_purge",
               "purge_all", "stop_purge"}


async def _apply_admin_menu(bot, user_id: int, is_owner: bool = False) -> bool:
    """Đặt bảng điều khiển cho một người trong chat riêng với bot.

    Chỉ thành công nếu người đó đã bấm Start với bot. Nếu chưa, Telegram báo
    'chat not found' — menu sẽ được đặt lại ở lần khởi động sau.
    """
    cmds = _OWNER_CMDS if is_owner else [c for c in _OWNER_CMDS if c.command not in _OWNER_ONLY]
    try:
        await bot.set_my_commands(cmds, scope=BotCommandScopeChat(chat_id=user_id))
        return True
    except TelegramError as exc:
        log.debug("Chưa đặt được menu cho %s: %s", user_id, exc)
        return False


async def _clear_admin_menu(bot, user_id: int) -> None:
    """Gỡ bảng điều khiển khi một người bị xoá khỏi danh sách admin."""
    try:
        await bot.delete_my_commands(scope=BotCommandScopeChat(chat_id=user_id))
    except TelegramError:
        pass


async def _check_log_chats(app: Application) -> dict[str, bool | None]:
    """Kiểm tra cả ba kênh log lúc khởi động.

    Trả về {loại: True gửi được / False lỗi / None không có kênh riêng}.
    Hai loại cùng một chat_id thì chỉ kiểm tra một lần.
    """
    cfg: Config = app.bot_data["cfg"]
    kq: dict[str, bool | None] = {}
    da_kiem: dict[int, bool] = {}
    for kind in log_channels.ALL:
        if not log_channels.has_own_channel(cfg, kind):
            kq[kind] = None
            continue
        cid = log_channels.channel_for(cfg, kind)
        if cid not in da_kiem:
            da_kiem[cid] = await _check_log_chat(app, cid, log_channels.ENV_NAMES[kind])
        kq[kind] = da_kiem[cid]
    return kq


def _dong_logs(cfg: Config, kq: dict[str, bool | None]) -> str:
    """Dòng tóm tắt "Logs: ..." in lúc khởi động."""
    if not any(log_channels.has_own_channel(cfg, k) for k in log_channels.ALL):
        return "Logs: ✗ chưa đặt LOG_CHAT_ID — chỉ ghi ra màn hình"
    phan = []
    for kind in log_channels.ALL:
        ok = kq.get(kind)
        if ok is None:
            dau = "→ bot logs" if kind != log_channels.BOT and cfg.log_chat_id else "✗ chưa đặt"
        else:
            dau = "✓" if ok else "✗ xem lỗi ở trên"
        phan.append(f"{kind} {dau}")
    return "Logs: " + " · ".join(phan)


async def _check_log_chat(app: Application, cid: int, bien: str = "LOG_CHAT_ID") -> bool:
    """Kiểm tra một kênh log ngay lúc khởi động, báo rõ nếu không dùng được.

    Không kiểm tra thì lỗi chỉ lộ ra khi có vi phạm đầu tiên - lúc đó log
    đã mất và người dùng không biết vì sao.

    Trả về True nếu gửi log được. Lúc chạy tốt thì im lặng để dòng tóm tắt ở
    _post_init lo phần hiển thị; chỉ nói nhiều khi có trục trặc.
    """
    try:
        chat = await app.bot.get_chat(cid)
    except TelegramError as exc:
        if "not found" in str(exc).lower():
            log.error(
                "%s=%s: KHÔNG GỬI ĐƯỢC LOG — 'Chat not found'.\n"
                "  Telegram báo vậy khi bot CHƯA ở trong chat đó (không phải do sai ID).\n"
                "  Cách sửa: mở kênh/nhóm log → Thêm thành viên → thêm chính con bot này\n"
                "  → cấp quyền admin (kênh cần quyền 'Post Messages').\n"
                "  Nếu là kênh vừa tạo, nhớ bấm Lưu sau khi cấp quyền.",
                bien, cid,
            )
        else:
            log.error("%s=%s: không truy cập được — %s", bien, cid, exc)
        return False

    # Truy cập được rồi, nhưng còn phải gửi được.
    try:
        me = await app.bot.get_chat_member(cid, app.bot.id)
        if me.status == ChatMemberStatus.LEFT:
            log.error("%s=%s (%r): bot đã rời khỏi đây, thêm lại đi.", bien, cid, chat.title)
            return False
        if chat.type == ChatType.CHANNEL and me.status != ChatMemberStatus.ADMINISTRATOR:
            log.error(
                "%s=%s (%r): bot chưa là admin của kênh nên không đăng bài được. "
                "Cấp quyền admin kèm 'Post Messages'.",
                bien, cid, chat.title,
            )
            return False
    except TelegramError as exc:
        log.warning("%s=%s: không kiểm tra được quyền — %s", bien, cid, exc)

    return True


async def _setup_commands(app: Application) -> None:
    """Menu lệnh theo từng đối tượng.

    - Người thường (mặc định + chat riêng): trống — bot ẩn hoàn toàn.
    - Admin nhóm: bộ lệnh quản trị đầy đủ trong nhóm.
    - Owner (chat riêng với bot): bộ lệnh quản trị + /set_group.
    """
    cfg: Config = app.bot_data["cfg"]
    db: Storage = app.bot_data["db"]
    try:
        await app.bot.set_my_commands([], scope=BotCommandScopeDefault())
        await app.bot.set_my_commands([], scope=BotCommandScopeAllPrivateChats())
        await app.bot.set_my_commands(_GROUP_ADMIN_CMDS, scope=BotCommandScopeAllChatAdministrators())
    except TelegramError as exc:
        log.warning("Không đặt được menu lệnh: %s", exc)

    # Menu riêng cho owner + bot admin. Làm song song cho nhanh.
    await asyncio.gather(*(
        _apply_admin_menu(app.bot, uid, is_owner=True) for uid in cfg.owner_ids
    ))

    # Bot admin chưa bao giờ bấm Start thì không đặt menu được, và cũng không
    # dùng được bảng điều khiển. Xoá luôn khỏi DB cho danh sách khỏi rác -
    # owner thêm lại bằng /add_admin sau khi họ bấm Start là xong.
    can_dat = [u for u in await db.get_bot_admins() if u not in cfg.owner_ids]
    ket_qua = await asyncio.gather(*(
        _apply_admin_menu(app.bot, uid, is_owner=False) for uid in can_dat
    ))
    bo_di: list[int] = []
    for uid, ok in zip(can_dat, ket_qua):
        if not ok:
            await db.remove_bot_admin(uid)
            bo_di.append(uid)
    if bo_di:
        log.info(
            "Đã bỏ %d bot admin chưa bấm Start với bot: %s. "
            "Bảo họ mở chat riêng bấm Start rồi /add_admin lại.",
            len(bo_di), ", ".join(str(u) for u in bo_di),
        )


def _bat_mau() -> bool:
    """Bật màu ANSI nếu terminal hỗ trợ. Không thì trả về False để in trơn."""
    if not sys.stdout.isatty():
        return False       # đang ghi ra file thì đừng chèn mã màu
    if os.name != "nt":
        return True
    try:
        import ctypes
        k = ctypes.windll.kernel32
        che_do = ctypes.c_uint()
        if not k.GetConsoleMode(k.GetStdHandle(-11), ctypes.byref(che_do)):
            return False
        # 0x0004 = ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return bool(k.SetConsoleMode(k.GetStdHandle(-11), che_do.value | 0x0004))
    except Exception:  # noqa: BLE001 - console lạ thì cứ in trơn
        return False


_CO_MAU = _bat_mau()
XANH = "\033[92m" if _CO_MAU else ""
XAM = "\033[90m" if _CO_MAU else ""
DO = "\033[91m" if _CO_MAU else ""
HET_MAU = "\033[0m" if _CO_MAU else ""


async def _kiem_tra_nhom(app: Application, ids: list[str]) -> None:
    """Kiểm tra từng nhóm, hiện thanh tiến trình chạy dần rồi tổng kết.

    Hỏi song song cho nhanh, nhưng thanh vẫn nhích đều theo số nhóm đã xong -
    thấy được tiến độ thật chứ không phải đứng im rồi nhảy phát một.
    """
    tong = len(ids)
    xong = 0
    ten_nhom: list[str] = []
    loi: list[str] = []

    def ve(nhan: str = "") -> None:
        o = 28 * xong // tong
        thanh = f"{XANH}{'█' * o}{XAM}{'░' * (28 - o)}{HET_MAU}"
        print(f"\r  [{thanh}] {xong * 100 // tong:3d}%  {xong}/{tong} nhóm{nhan}   ",
              end="", flush=True)

    gioi_han = asyncio.Semaphore(8)

    async def hoi(gid: str) -> None:
        nonlocal xong
        async with gioi_han:
            try:
                chat = await app.bot.get_chat(int(gid))
                ten_nhom.append(chat.title or gid)
            except (TelegramError, ValueError) as exc:
                loi.append(f"{gid}: {exc}")
            xong += 1
            ve()

    ve()
    await asyncio.gather(*(hoi(g) for g in ids))
    ve(f"  {XANH}✓{HET_MAU}" if not loi else f"  {DO}✗{HET_MAU}")
    print()

    # Liệt kê tên nhóm sau khi thanh chạy xong, mỗi dòng một nhóm.
    for ten in sorted(ten_nhom):
        log.info("   %s%s ✓%s", XANH, ten, HET_MAU)
    for l in loi:
        log.warning("   %s%s ✗%s", DO, l, HET_MAU)


async def _post_init(app: Application) -> None:
    """Tóm tắt tình trạng lúc khởi động - mỗi thứ đúng một dòng.

    Chạy tốt thì im lặng và gọn; chỉ khi có trục trặc mới in kèm hướng dẫn sửa,
    vì lúc đó người đọc mới thực sự cần chi tiết.
    """
    cfg: Config = app.bot_data["cfg"]
    db: Storage = app.bot_data["db"]
    # Ba việc độc lập, chạy song song. Mỗi cái là vài lượt gọi Telegram; nối
    # đuôi nhau thì mỗi lần khởi động mất thêm vài giây vô ích.
    me, log_kq, _ = await asyncio.gather(
        app.bot.get_me(), _check_log_chats(app), _setup_commands(app)
    )

    log.info("Bot: @%s : on  (%s)", me.username, cfg.action)

    # --- Services -----------------------------------------------------------
    doc_tin = bool(getattr(me, "can_read_all_group_messages", False))
    dich_vu: list[tuple[str, bool]] = [
        ("đọc tin nhắn", doc_tin),
        ("QR", bool(cfg.scan_qr and qrscan.AVAILABLE)),
        ("OCR", bool(cfg.scan_ocr and ocr.AVAILABLE)),
        ("xoá tin dịch vụ", bool(cfg.delete_service)),
    ]
    if all(ok for _, ok in dich_vu):
        log.info("Services: all ✓")
    else:
        log.info("Services: %s", " · ".join(f"{ten} {'✓' if ok else '✗'}" for ten, ok in dich_vu))

    # --- Logs ---------------------------------------------------------------
    log.info(_dong_logs(cfg, log_kq))

    # --- Nhóm đang quản lý ---------------------------------------------------
    raw = await db.get_setting("home_group")
    ids = [p.strip() for p in (raw or "").split(",") if p.strip()]
    if not ids:
        log.info("Nhóm: chưa đăng ký nhóm nào — dùng /set_group")
    else:
        await _kiem_tra_nhom(app, ids)

    # Chỉ cái này mới đáng phá vỡ sự gọn gàng: bot mù thì mọi thứ khác vô nghĩa.
    if not doc_tin:
        log.error(
            "PRIVACY MODE ĐANG BẬT: bot không đọc được tin nhắn thường trong nhóm nên "
            "KHÔNG lọc được spam. Vào @BotFather -> /setprivacy -> chọn bot -> Disable, "
            "rồi kick bot ra khỏi nhóm và thêm lại thì mới có hiệu lực."
        )
    if cfg.scan_qr and not qrscan.AVAILABLE:
        log.warning(
            "QR ✗ — không nạp được OpenCV (%s). Cài: pip install opencv-python-headless",
            qrscan.UNAVAILABLE_REASON or "không rõ nguyên nhân",
        )
    if cfg.scan_ocr and not ocr.AVAILABLE:
        log.warning(
            "OCR ✗ — không dùng được Tesseract (%s). "
            "Cài: apt install tesseract-ocr tesseract-ocr-vie && pip install pytesseract",
            ocr.UNAVAILABLE_REASON or "không rõ nguyên nhân",
        )
    if cfg.chong_trung_nhom:
        log.info(
            "Chống ảnh/video trùng: %d nhóm, so %d ngày gần nhất%s",
            len(cfg.chong_trung_nhom), cfg.chong_trung_ngay,
            "" if trunglap.AVAILABLE else " — ✗ thiếu OpenCV, chỉ bắt được file y hệt",
        )

    # Tha ngay nội dung của acc seeding đang có - chữa dữ liệu cũ ghi từ lúc
    # họ chưa được thêm vào danh sách.
    class _Ctx:  # đủ cho _tha_noi_dung_seeding: chỉ cần bot_data
        bot_data = app.bot_data
        application = app
    await _tha_noi_dung_seeding(_Ctx())

    # Dọn bộ nhớ nội dung mỗi ngày. Nội dung chỉ một người đăng thì không
    # bao giờ thành chiến dịch, giữ lại chỉ làm phình database.
    if app.job_queue:
        app.job_queue.run_repeating(_don_bo_nho, interval=86400, first=300)
        # Sao lưu: whitelist, acc seeding, từ cấm, bộ nhớ chiến dịch đều nằm
        # trong một file SQLite. Mất nó là dựng lại từ đầu.
        app.job_queue.run_repeating(_sao_luu, interval=86400, first=600)
        lich = await _doc_lich(db)
        _gio_len_lich(app.job_queue, lich)
        await _xt_nap_lai(app, db)
        if lich.bat:
            log.info("Giờ mở/đóng nhóm: mở %s, đóng %s (giờ VN)",
                     group_hours.fmt(lich.mo), group_hours.fmt(lich.dong))

    # Câu cuối cùng, in SAU khi mọi thứ đã sẵn sàng. Trước đây câu này in
    # trước lúc kết nối nên không nói lên điều gì - bot có thể vẫn đang loay
    # hoay gọi Telegram mà người dùng tưởng đã chạy.
    phim = app.bot_data.get("stop_key")
    print(
        f"\n  ✅ Bot đã chạy và đang canh nhóm."
        + (f"  Bấm {phim} để tắt." if phim else "")
        + "\n",
        flush=True,
    )


async def _sao_luu(context: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = context.bot_data["cfg"]
    try:
        tep = await context.bot_data["db"].sao_luu(cfg.db_path.parent / "backup", giu=14)
        log.info("Sao lưu database: %s", tep.name)
    except Exception as exc:  # sao lưu hỏng không được làm sập bot
        log.warning("Sao lưu database thất bại: %s", exc)


async def _tha_noi_dung_seeding(context: ContextTypes.DEFAULT_TYPE) -> int:
    """Nội dung do acc seeding đăng là của chủ bot - tha hết khỏi luật chiến dịch."""
    db = _db(context)
    seed = set(await db.get_fwd_whitelist(GLOBAL))
    for gid in await _managed_groups(context):
        seed |= set(await db.get_fwd_whitelist(gid))
    n = await db.tha_noi_dung_cua(seed)
    if n:
        log.info("Tha %d nội dung do acc seeding đăng (không còn là chiến dịch).", n)
    return n


async def _don_bo_nho(context: ContextTypes.DEFAULT_TYPE) -> None:
    await _tha_noi_dung_seeding(context)
    xoa = await context.bot_data["db"].don_noi_dung(GIU_NOI_DUNG_NGAY)
    if xoa:
        log.info("Dọn bộ nhớ nội dung: bỏ %d bài không thành chiến dịch.", xoa)
    xoa = await context.bot_data["db"].don_media(_cfg(context).chong_trung_ngay)
    if xoa:
        log.info("Dọn bộ nhớ chống trùng: bỏ %d ảnh/video đã quá hạn.", xoa)


async def _post_shutdown(app: Application) -> None:
    server = app.bot_data.get("web_server")
    if server is not None:
        server.should_exit = True
    task = app.bot_data.get("web_task")
    if task is not None:
        try:
            await asyncio.wait_for(task, timeout=5)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            task.cancel()
    db: Storage | None = app.bot_data.get("db")
    if db:
        db.close()


def _make_request(cfg: Config, polling: bool = False) -> HTTPXRequest:
    """Tạo tầng HTTP nói chuyện với Telegram.

    Hai chỉnh quan trọng cho mạng Việt Nam:

    * force_ipv4 — nhiều ISP trong nước có IPv6 nhưng KHÔNG định tuyến được
      tới Telegram. Máy phân giải ra địa chỉ IPv6 rồi ngồi chờ hết timeout mới
      chịu thử IPv4, làm bot treo hoặc chết lúc khởi động. Buộc gắn socket vào
      địa chỉ IPv4 nội bộ thì hệ thống chỉ chọn đích IPv4.
    * thời gian chờ rộng — đo thực tế trên mạng Viettel: bắt tay TCP tới
      Telegram có lúc mất hơn 7 giây, trong khi bình thường chỉ 0,2 giây.
    """
    kwargs: dict = {}
    if cfg.force_ipv4:
        import httpx

        kwargs["transport"] = httpx.AsyncHTTPTransport(
            local_address="0.0.0.0", retries=2
        )
    return HTTPXRequest(
        connect_timeout=cfg.connect_timeout,
        read_timeout=(cfg.read_timeout + 30) if polling else cfg.read_timeout,
        write_timeout=cfg.read_timeout,
        pool_timeout=cfg.connect_timeout,
        proxy=cfg.proxy_url or None,
        httpx_kwargs=kwargs or None,
    )


def build_application(cfg: Config) -> Application:
    app = (
        ApplicationBuilder()
        .token(cfg.token)
        .rate_limiter(AIORateLimiter())
        .request(_make_request(cfg))
        .get_updates_request(_make_request(cfg, polling=True))
        # Mặc định của thư viện là xử lý TỪNG tin một. Nghĩa là một tấm ảnh
        # tải chậm 30 giây làm đứng luôn mọi nhóm khác trong 30 giây đó.
        # Cho chạy song song thì ảnh chậm chỉ ảnh hưởng chính nó.
        # Bot không dùng handler có trạng thái (ConversationHandler) nên xử lý
        # xen kẽ không gây sai lệch; các thao tác SQLite đều đồng bộ trong một
        # vòng lặp nên không có chuyện đọc/ghi dở dang.
        .concurrent_updates(cfg.concurrent_updates)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    app.bot_data["cfg"] = cfg
    app.bot_data["db"] = Storage(cfg.db_path)

    # Nhóm 0: lệnh quản trị.
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(CommandHandler("trust", cmd_trust))
    app.add_handler(CommandHandler("who", cmd_who))
    app.add_handler(CommandHandler("allow_content", cmd_allow_content))
    app.add_handler(CommandHandler("campaigns", cmd_campaigns))
    app.add_handler(CommandHandler("learned", cmd_learned))
    app.add_handler(CommandHandler("unban", cmd_unban))
    # Admin xoá tay -> manual logs
    app.add_handler(CommandHandler("ban", cmd_ban))
    app.add_handler(CommandHandler("manual_bans", cmd_manual_bans))
    app.add_handler(CallbackQueryHandler(on_xt_button, pattern=r"^xt:"))
    # Giờ mở / đóng nhóm
    app.add_handler(CommandHandler("close_group", cmd_close_group))
    app.add_handler(CommandHandler("open_group", cmd_open_group))
    app.add_handler(CommandHandler("schedule", cmd_schedule))
    app.add_handler(CallbackQueryHandler(on_gio_button, pattern=r"^gio:"))
    # Acc seeding
    app.add_handler(CommandHandler("add_user", cmd_adduser))
    app.add_handler(CommandHandler("delete_user", cmd_deluser))
    app.add_handler(CommandHandler("list_users", cmd_users))
    # Bot admin
    app.add_handler(CommandHandler("add_admin", cmd_addadm))
    app.add_handler(CommandHandler("delete_admin", cmd_deladm))
    app.add_handler(CommandHandler("list_admins", cmd_admins))
    # Keyword blacklist
    app.add_handler(CommandHandler("add_word", cmd_addblacklist))
    app.add_handler(CommandHandler("delete_word", cmd_delblacklist))
    app.add_handler(CommandHandler("list_words", cmd_bwords))
    app.add_handler(CommandHandler("preset", cmd_preset))
    app.add_handler(CommandHandler("delete_preset", cmd_unpreset))
    # Domain whitelist
    app.add_handler(CommandHandler("add_link", cmd_addlink))
    app.add_handler(CommandHandler("delete_link", cmd_dellink))
    app.add_handler(CommandHandler("list_links", cmd_links))
    # @username được phép
    app.add_handler(CommandHandler("add_username", cmd_addat))
    app.add_handler(CommandHandler("delete_username", cmd_delat))
    app.add_handler(CommandHandler("list_usernames", cmd_ats))
    # Chặn cứng người/kênh
    app.add_handler(CommandHandler("block_user", cmd_blockuser))
    app.add_handler(CommandHandler("unblock_user", cmd_unblockuser))
    app.add_handler(CommandHandler("list_blocked", cmd_blocked))
    # Bang dieu khien + bat/tat
    app.add_handler(CommandHandler(["panel", "menu"], cmd_panel))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("action", cmd_action))
    app.add_handler(CommandHandler("last_bans", cmd_lastbans))
    app.add_handler(CommandHandler("undo", cmd_undo))
    app.add_handler(CallbackQueryHandler(on_panel_button, pattern=r"^p:"))
    app.add_handler(CallbackQueryHandler(on_captcha_button, pattern=r"^cap:"))
    app.add_handler(CallbackQueryHandler(on_menu_button, pattern=r"^m:"))
    app.add_handler(CommandHandler("services", cmd_services))
    app.add_handler(CommandHandler("anon", cmd_anon))
    app.add_handler(CommandHandler("add_phone", cmd_addphone))
    app.add_handler(CommandHandler("delete_phone", cmd_delphone))
    app.add_handler(CommandHandler("list_phones", cmd_phones))
    app.add_handler(CommandHandler("purge_all", cmd_quetlai))
    app.add_handler(CommandHandler("stop_purge", cmd_dungquet))
    app.add_handler(CommandHandler("scan_accounts", cmd_scan_accounts))
    app.add_handler(CommandHandler("starters", cmd_starters))
    app.add_handler(CommandHandler("set_group", cmd_setgroup))
    app.add_handler(CommandHandler("leave", cmd_leave))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    # Chuyen tiep tin cho bot trong chat rieng -> hien ID kem nut them.
    app.add_handler(MessageHandler(
        # Không bắt buộc reply: bấm ➕ rồi gõ trần cũng phải nhận. Trước đây
        # tin không reply bị bỏ qua IM LẶNG, người dùng tưởng đã thêm xong.
        # ~FORWARDED để tin chuyển tiếp vẫn tới on_forward_private (cùng group).
        filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND & ~filters.FORWARDED,
        on_nhap_private,
    ))
    app.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.FORWARDED, on_forward_private
    ))

    # Nhóm 1: quét mọi tin nhắn (kể cả tin đã chỉnh sửa).
    app.add_handler(
        MessageHandler(filters.ChatType.GROUPS & ~filters.StatusUpdate.ALL, scan), group=1
    )
    app.add_handler(MessageHandler(filters.StatusUpdate.ALL, on_service), group=1)
    # Nhóm 2: chống ảnh/video đăng lại, SAU khi scan() đã xét spam. Chỉ tin MỚI:
    # sửa chú thích thì Telegram gửi lại cả tin, mà tin đó dĩ nhiên "trùng" với
    # chính nó.
    app.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & filters.UpdateType.MESSAGE
            & (filters.PHOTO | filters.VIDEO),
            on_media_trung,
        ),
        group=2,
    )
    app.add_handler(
        ChatMemberHandler(on_my_chat_member, ChatMemberHandler.MY_CHAT_MEMBER), group=1
    )
    # Admin ban/xoá ai đó ngay trong Telegram -> xoá ở mọi nhóm, ghi manual logs.
    app.add_handler(
        ChatMemberHandler(on_chat_member, ChatMemberHandler.CHAT_MEMBER), group=1
    )

    app.add_error_handler(on_error)
    return app
