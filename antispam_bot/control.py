"""Bật/tắt và đổi chế độ ngay lúc chạy, không cần sửa .env hay khởi động lại.

Trạng thái lưu trong bảng bot_settings nên còn nguyên sau khi bot khởi động lại
- tạm ngưng rồi máy sập giữa chừng thì lúc lên lại vẫn đang ngưng, đúng ý người
dùng hơn là âm thầm bật lại.

Ba khoá dùng ở đây:
    pause_until   - mốc thời gian (epoch) hết tạm ngưng. 0 = không ngưng.
    action        - đè lên ACTION trong .env (ban/mute/delete/report)
    brake_at      - mốc lúc phanh tự động nhảy, để báo cho người dùng biết
"""

from __future__ import annotations

import time

from .config import VALID_ACTIONS, Config
from .storage import Storage


async def is_paused(db: Storage) -> tuple[bool, int]:
    """(đang tạm ngưng?, còn bao nhiêu giây nữa)."""
    raw = await db.get_setting("pause_until")
    if not raw:
        return False, 0
    try:
        until = int(raw)
    except ValueError:
        return False, 0
    con_lai = until - int(time.time())
    return (True, con_lai) if con_lai > 0 else (False, 0)


async def pause(db: Storage, minutes: int) -> int:
    """Tạm ngưng xử phạt. minutes <= 0 nghĩa là ngưng vô thời hạn."""
    if minutes <= 0:
        # 10 năm, coi như vô thời hạn nhưng vẫn là một con số hợp lệ.
        until = int(time.time()) + 315_360_000
    else:
        until = int(time.time()) + minutes * 60
    await db.set_setting("pause_until", str(until))
    return until


async def resume(db: Storage) -> None:
    await db.set_setting("pause_until", "0")


async def effective_action(db: Storage, cfg: Config) -> str:
    """Chế độ đang áp dụng thật sự: ưu tiên cài lúc chạy, sau đó tới .env."""
    raw = (await db.get_setting("action") or "").strip().lower()
    return raw if raw in VALID_ACTIONS else cfg.action


async def set_action(db: Storage, action: str) -> None:
    await db.set_setting("action", action)


async def clear_action(db: Storage) -> None:
    """Bỏ đè, quay về đúng ACTION trong .env."""
    await db.set_setting("action", "")


# Các công tắc bật/tắt được ngay trong bot, không phải sửa .env rồi khởi động
# lại. Giá trị lưu trong DB đè lên giá trị đọc từ .env.
CONG_TAC = {
    "scan_ocr": "Đọc chữ trong ảnh (OCR)",
    "scan_qr": "Quét mã QR",
    "ban_all_groups": "Ban là đuổi khỏi mọi nhóm",
    "ban_tay_moi_nhom": "Admin xoá tay là xoá ở mọi nhóm",
    "xoa_tay_hoi": "Xoá tay: hỏi trước, chọn nhóm giữ lại",
    "block_phones": "Chặn số điện thoại lạ",
    "block_mentions": "Chặn @ không được phép",
    "block_fake_admin": "Chặn tên giả mạo admin",
    "block_forwards": "Chặn tin chuyển tiếp",
    "block_links": "Chặn link lạ",
    "chong_rai": "Chống rải hàng loạt",
    "captcha": "Captcha khi vào nhóm",
    "captcha_tu_dong": "Tự bật captcha khi vào dồn dập",
    "chong_trung": "Xoá ảnh/video đăng lại",
    "chong_trung_bao": "Báo trong nhóm khi xoá ảnh/video trùng",
    "lich_tu_lam": "Lịch đóng/mở: không ai bấm thì tự làm",
}


async def get_flag(db: Storage, cfg: Config, ten: str) -> bool:
    """Giá trị đang áp dụng của một công tắc: ưu tiên DB, sau đó tới .env."""
    raw = await db.get_setting(f"cfg:{ten}")
    if raw in ("1", "0"):
        return raw == "1"
    return bool(getattr(cfg, ten, False))


async def danh_dau_doi(db: Storage) -> None:
    """Báo cho bot đang chạy: cấu hình/danh sách vừa đổi, bỏ cache luật đi.

    Bot nướng công tắc và acc seeding vào cache luật 60 giây. CLI ghi thẳng
    database thì bot không hay biết; đổi con số này là cách rẻ nhất để mọi
    tiến trình đang chạy nạp lại ở tin nhắn kế tiếp - một lượt đọc 6µs.
    """
    await db.set_setting("cfg:version", str(time.time_ns()))


async def set_flag(db: Storage, ten: str, bat: bool) -> None:
    await db.set_setting(f"cfg:{ten}", "1" if bat else "0")
    await danh_dau_doi(db)


async def all_flags(db: Storage, cfg: Config) -> dict[str, bool]:
    return {ten: await get_flag(db, cfg, ten) for ten in CONG_TAC}


async def note_brake(db: Storage) -> None:
    await db.set_setting("brake_at", str(int(time.time())))


async def brake_info(db: Storage) -> int:
    raw = await db.get_setting("brake_at")
    try:
        return int(raw) if raw else 0
    except ValueError:
        return 0
