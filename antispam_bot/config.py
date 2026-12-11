"""Cấu hình đọc từ biến môi trường / file .env."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

VALID_ACTIONS = ("ban", "mute", "delete", "report")

# Nhóm tin nhắn dịch vụ có thể tự xoá (xem SERVICE_FIELDS trong bot.py)
SERVICE_KINDS = ("join", "leave", "pin", "title", "photo", "videochat", "forum", "other")


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on", "y")


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise SystemExit(f"{name} phải là số nguyên, nhận được: {raw!r}") from exc


def _id_list(name: str) -> set[int]:
    raw = os.getenv(name, "")
    out: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError as exc:
            raise SystemExit(f"{name} chứa ID không hợp lệ: {part!r}") from exc
    return out


def _chat_id(name: str) -> int | None:
    """Một chat_id (kênh/nhóm log). Trống = không dùng."""
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise SystemExit(f"{name} phải là số, nhận được: {raw!r}") from exc


def _service_kinds(name: str, default: str) -> set[str]:
    """Đọc danh sách nhóm tin dịch vụ cần xoá. Chấp nhận 'all', 'none', hoặc liệt kê."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        raw = default
    raw = raw.strip().lower()
    if raw in ("none", "false", "0", "off", "no"):
        return set()
    if raw in ("all", "true", "1", "on", "yes"):
        return set(SERVICE_KINDS)

    out: set[str] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if part not in SERVICE_KINDS:
            raise SystemExit(
                f"{name} chứa giá trị không hợp lệ: {part!r}. "
                f"Chọn trong {SERVICE_KINDS}, hoặc 'all'/'none'."
            )
        out.add(part)
    return out


def _username_list(name: str) -> set[str]:
    """Danh sách @username được phép. Lưu chữ thường, bỏ dấu @."""
    raw = os.getenv(name, "")
    out: set[str] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip().lstrip("@").lower()
        if part:
            out.add(part)
    return out


def _phone_list(name: str) -> set[str]:
    """Số điện thoại được phép. Bỏ hết khoảng trắng, dấu chấm, gạch."""
    import re as _re
    raw = os.getenv(name, "")
    out: set[str] = set()
    for part in raw.replace(";", ",").split(","):
        part = _re.sub(r"[\s.\-()]", "", part.strip())
        if part:
            out.add(part)
    return out


def _domain_list(name: str, default: str) -> set[str]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        raw = default
    out: set[str] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip().lower().lstrip(".")
        if part.startswith("www."):
            part = part[4:]
        if part:
            out.add(part)
    return out


@dataclass(frozen=True)
class Config:
    token: str
    owner_ids: set[int] = field(default_factory=set)
    # Ba kênh log, tách riêng cho dễ quản lý (xem nhatky.py):
    #   LOG_CHAT_ID         - bot logs: bot tự xử lý spam (như trước)
    #   SOURCE_LOG_CHAT_ID  - source logs: bot xoá ảnh/video trùng ở nhóm tài nguyên
    #   MANUAL_LOG_CHAT_ID  - manual logs: admin tự tay xoá người
    # Hai kênh sau để trống thì dùng chung LOG_CHAT_ID.
    log_chat_id: int | None = None
    source_log_chat_id: int | None = None
    manual_log_chat_id: int | None = None

    action: str = "ban"
    mute_seconds: int = 86400
    new_member_hours: int = 24

    block_forwards: bool = True
    block_forwards_new_only: bool = False
    block_links: bool = True
    block_links_new_only: bool = False
    block_channel_senders: bool = True
    block_mentions: bool = True
    block_phones: bool = True
    # Chặn người đặt tên giả mạo ban quản trị (Trợ lý, QTV, Admin...).
    block_fake_admin: bool = True
    # --- Chống rải hàng loạt ---
    chong_rai: bool = True
    # Dồn tin: bấy nhiêu tin trong bấy nhiêu giây. 0 = tắt toàn bộ phần này.
    flood_msgs: int = 10
    flood_window: float = 10.0
    # Lặp lại: cùng người gửi cùng nội dung bấy nhiêu lần.
    repeat_limit: int = 4
    repeat_window: float = 120.0
    # Chiến dịch: bấy nhiêu tài khoản KHÁC NHAU cùng đăng một bài thì xử lý.
    # Đếm trên MỌI nhóm và KHÔNG giới hạn thời gian - chiến dịch thật đo được
    # kéo dài 27 ngày, cửa sổ vài phút là mù trước kiểu rải chậm đó.
    raid_users: int = 3
    # Ngưỡng riêng cho ảnh, cao hơn một bậc: ba người cùng đăng lại một tấm
    # meme là chuyện thường ở nhóm đông, ba người cùng gõ y hệt một đoạn chữ
    # dài thì không.
    raid_users_anh: int = 4

    # --- Chống ảnh/video đăng lại (xem trunglap.py) ---
    # Chỉ chạy ở những nhóm liệt kê ở đây. Trống = tắt hẳn.
    chong_trung_nhom: set[int] = field(default_factory=set)
    # Công tắc chung, để tắt nhanh trong menu mà không phải sửa danh sách nhóm.
    chong_trung: bool = True
    # Chỉ so với ảnh/video đăng trong bấy nhiêu ngày gần nhất. Chủ bot muốn ít
    # nhất một tháng: kho ảnh đăng lại sau vài tuần vẫn là trùng.
    chong_trung_ngay: int = 30
    # Lệch tối đa bấy nhiêu bit pHash (trên 63) thì coi là GIỐNG: không xoá,
    # bot reply vào tin đó cho admin xem tay.
    chong_trung_lech: int = 5
    # Lệch tối đa bấy nhiêu bit thì coi là TRÙNG và xoá. Cùng file thì luôn xoá.
    chong_trung_lech_xoa: int = 0
    # Hiện một tin báo ngắn trong nhóm (tự xoá sau 10 giây) khi xoá bản trùng.
    chong_trung_bao: bool = True

    # --- Captcha khi vào nhóm (xem captcha.py). Mặc định TẮT vì phải hiện
    # một tin trong nhóm; bật trong menu công tắc khi bị bot army tấn công. ---
    captcha: bool = False
    captcha_seconds: int = 120
    # Bấy nhiêu người vào một nhóm trong 2 phút thì tự bật captcha cho nhóm
    # đó (0 = tắt). Cửa chắn tự lên đúng lúc mà ngày thường vẫn im lặng.
    captcha_auto_joins: int = 8
    # Công tắc riêng cho phần tự bật (bật/tắt được trong menu và CLI).
    captcha_tu_dong: bool = False
    captcha_auto_minutes: int = 30

    # --- Tự học từ những lần gỡ ban (xem tuhoc.py) ---
    tu_hoc: bool = True
    # Bấy nhiêu lần /undo cho CÙNG một luật thì bot tự tắt công tắc của luật đó.
    tu_hoc_nguong: int = 5

    # Ban ở một nhóm thì đuổi luôn khỏi mọi nhóm đang quản lý.
    ban_all_groups: bool = True
    # Admin tự tay xoá (ban/kick) ai ở một nhóm thì bot lấy ID người đó và
    # xoá luôn ở mọi nhóm đang quản lý, ghi vào manual logs.
    ban_tay_moi_nhom: bool = True
    # Người bị xoá tay còn ở nhóm khác thì hỏi trước xoá thêm ở nhóm nào (bỏ
    # tick nhóm muốn giữ lại, xem kick_choice.py). Tắt = xoá ở mọi nhóm ngay.
    xoa_tay_hoi: bool = True
    # Lịch đóng/mở nhóm (xem group_hours.py): trước giờ 10 phút bot hỏi owner,
    # đúng giờ mà không ai bấm thì tự làm. Tắt đi thì phải bấm ✅ mới làm.
    lich_tu_lam: bool = True

    # Phanh tự động: ban quá nhiều trong thời gian ngắn thường là dấu hiệu một
    # luật mới đang bắt oan hàng loạt, chứ không phải bị tấn công thật.
    brake_limit: int = 5
    brake_window: int = 60

    scan_qr: bool = True
    qr_max_bytes: int = 5_000_000

    scan_ocr: bool = True
    ocr_max_bytes: int = 5_000_000
    ocr_lang: str = "vie+eng"
    ocr_max_side: int = 1600

    delete_service: set[str] = field(default_factory=set)

    whitelist_domains: set[str] = field(default_factory=set)
    allowed_usernames: set[str] = field(default_factory=set)
    allowed_phones: set[str] = field(default_factory=set)

    # Mạng tới Telegram ở VN hay chập chờn nên để rộng tay.
    connect_timeout: float = 30.0
    read_timeout: float = 30.0
    bootstrap_retries: int = 5
    proxy_url: str = ""
    force_ipv4: bool = True
    # Số tin xử lý song song. 1 = từng tin một như mặc định thư viện.
    concurrent_updates: int = 16


    # Khoá bàn phím khi chạy trên máy cá nhân (bỏ trống = không hỏi).
    start_password: str = ""
    stop_key: str = "F"

    db_path: Path = Path("antispam.db")
    log_level: str = "INFO"

    @property
    def new_member_seconds(self) -> int:
        return self.new_member_hours * 3600

    @classmethod
    def load(cls, env_file: str | os.PathLike[str] | None = None) -> "Config":
        load_dotenv(env_file or ".env")

        token = (os.getenv("BOT_TOKEN") or "").strip()
        if not token:
            raise SystemExit(
                "Thiếu BOT_TOKEN. Copy .env.example thành .env rồi điền token từ @BotFather."
            )

        action = (os.getenv("ACTION") or "ban").strip().lower()
        if action not in VALID_ACTIONS:
            raise SystemExit(f"ACTION phải là một trong {VALID_ACTIONS}, nhận được: {action!r}")

        return cls(
            token=token,
            owner_ids=_id_list("OWNER_IDS"),
            log_chat_id=_chat_id("LOG_CHAT_ID"),
            source_log_chat_id=_chat_id("SOURCE_LOG_CHAT_ID"),
            manual_log_chat_id=_chat_id("MANUAL_LOG_CHAT_ID"),
            action=action,
            mute_seconds=_int("MUTE_SECONDS", 86400),
            new_member_hours=_int("NEW_MEMBER_HOURS", 24),
            block_forwards=_bool("BLOCK_FORWARDS", True),
            block_forwards_new_only=_bool("BLOCK_FORWARDS_NEW_ONLY", False),
            block_links=_bool("BLOCK_LINKS", True),
            block_links_new_only=_bool("BLOCK_LINKS_NEW_ONLY", False),
            block_channel_senders=_bool("BLOCK_CHANNEL_SENDERS", True),
            block_mentions=_bool("BLOCK_MENTIONS", True),
            block_phones=_bool("BLOCK_PHONES", True),
            block_fake_admin=_bool("BLOCK_FAKE_ADMIN", True),
            chong_rai=_bool("CHONG_RAI", True),
            flood_msgs=_int("FLOOD_MSGS", 10),
            flood_window=float(_int("FLOOD_WINDOW", 10)),
            repeat_limit=_int("REPEAT_LIMIT", 4),
            repeat_window=float(_int("REPEAT_WINDOW", 120)),
            raid_users=_int("RAID_USERS", 3),
            raid_users_anh=_int("RAID_USERS_ANH", 4),
            chong_trung_nhom=_id_list("CHONG_TRUNG_NHOM"),
            chong_trung=_bool("CHONG_TRUNG", True),
            chong_trung_ngay=max(1, _int("CHONG_TRUNG_NGAY", 30)),
            chong_trung_lech=max(0, _int("CHONG_TRUNG_LECH", 5)),
            chong_trung_lech_xoa=max(0, _int("CHONG_TRUNG_LECH_XOA", 0)),
            chong_trung_bao=_bool("CHONG_TRUNG_BAO", True),
            captcha=_bool("CAPTCHA", False),
            captcha_seconds=max(30, _int("CAPTCHA_SECONDS", 120)),
            captcha_auto_joins=_int("CAPTCHA_AUTO_JOINS", 8),
            captcha_tu_dong=_bool("CAPTCHA_TU_DONG", False),
            captcha_auto_minutes=max(5, _int("CAPTCHA_AUTO_MINUTES", 30)),
            tu_hoc=_bool("TU_HOC", True),
            tu_hoc_nguong=_int("TU_HOC_NGUONG", 5),
            ban_all_groups=_bool("BAN_ALL_GROUPS", True),
            ban_tay_moi_nhom=_bool("BAN_TAY_MOI_NHOM", True),
            xoa_tay_hoi=_bool("XOA_TAY_HOI", True),
            lich_tu_lam=_bool("LICH_TU_LAM", True),
            brake_limit=_int("BRAKE_LIMIT", 5),
            brake_window=_int("BRAKE_WINDOW", 60),
            scan_qr=_bool("SCAN_QR", True),
            qr_max_bytes=_int("QR_MAX_BYTES", 5_000_000),
            scan_ocr=_bool("SCAN_OCR", True),
            ocr_max_bytes=_int("OCR_MAX_BYTES", 5_000_000),
            ocr_lang=(os.getenv("OCR_LANG") or "vie+eng").strip(),
            ocr_max_side=_int("OCR_MAX_SIDE", 1600),
            delete_service=_service_kinds("DELETE_SERVICE_MESSAGES", "join,leave,pin"),
            whitelist_domains=_domain_list(
                "WHITELIST_DOMAINS",
                "t.me,telegram.org,youtube.com,youtu.be,github.com,google.com,wikipedia.org",
            ),
            allowed_usernames=_username_list("ALLOWED_USERNAMES"),
            allowed_phones=_phone_list("ALLOWED_PHONES"),
            connect_timeout=float(_int("CONNECT_TIMEOUT", 30)),
            read_timeout=float(_int("READ_TIMEOUT", 30)),
            bootstrap_retries=_int("BOOTSTRAP_RETRIES", 5),
            proxy_url=(os.getenv("PROXY_URL") or "").strip(),
            force_ipv4=_bool("FORCE_IPV4", True),
            concurrent_updates=max(1, _int("CONCURRENT_UPDATES", 16)),
            start_password=(os.getenv("START_PASSWORD") or "").strip(),
            stop_key=((os.getenv("STOP_KEY") or "F").strip() or "F")[:1].upper(),
            db_path=Path((os.getenv("DB_PATH") or "antispam.db").strip()),
            log_level=(os.getenv("LOG_LEVEL") or "INFO").strip().upper(),
        )
