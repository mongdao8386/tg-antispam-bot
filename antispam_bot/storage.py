"""Lưu trữ SQLite: theo dõi thành viên mới, lịch sử vi phạm, whitelist theo nhóm."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Callable

from .vantay import cac_bang, giong_nhau, lech, sang_sqlite, tu_sqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    chat_id     INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    first_seen  INTEGER NOT NULL,
    msg_count   INTEGER NOT NULL DEFAULT 0,
    trusted     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, user_id)
);

CREATE TABLE IF NOT EXISTS offences (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id   INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    ts        INTEGER NOT NULL,
    score     INTEGER NOT NULL,
    action    TEXT    NOT NULL,
    reasons   TEXT    NOT NULL,
    excerpt   TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_offences_user ON offences (chat_id, user_id);

CREATE TABLE IF NOT EXISTS chat_whitelist (
    chat_id INTEGER NOT NULL,
    domain  TEXT    NOT NULL,
    PRIMARY KEY (chat_id, domain)
);

-- Người dùng được phép chuyển tiếp tin (ngoại lệ của BLOCK_FORWARDS)
CREATE TABLE IF NOT EXISTS forward_whitelist (
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (chat_id, user_id)
);

-- Người/kênh bị chặn cứng bất kể điểm số
CREATE TABLE IF NOT EXISTS blacklist (
    chat_id   INTEGER NOT NULL,
    entity_id INTEGER NOT NULL,
    PRIMARY KEY (chat_id, entity_id)
);

-- @username được phép nhắc tới (lưu chữ thường, không có dấu @)
CREATE TABLE IF NOT EXISTS username_whitelist (
    chat_id  INTEGER NOT NULL,
    username TEXT    NOT NULL,
    PRIMARY KEY (chat_id, username)
);

-- Số điện thoại được phép xuất hiện
CREATE TABLE IF NOT EXISTS phone_whitelist (
    chat_id INTEGER NOT NULL,
    phone   TEXT    NOT NULL,
    PRIMARY KEY (chat_id, phone)
);

-- Ai đã bấm Start với bot trong chat riêng. Dùng để nhận diện acc seeding:
-- kẻ spam không bao giờ bấm Start với bot chống spam.
CREATE TABLE IF NOT EXISTS starters (
    user_id  INTEGER PRIMARY KEY,
    name     TEXT    NOT NULL DEFAULT '',
    username TEXT    NOT NULL DEFAULT '',
    ts       INTEGER NOT NULL
);

-- Cài đặt chung của bot (key-value)
CREATE TABLE IF NOT EXISTS bot_settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Bot admin toàn cục (không phụ thuộc nhóm, được thêm bởi owner)
CREATE TABLE IF NOT EXISTS bot_admins (
    user_id INTEGER PRIMARY KEY
);

-- Từ/cụm từ cấm per-group: nhắn là bị ban ngay
CREATE TABLE IF NOT EXISTS keyword_blacklist (
    chat_id INTEGER NOT NULL,
    phrase  TEXT    NOT NULL,
    PRIMARY KEY (chat_id, phrase)
);

-- Bộ nhớ nội dung, dùng cho luật "nhiều tài khoản cùng đăng một bài".
-- Cố ý KHÔNG có chat_id ở bảng noi_dung: chiến dịch rải trải khắp mọi nhóm,
-- đếm riêng từng nhóm là mù trước đúng thứ nguy hiểm nhất.
-- loai: 't' = vân tay chữ (SimHash), 'a' = vân tay ảnh (pHash). Hai loại
-- dùng chung bảng vì cùng khuôn 64 bit và cùng cách tra băng, nhưng KHÔNG BAO
-- GIỜ được lẫn nhau - nên loại nằm trong khoá chính.
CREATE TABLE IF NOT EXISTS noi_dung (
    van_tay  INTEGER NOT NULL,
    loai     TEXT    NOT NULL DEFAULT 't',
    mau      TEXT    NOT NULL DEFAULT '',
    lan_cuoi INTEGER NOT NULL,
    PRIMARY KEY (van_tay, loai)
);

-- Ai đã đăng bài đó, ở nhóm nào. Khoá chính có user_id nên một người
-- đăng lại mười lần vẫn chỉ tính là một tài khoản.
CREATE TABLE IF NOT EXISTS noi_dung_acc (
    van_tay INTEGER NOT NULL,
    loai    TEXT    NOT NULL DEFAULT 't',
    user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    ts      INTEGER NOT NULL,
    PRIMARY KEY (van_tay, loai, user_id)
);

-- Chỉ mục băng, để tra vân tay GẦN GIỐNG mà không phải quét cả bảng.
-- Xem giải thích nguyên lý chuồng bồ câu trong vantay.py.
CREATE TABLE IF NOT EXISTS noi_dung_bang (
    bang    INTEGER NOT NULL,
    khoa    INTEGER NOT NULL,
    van_tay INTEGER NOT NULL,
    loai    TEXT    NOT NULL DEFAULT 't',
    PRIMARY KEY (bang, khoa, van_tay, loai)
);

-- Nội dung admin đã tha: nhóm có thể có bài đăng lặp lại hợp lệ (nội quy,
-- thông báo định kỳ) mà nhiều người cùng chép lại.
CREATE TABLE IF NOT EXISTS noi_dung_tha (
    van_tay INTEGER NOT NULL,
    loai    TEXT    NOT NULL DEFAULT 't',
    PRIMARY KEY (van_tay, loai)
);

-- Người đã qua captcha ở bất kỳ nhóm nào. Qua một lần là mọi nhóm không hỏi
-- lại (trong NHO_NGAY ngày) - xem captcha.py.
CREATE TABLE IF NOT EXISTS captcha_da_qua (
    user_id INTEGER PRIMARY KEY,
    ts      INTEGER NOT NULL
);

-- Mỗi lần admin gỡ ban là một phiếu "luật này bắt sai". Xem tuhoc.py.
CREATE TABLE IF NOT EXISTS phan_hoi (
    luat     TEXT PRIMARY KEY,
    so_lan   INTEGER NOT NULL DEFAULT 0,
    lan_cuoi INTEGER NOT NULL,
    vi_du    TEXT    NOT NULL DEFAULT ''
);

-- Ảnh/video đã đăng ở những nhóm bật chống trùng (xem trunglap.py). Chỉ giữ
-- CHONG_TRUNG_NGAY ngày gần nhất, phần cũ hơn dọn mỗi ngày.
CREATE TABLE IF NOT EXISTS media_hashes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    media_type TEXT    NOT NULL,             -- 'photo' | 'video'
    file_hash  TEXT    NOT NULL DEFAULT '',  -- pHash hex; video: 3 khung cách nhau dấu phẩy
    file_uid   TEXT    NOT NULL DEFAULT '',  -- file_unique_id của Telegram
    duration   INTEGER NOT NULL DEFAULT 0,   -- giây, chỉ video
    created_at INTEGER NOT NULL
);
-- Chỉ mục PHỦ: chứa sẵn cột vân tay nên lượt so khỏi nhảy vào từng dòng của
-- bảng. Đo với 30 nghìn ảnh: 75ms -> 33ms mỗi ảnh mới.
CREATE INDEX IF NOT EXISTS idx_media_hashes_so
    ON media_hashes (chat_id, media_type, created_at, file_hash, duration);
CREATE INDEX IF NOT EXISTS idx_media_hashes_uid ON media_hashes (chat_id, file_uid);

-- Nhóm mà acc seeding cần vào (xem thamgia.py). `link` đã chuẩn hoá:
-- "t.me/tennhom" hoặc "t.me/+maMoi".
CREATE TABLE IF NOT EXISTS nhom_tham_gia (
    link TEXT PRIMARY KEY,
    ten  TEXT    NOT NULL DEFAULT '',
    ts   INTEGER NOT NULL
);

-- Acc seeding chọn cách vào nhóm: 'auto' (bot đăng nhập hộ rồi tự vào),
-- 'tay' (tự bấm link), '' (chưa trả lời). `phien` là StringSession của
-- Telethon - cầm nó là cầm cả tài khoản, nên chỉ có khi chọn 'auto'.
CREATE TABLE IF NOT EXISTS seeding_tham_gia (
    user_id INTEGER PRIMARY KEY,
    che_do  TEXT    NOT NULL DEFAULT '',
    phien   TEXT    NOT NULL DEFAULT '',
    ts      INTEGER NOT NULL
);

-- Kết quả từng lần cho một acc vào một nhóm, để không vào lại nhóm đã vào.
-- ket_qua: 'ok' | 'cho_duyet' | 'loi:<lý do>'
CREATE TABLE IF NOT EXISTS da_tham_gia (
    user_id INTEGER NOT NULL,
    link    TEXT    NOT NULL,
    ket_qua TEXT    NOT NULL,
    ts      INTEGER NOT NULL,
    PRIMARY KEY (user_id, link)
);
"""


# chat_id = 0 nghĩa là "áp dụng cho mọi nhóm" (cài từ chat riêng với bot).
GLOBAL = 0


class Storage:
    def __init__(self, path: Path):
        self._path = path
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        # Với WAL, NORMAL vẫn an toàn trước khi ứng dụng sập (chỉ mất giao dịch
        # cuối nếu MẤT ĐIỆN đột ngột) nhưng bỏ được fsync mỗi lần commit.
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Thêm cột mới vào bảng đã tồn tại từ bản cũ.

        CREATE TABLE IF NOT EXISTS không đụng tới bảng đã có, nên cột thêm sau
        phải tự vá ở đây - nếu không, database cũ sẽ thiếu cột và sập.
        """
        # Bộ nhớ nội dung là bộ NHỚ TẠM có thể dựng lại, không phải dữ liệu
        # gốc. Bản cũ chưa có cột `loai` (chưa phân biệt vân tay chữ với vân
        # tay ảnh) nên dựng lại từ đầu, gọn hơn nhiều so với vá từng dòng.
        nd = {r[1] for r in self._conn.execute("PRAGMA table_info(noi_dung)")}
        if nd and "loai" not in nd:
            for bang in ("noi_dung_acc", "noi_dung_bang", "noi_dung_tha", "noi_dung"):
                self._conn.execute(f"DROP TABLE IF EXISTS {bang}")
            self._conn.executescript(SCHEMA)

        # Bản đầu của chống trùng dùng chỉ mục không phủ, thay bằng idx_media_hashes_so.
        self._conn.execute("DROP INDEX IF EXISTS idx_media_hashes_chat")

        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(offences)")}
        if "name" not in cols:
            # Lưu tên người bị xử lý để /lastbans đọc được, khỏi phải gọi API.
            self._conn.execute(
                "ALTER TABLE offences ADD COLUMN name TEXT NOT NULL DEFAULT ''"
            )
        if "van_tay" not in cols:
            # Vân tay nội dung lúc bị ban, để /undo tha được đúng thứ đã bắt
            # sai - nhất là với ảnh, vốn không có chữ nào để dựng lại vân tay.
            self._conn.execute(
                "ALTER TABLE offences ADD COLUMN van_tay INTEGER NOT NULL DEFAULT 0"
            )
            self._conn.execute(
                "ALTER TABLE offences ADD COLUMN loai_vt TEXT NOT NULL DEFAULT ''"
            )

    def close(self) -> None:
        self._conn.close()

    # -- helpers ----------------------------------------------------------

    async def _run(self, fn, *args):
        """Chạy thẳng trên event loop, KHÔNG đẩy sang thread.

        Các truy vấn ở đây đều là tra cứu theo khoá chính trên bảng nhỏ, mất
        khoảng 6µs. Đẩy qua asyncio.to_thread tốn thêm ~200µs điều phối - tức
        là chậm hơn 30 lần so với việc chỉ chặn event loop đúng 6µs đó.
        Vì mọi thứ chạy trên một luồng nên cũng không cần khoá.
        """
        return fn(*args)

    # -- members ----------------------------------------------------------

    def _touch_member(self, chat_id: int, user_id: int) -> tuple[int, int, bool]:
        now = int(time.time())
        cur = self._conn.execute(
            "SELECT first_seen, msg_count, trusted FROM members WHERE chat_id=? AND user_id=?",
            (chat_id, user_id),
        )
        row = cur.fetchone()
        if row is None:
            self._conn.execute(
                "INSERT INTO members (chat_id, user_id, first_seen, msg_count) VALUES (?,?,?,1)",
                (chat_id, user_id, now),
            )
            self._conn.commit()
            return now, 1, False
        first_seen, msg_count, trusted = row
        self._conn.execute(
            "UPDATE members SET msg_count = msg_count + 1 WHERE chat_id=? AND user_id=?",
            (chat_id, user_id),
        )
        self._conn.commit()
        return first_seen, msg_count + 1, bool(trusted)

    async def touch_member(self, chat_id: int, user_id: int) -> tuple[int, int, bool]:
        """Ghi nhận một tin nhắn. Trả về (first_seen, msg_count, trusted)."""
        return await self._run(self._touch_member, chat_id, user_id)

    def _mark_joined(self, chat_id: int, user_id: int) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO members (chat_id, user_id, first_seen) VALUES (?,?,?)",
            (chat_id, user_id, int(time.time())),
        )
        self._conn.commit()

    async def mark_joined(self, chat_id: int, user_id: int) -> None:
        await self._run(self._mark_joined, chat_id, user_id)

    def _is_trusted(self, chat_id: int, user_id: int) -> bool:
        cur = self._conn.execute(
            "SELECT trusted FROM members WHERE chat_id=? AND user_id=?", (chat_id, user_id)
        )
        row = cur.fetchone()
        return bool(row and row[0])

    async def is_trusted(self, chat_id: int, user_id: int) -> bool:
        """Tra không ghi gì - khác touch_member vốn cộng thêm một tin nhắn."""
        return await self._run(self._is_trusted, chat_id, user_id)

    def _set_trusted(self, chat_id: int, user_id: int, trusted: bool) -> None:
        self._conn.execute(
            "INSERT INTO members (chat_id, user_id, first_seen, trusted) VALUES (?,?,?,?) "
            "ON CONFLICT(chat_id, user_id) DO UPDATE SET trusted=excluded.trusted",
            (chat_id, user_id, int(time.time()), int(trusted)),
        )
        self._conn.commit()

    async def set_trusted(self, chat_id: int, user_id: int, trusted: bool = True) -> None:
        await self._run(self._set_trusted, chat_id, user_id, trusted)

    def _forget_member(self, chat_id: int, user_id: int) -> int:
        cur = self._conn.execute(
            "DELETE FROM members WHERE chat_id=? AND user_id=?", (chat_id, user_id)
        )
        self._conn.commit()
        return cur.rowcount

    async def forget_member(self, chat_id: int, user_id: int) -> int:
        """Xoá khỏi bảng thành viên. Dùng sau khi ban - người đã bị đá ra khỏi
        nhóm thì không nên còn nằm trong danh sách thành viên nữa."""
        return await self._run(self._forget_member, chat_id, user_id)

    # -- offences ---------------------------------------------------------

    def _count_offences(self, chat_id: int, user_id: int) -> int:
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM offences WHERE chat_id=? AND user_id=?", (chat_id, user_id)
        )
        return int(cur.fetchone()[0])

    async def count_offences(self, chat_id: int, user_id: int) -> int:
        return await self._run(self._count_offences, chat_id, user_id)

    def _log_offence(
        self, chat_id: int, user_id: int, score: int, action: str,
        reasons: str, excerpt: str, name: str, van_tay: int, loai_vt: str,
    ) -> None:
        self._conn.execute(
            "INSERT INTO offences (chat_id, user_id, ts, score, action, reasons,"
            " excerpt, name, van_tay, loai_vt) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (chat_id, user_id, int(time.time()), score, action, reasons,
             excerpt[:400], name[:80], sang_sqlite(van_tay) if van_tay else 0, loai_vt),
        )
        self._conn.commit()

    async def log_offence(
        self, chat_id: int, user_id: int, score: int, action: str,
        reasons: str, excerpt: str = "", name: str = "",
        van_tay: int = 0, loai_vt: str = "",
    ) -> None:
        await self._run(
            self._log_offence, chat_id, user_id, score, action, reasons, excerpt,
            name, van_tay, loai_vt,
        )

    def _recent_bans(self, limit: int) -> list[tuple]:
        cur = self._conn.execute(
            "SELECT id, chat_id, user_id, ts, score, reasons, excerpt, name, van_tay, loai_vt "
            "FROM offences WHERE action IN ('ban','mute') ORDER BY ts DESC, id DESC LIMIT ?",
            (limit,),
        )
        return cur.fetchall()

    async def recent_bans(self, limit: int = 10) -> list[tuple]:
        """Các lượt ban/mute gần nhất trên MỌI nhóm, mới nhất trước."""
        return await self._run(self._recent_bans, limit)

    def _banned_user_ids(self) -> list[int]:
        cur = self._conn.execute(
            "SELECT DISTINCT user_id FROM offences WHERE action IN ('ban','mute') "
            "AND user_id > 0 ORDER BY user_id"
        )
        return [r[0] for r in cur.fetchall()]

    async def banned_user_ids(self) -> list[int]:
        """Mọi user_id từng bị ban/mute, không trùng lặp."""
        return await self._run(self._banned_user_ids)

    def _ban_cua(self, user_id: int) -> list[tuple[int, int, int]]:
        cur = self._conn.execute(
            "SELECT chat_id, user_id, MAX(ts) FROM offences"
            " WHERE user_id=? AND action IN ('ban','mute') GROUP BY chat_id",
            (user_id,),
        )
        return [(int(c), int(u), int(t)) for c, u, t in cur.fetchall()]

    async def ban_cua(self, user_id: int) -> list[tuple[int, int, int]]:
        """(chat_id, user_id, lần cuối) của mọi nhóm mà người này từng bị ban."""
        return await self._run(self._ban_cua, user_id)

    def _banned_pairs(self) -> set[tuple[int, int]]:
        cur = self._conn.execute(
            "SELECT DISTINCT chat_id, user_id FROM offences WHERE action IN ('ban','mute')"
        )
        return {(r[0], r[1]) for r in cur.fetchall()}

    async def banned_pairs(self) -> set[tuple[int, int]]:
        """Các cặp (nhóm, người) đã ban rồi - để khỏi gọi API lại lần nữa."""
        return await self._run(self._banned_pairs)

    def _count_recent_bans(self, seconds: int) -> int:
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM offences WHERE action IN ('ban','mute') AND ts >= ?",
            (int(time.time()) - seconds,),
        )
        return int(cur.fetchone()[0])

    async def count_recent_bans(self, seconds: int = 60) -> int:
        return await self._run(self._count_recent_bans, seconds)

    def _clear_offences(self, chat_id: int, user_id: int) -> int:
        cur = self._conn.execute(
            "DELETE FROM offences WHERE chat_id=? AND user_id=?", (chat_id, user_id)
        )
        self._conn.commit()
        return cur.rowcount

    async def clear_offences(self, chat_id: int, user_id: int) -> int:
        return await self._run(self._clear_offences, chat_id, user_id)

    def _stats(self, chat_id: int) -> tuple[int, int, int]:
        cur = self._conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(action='ban'), 0), "
            "COALESCE(SUM(ts > ?), 0) FROM offences WHERE chat_id=?",
            (int(time.time()) - 86400, chat_id),
        )
        total, bans, last_day = cur.fetchone()
        return int(total), int(bans), int(last_day)

    async def stats(self, chat_id: int) -> tuple[int, int, int]:
        """(tổng vi phạm, số lần ban, số vi phạm 24h qua)."""
        return await self._run(self._stats, chat_id)

    # -- whitelist theo nhóm ----------------------------------------------

    def _get_whitelist(self, chat_id: int) -> set[str]:
        """Domain của nhóm + domain chung (chat_id=0)."""
        cur = self._conn.execute(
            "SELECT domain FROM chat_whitelist WHERE chat_id IN (?, ?)", (chat_id, GLOBAL)
        )
        return {r[0] for r in cur.fetchall()}

    async def get_whitelist(self, chat_id: int) -> set[str]:
        return await self._run(self._get_whitelist, chat_id)

    def _get_whitelist_own(self, chat_id: int) -> set[str]:
        """Chỉ domain đăng ký riêng cho chat_id này (dùng để hiển thị)."""
        cur = self._conn.execute("SELECT domain FROM chat_whitelist WHERE chat_id=?", (chat_id,))
        return {r[0] for r in cur.fetchall()}

    async def get_whitelist_own(self, chat_id: int) -> set[str]:
        return await self._run(self._get_whitelist_own, chat_id)

    def _add_whitelist(self, chat_id: int, domain: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO chat_whitelist (chat_id, domain) VALUES (?,?)",
            (chat_id, domain),
        )
        self._conn.commit()

    async def add_whitelist(self, chat_id: int, domain: str) -> None:
        await self._run(self._add_whitelist, chat_id, domain)

    def _remove_whitelist(self, chat_id: int, domain: str) -> int:
        cur = self._conn.execute(
            "DELETE FROM chat_whitelist WHERE chat_id=? AND domain=?", (chat_id, domain)
        )
        self._conn.commit()
        return cur.rowcount

    async def remove_whitelist(self, chat_id: int, domain: str) -> int:
        return await self._run(self._remove_whitelist, chat_id, domain)

    # -- forward whitelist ------------------------------------------------

    def _in_fwd_whitelist(self, chat_id: int, user_id: int) -> bool:
        """Có trong danh sách của nhóm này, hoặc danh sách chung."""
        cur = self._conn.execute(
            "SELECT 1 FROM forward_whitelist WHERE chat_id IN (?, ?) AND user_id=?",
            (chat_id, GLOBAL, user_id),
        )
        return cur.fetchone() is not None

    async def in_fwd_whitelist(self, chat_id: int, user_id: int) -> bool:
        return await self._run(self._in_fwd_whitelist, chat_id, user_id)

    def _get_fwd_whitelist(self, chat_id: int) -> list[int]:
        cur = self._conn.execute(
            "SELECT user_id FROM forward_whitelist WHERE chat_id=?", (chat_id,)
        )
        return [r[0] for r in cur.fetchall()]

    async def get_fwd_whitelist(self, chat_id: int) -> list[int]:
        return await self._run(self._get_fwd_whitelist, chat_id)

    def _add_fwd_whitelist(self, chat_id: int, user_id: int) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO forward_whitelist (chat_id, user_id) VALUES (?,?)",
            (chat_id, user_id),
        )
        self._conn.commit()

    async def add_fwd_whitelist(self, chat_id: int, user_id: int) -> None:
        await self._run(self._add_fwd_whitelist, chat_id, user_id)

    def _remove_fwd_whitelist(self, chat_id: int, user_id: int) -> int:
        cur = self._conn.execute(
            "DELETE FROM forward_whitelist WHERE chat_id=? AND user_id=?", (chat_id, user_id)
        )
        self._conn.commit()
        return cur.rowcount

    async def remove_fwd_whitelist(self, chat_id: int, user_id: int) -> int:
        return await self._run(self._remove_fwd_whitelist, chat_id, user_id)

    def _count_fwd_whitelist(self, chat_id: int) -> int:
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM forward_whitelist WHERE chat_id=?", (chat_id,)
        )
        return int(cur.fetchone()[0])

    async def count_fwd_whitelist(self, chat_id: int) -> int:
        return await self._run(self._count_fwd_whitelist, chat_id)

    # -- blacklist (chặn cứng user/kênh) ---------------------------------

    def _in_blacklist(self, chat_id: int, entity_id: int) -> bool:
        """Bị chặn ở nhóm này, hoặc bị chặn chung ở mọi nhóm."""
        cur = self._conn.execute(
            "SELECT 1 FROM blacklist WHERE chat_id IN (?, ?) AND entity_id=?",
            (chat_id, GLOBAL, entity_id),
        )
        return cur.fetchone() is not None

    async def in_blacklist(self, chat_id: int, entity_id: int) -> bool:
        return await self._run(self._in_blacklist, chat_id, entity_id)

    def _get_blacklist(self, chat_id: int) -> list[int]:
        cur = self._conn.execute(
            "SELECT entity_id FROM blacklist WHERE chat_id=?", (chat_id,)
        )
        return [r[0] for r in cur.fetchall()]

    async def get_blacklist(self, chat_id: int) -> list[int]:
        return await self._run(self._get_blacklist, chat_id)

    def _add_blacklist(self, chat_id: int, entity_id: int) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO blacklist (chat_id, entity_id) VALUES (?,?)",
            (chat_id, entity_id),
        )
        self._conn.commit()

    async def add_blacklist(self, chat_id: int, entity_id: int) -> None:
        await self._run(self._add_blacklist, chat_id, entity_id)

    def _remove_blacklist(self, chat_id: int, entity_id: int) -> int:
        cur = self._conn.execute(
            "DELETE FROM blacklist WHERE chat_id=? AND entity_id=?", (chat_id, entity_id)
        )
        self._conn.commit()
        return cur.rowcount

    async def remove_blacklist(self, chat_id: int, entity_id: int) -> int:
        return await self._run(self._remove_blacklist, chat_id, entity_id)

    def _count_blacklist(self, chat_id: int) -> int:
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM blacklist WHERE chat_id=?", (chat_id,)
        )
        return int(cur.fetchone()[0])

    async def count_blacklist(self, chat_id: int) -> int:
        return await self._run(self._count_blacklist, chat_id)

    # -- @username được phép ----------------------------------------------

    def _get_usernames(self, chat_id: int) -> set[str]:
        """Của nhóm + dùng chung (chat_id=0)."""
        cur = self._conn.execute(
            "SELECT username FROM username_whitelist WHERE chat_id IN (?, ?)", (chat_id, GLOBAL)
        )
        return {r[0] for r in cur.fetchall()}

    async def get_usernames(self, chat_id: int) -> set[str]:
        return await self._run(self._get_usernames, chat_id)

    def _get_usernames_own(self, chat_id: int) -> set[str]:
        cur = self._conn.execute(
            "SELECT username FROM username_whitelist WHERE chat_id=?", (chat_id,)
        )
        return {r[0] for r in cur.fetchall()}

    async def get_usernames_own(self, chat_id: int) -> set[str]:
        return await self._run(self._get_usernames_own, chat_id)

    def _add_username(self, chat_id: int, username: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO username_whitelist (chat_id, username) VALUES (?,?)",
            (chat_id, username),
        )
        self._conn.commit()

    async def add_username(self, chat_id: int, username: str) -> None:
        await self._run(self._add_username, chat_id, username)

    def _remove_username(self, chat_id: int, username: str) -> int:
        cur = self._conn.execute(
            "DELETE FROM username_whitelist WHERE chat_id=? AND username=?", (chat_id, username)
        )
        self._conn.commit()
        return cur.rowcount

    async def remove_username(self, chat_id: int, username: str) -> int:
        return await self._run(self._remove_username, chat_id, username)

    def _count_usernames(self, chat_id: int) -> int:
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM username_whitelist WHERE chat_id=?", (chat_id,)
        )
        return int(cur.fetchone()[0])

    async def count_usernames(self, chat_id: int) -> int:
        return await self._run(self._count_usernames, chat_id)

    # -- số điện thoại được phép ------------------------------------------

    def _get_phones(self, chat_id: int) -> set[str]:
        cur = self._conn.execute(
            "SELECT phone FROM phone_whitelist WHERE chat_id IN (?, ?)", (chat_id, GLOBAL)
        )
        return {r[0] for r in cur.fetchall()}

    async def get_phones(self, chat_id: int) -> set[str]:
        return await self._run(self._get_phones, chat_id)

    def _get_phones_own(self, chat_id: int) -> set[str]:
        cur = self._conn.execute(
            "SELECT phone FROM phone_whitelist WHERE chat_id=?", (chat_id,)
        )
        return {r[0] for r in cur.fetchall()}

    async def get_phones_own(self, chat_id: int) -> set[str]:
        return await self._run(self._get_phones_own, chat_id)

    def _add_phone(self, chat_id: int, phone: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO phone_whitelist (chat_id, phone) VALUES (?,?)",
            (chat_id, phone),
        )
        self._conn.commit()

    async def add_phone(self, chat_id: int, phone: str) -> None:
        await self._run(self._add_phone, chat_id, phone)

    def _remove_phone(self, chat_id: int, phone: str) -> int:
        cur = self._conn.execute(
            "DELETE FROM phone_whitelist WHERE chat_id=? AND phone=?", (chat_id, phone)
        )
        self._conn.commit()
        return cur.rowcount

    async def remove_phone(self, chat_id: int, phone: str) -> int:
        return await self._run(self._remove_phone, chat_id, phone)

    def _count_phones(self, chat_id: int) -> int:
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM phone_whitelist WHERE chat_id=?", (chat_id,)
        )
        return int(cur.fetchone()[0])

    async def count_phones(self, chat_id: int) -> int:
        return await self._run(self._count_phones, chat_id)

    # -- người đã bấm Start -----------------------------------------------

    def _add_starter(self, user_id: int, name: str, username: str) -> None:
        self._conn.execute(
            "INSERT INTO starters (user_id, name, username, ts) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, username=excluded.username",
            (user_id, name[:80], username[:40], int(time.time())),
        )
        self._conn.commit()

    async def add_starter(self, user_id: int, name: str = "", username: str = "") -> None:
        await self._run(self._add_starter, user_id, name, username)

    def _get_starters(self) -> list[tuple[int, str, str, int]]:
        cur = self._conn.execute(
            "SELECT user_id, name, username, ts FROM starters ORDER BY ts DESC"
        )
        return cur.fetchall()

    def _tim_uid_theo_username(self, username: str) -> int | None:
        u = username.lstrip("@").strip().lower()
        if not u:
            return None
        cur = self._conn.execute(
            "SELECT user_id FROM starters WHERE lower(username)=? ORDER BY ts DESC LIMIT 1", (u,)
        )
        row = cur.fetchone()
        return int(row[0]) if row else None

    async def tim_uid_theo_username(self, username: str) -> int | None:
        """ID của người đã bấm Start có @username này. None nếu chưa từng bấm."""
        return await self._run(self._tim_uid_theo_username, username)

    async def get_starters(self) -> list[tuple[int, str, str, int]]:
        """Danh sách (id, tên, @username, lúc bấm Start), mới nhất trước."""
        return await self._run(self._get_starters)

    def _remove_starter(self, user_id: int) -> int:
        cur = self._conn.execute("DELETE FROM starters WHERE user_id=?", (user_id,))
        self._conn.commit()
        return cur.rowcount

    async def remove_starter(self, user_id: int) -> int:
        return await self._run(self._remove_starter, user_id)

    # -- cài đặt bot (key-value) ------------------------------------------

    def _get_setting(self, key: str) -> str | None:
        cur = self._conn.execute("SELECT value FROM bot_settings WHERE key=?", (key,))
        row = cur.fetchone()
        return row[0] if row else None

    async def get_setting(self, key: str) -> str | None:
        return await self._run(self._get_setting, key)

    def _set_setting(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO bot_settings (key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self._conn.commit()

    async def set_setting(self, key: str, value: str) -> None:
        await self._run(self._set_setting, key, value)

    # -- bot admins (toàn cục) --------------------------------------------

    def _is_bot_admin(self, user_id: int) -> bool:
        cur = self._conn.execute("SELECT 1 FROM bot_admins WHERE user_id=?", (user_id,))
        return cur.fetchone() is not None

    async def is_bot_admin(self, user_id: int) -> bool:
        return await self._run(self._is_bot_admin, user_id)

    def _get_bot_admins(self) -> list[int]:
        cur = self._conn.execute("SELECT user_id FROM bot_admins ORDER BY user_id")
        return [r[0] for r in cur.fetchall()]

    async def get_bot_admins(self) -> list[int]:
        return await self._run(self._get_bot_admins)

    def _add_bot_admin(self, user_id: int) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO bot_admins (user_id) VALUES (?)", (user_id,)
        )
        self._conn.commit()

    async def add_bot_admin(self, user_id: int) -> None:
        await self._run(self._add_bot_admin, user_id)

    def _remove_bot_admin(self, user_id: int) -> int:
        cur = self._conn.execute("DELETE FROM bot_admins WHERE user_id=?", (user_id,))
        self._conn.commit()
        return cur.rowcount

    async def remove_bot_admin(self, user_id: int) -> int:
        return await self._run(self._remove_bot_admin, user_id)

    # -- keyword blacklist (per-group) ------------------------------------

    def _get_keywords(self, chat_id: int) -> list[str]:
        """Chỉ từ cấm đăng ký riêng cho chat_id này (dùng để hiển thị)."""
        cur = self._conn.execute(
            "SELECT phrase FROM keyword_blacklist WHERE chat_id=? ORDER BY phrase", (chat_id,)
        )
        return [r[0] for r in cur.fetchall()]

    async def get_keywords(self, chat_id: int) -> list[str]:
        return await self._run(self._get_keywords, chat_id)

    def _get_keywords_effective(self, chat_id: int) -> list[str]:
        """Từ cấm của nhóm + từ cấm chung (chat_id=0) — dùng khi quét tin nhắn."""
        cur = self._conn.execute(
            "SELECT DISTINCT phrase FROM keyword_blacklist WHERE chat_id IN (?, ?)",
            (chat_id, GLOBAL),
        )
        return [r[0] for r in cur.fetchall()]

    async def get_keywords_effective(self, chat_id: int) -> list[str]:
        return await self._run(self._get_keywords_effective, chat_id)

    def _add_keyword(self, chat_id: int, phrase: str) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO keyword_blacklist (chat_id, phrase) VALUES (?,?)",
            (chat_id, phrase),
        )
        self._conn.commit()

    async def add_keyword(self, chat_id: int, phrase: str) -> None:
        await self._run(self._add_keyword, chat_id, phrase)

    def _remove_keyword(self, chat_id: int, phrase: str) -> int:
        cur = self._conn.execute(
            "DELETE FROM keyword_blacklist WHERE chat_id=? AND phrase=?", (chat_id, phrase)
        )
        self._conn.commit()
        return cur.rowcount

    async def remove_keyword(self, chat_id: int, phrase: str) -> int:
        return await self._run(self._remove_keyword, chat_id, phrase)

    def _count_keywords(self, chat_id: int) -> int:
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM keyword_blacklist WHERE chat_id=?", (chat_id,)
        )
        return int(cur.fetchone()[0])

    async def count_keywords(self, chat_id: int) -> int:
        return await self._run(self._count_keywords, chat_id)

    # -- bộ nhớ nội dung (chống rải xuyên nhóm) ----------------------------

    # Mỗi băng chỉ tra tối đa bấy nhiêu dòng. Chặn trường hợp một khoá băng
    # bị dồn quá nhiều nội dung làm chậm mọi tin nhắn.
    _TRAN_UNG_VIEN = 200

    def _tim_gan_giong(self, vt: int, loai: str = "t") -> int | None:
        """Vân tay đã có nào gần giống vt nhất? None nếu chưa từng thấy."""
        # Một truy vấn cho cả 8 băng, không phải 8 lượt: đo được nhanh hơn 3
        # lần, vì mỗi lượt gọi SQLite đều mất chi phí cố định.
        bang = cac_bang(vt)
        cho = ",".join(["(?,?)"] * len(bang))
        tham: list[int] = []
        for b, k in bang:
            tham += [b, k]
        cur = self._conn.execute(
            f"SELECT DISTINCT van_tay FROM noi_dung_bang WHERE loai=? AND (bang,khoa) IN"
            f" (VALUES {cho}) LIMIT ?",
            (loai, *tham, self._TRAN_UNG_VIEN),
        )
        ung_vien = {tu_sqlite(v) for (v,) in cur}
        gan = [u for u in ung_vien if giong_nhau(vt, u)]
        return min(gan, key=lambda u: lech(vt, u)) if gan else None

    def _ghi_noi_dung(
        self, vt: int, mau: str, user_id: int, chat_id: int, loai: str = "t"
    ) -> tuple[int, int]:
        """Ghi nhận một lần đăng. Trả về (vân tay gộp, số tài khoản đã đăng).

        Bài gần giống bài đã có thì gộp vào vân tay cũ, nên kẻ spam xào lại
        vài chữ mỗi lần đăng vẫn bị đếm chung một chiến dịch.
        """
        now = int(time.time())
        chinh = self._tim_gan_giong(vt, loai)
        if chinh is None:
            chinh = vt
            self._conn.execute(
                "INSERT OR IGNORE INTO noi_dung (van_tay, loai, mau, lan_cuoi)"
                " VALUES (?,?,?,?)",
                (sang_sqlite(chinh), loai, mau[:200], now),
            )
            self._conn.executemany(
                "INSERT OR IGNORE INTO noi_dung_bang (bang, khoa, van_tay, loai)"
                " VALUES (?,?,?,?)",
                [(b, k, sang_sqlite(chinh), loai) for b, k in cac_bang(chinh)],
            )
        else:
            self._conn.execute(
                "UPDATE noi_dung SET lan_cuoi=? WHERE van_tay=? AND loai=?",
                (now, sang_sqlite(chinh), loai),
            )

        self._conn.execute(
            "INSERT OR IGNORE INTO noi_dung_acc (van_tay, loai, user_id, chat_id, ts)"
            " VALUES (?,?,?,?,?)",
            (sang_sqlite(chinh), loai, user_id, chat_id, now),
        )
        self._conn.commit()
        cur = self._conn.execute(
            "SELECT COUNT(*) FROM noi_dung_acc WHERE van_tay=? AND loai=?",
            (sang_sqlite(chinh), loai),
        )
        return chinh, int(cur.fetchone()[0])

    async def ghi_noi_dung(
        self, vt: int, mau: str, user_id: int, chat_id: int, loai: str = "t"
    ) -> tuple[int, int]:
        return await self._run(self._ghi_noi_dung, vt, mau, user_id, chat_id, loai)

    def _acc_cua_noi_dung(self, vt: int, loai: str = "t") -> list[tuple[int, int]]:
        cur = self._conn.execute(
            "SELECT user_id, chat_id FROM noi_dung_acc WHERE van_tay=? AND loai=?",
            (sang_sqlite(vt), loai),
        )
        return [(int(u), int(c)) for u, c in cur.fetchall()]

    async def acc_cua_noi_dung(self, vt: int, loai: str = "t") -> list[tuple[int, int]]:
        return await self._run(self._acc_cua_noi_dung, vt, loai)

    async def tim_van_tay(self, vt: int, loai: str = "t") -> int | None:
        """Vân tay đang dùng cho nội dung này, không ghi thêm lượt đăng nào."""
        return await self._run(self._tim_gan_giong, vt, loai)

    def _cac_chien_dich(
        self, toi_thieu: int, gioi_han: int
    ) -> list[tuple[int, int, str, str]]:
        cur = self._conn.execute(
            "SELECT COUNT(*) n, COUNT(DISTINCT a.chat_id) g, d.mau, d.loai"
            " FROM noi_dung_acc a"
            " JOIN noi_dung d ON d.van_tay = a.van_tay AND d.loai = a.loai"
            " WHERE (a.van_tay, a.loai) NOT IN (SELECT van_tay, loai FROM noi_dung_tha)"
            " GROUP BY a.van_tay, a.loai HAVING n >= ? ORDER BY n DESC LIMIT ?",
            (toi_thieu, gioi_han),
        )
        return [(int(n), int(g), m or "", lo) for n, g, m, lo in cur.fetchall()]

    async def cac_chien_dich(
        self, toi_thieu: int = 3, gioi_han: int = 10
    ) -> list[tuple[int, int, str, str]]:
        return await self._run(self._cac_chien_dich, toi_thieu, gioi_han)

    def _tha_noi_dung_cua(self, cac_uid: set[int]) -> int:
        """Tha mọi nội dung mà bất kỳ acc nào trong `cac_uid` (seeding) đã đăng.

        Vì sao cần: 5 acc seeding của chủ bot cùng đăng một tấm quảng cáo thì
        tấm đó có 5 "tài khoản khác nhau" trong bộ nhớ chiến dịch - đủ ngưỡng
        vĩnh viễn. Từ đó bất kỳ acc nào chưa kịp vào danh sách seeding đăng lại
        tấm đó là bị ban ngay làm acc thứ 6. Đo được: 114/176 lượt ban acc
        seeding trong 30 ngày là vì thế. Nội dung do acc seeding đăng là nội
        dung CỦA CHỦ BOT, không bao giờ là chiến dịch.

        Trả về số nội dung vừa được tha thêm.
        """
        if not cac_uid:
            return 0
        cho = ",".join("?" * len(cac_uid))
        cur = self._conn.execute(
            f"INSERT OR IGNORE INTO noi_dung_tha (van_tay, loai)"
            f" SELECT DISTINCT van_tay, loai FROM noi_dung_acc WHERE user_id IN ({cho})",
            tuple(cac_uid),
        )
        self._conn.commit()
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0

    async def tha_noi_dung_cua(self, cac_uid: set[int]) -> int:
        return await self._run(self._tha_noi_dung_cua, cac_uid)

    def _noi_dung_duoc_tha(self, vt: int, loai: str = "t") -> bool:
        cur = self._conn.execute(
            "SELECT 1 FROM noi_dung_tha WHERE van_tay=? AND loai=?", (sang_sqlite(vt), loai)
        )
        return cur.fetchone() is not None

    async def noi_dung_duoc_tha(self, vt: int, loai: str = "t") -> bool:
        return await self._run(self._noi_dung_duoc_tha, vt, loai)

    def _tha_noi_dung(self, vt: int, loai: str = "t") -> None:
        """Đánh dấu một nội dung là hợp lệ, kể cả khi nhiều người cùng đăng."""
        self._conn.execute(
            "INSERT OR IGNORE INTO noi_dung_tha (van_tay, loai) VALUES (?,?)",
            (sang_sqlite(vt), loai),
        )
        self._conn.commit()

    async def tha_noi_dung(self, vt: int, loai: str = "t") -> None:
        await self._run(self._tha_noi_dung, vt, loai)

    def _don_noi_dung(self, giu_ngay: int) -> int:
        """Xoá nội dung cũ không thành chiến dịch, để bảng không phình mãi.

        Chiến dịch thật kéo dài hàng tuần (đo được: 27 ngày) nên phải giữ lâu.
        Nhưng nội dung chỉ có MỘT người đăng thì không bao giờ thành chiến
        dịch, giữ lại chẳng để làm gì - đó cũng là phần lớn số dòng.
        """
        han = int(time.time()) - giu_ngay * 86400
        cur = self._conn.execute(
            "SELECT van_tay, loai FROM noi_dung WHERE lan_cuoi < ? AND (van_tay, loai)"
            " NOT IN (SELECT van_tay, loai FROM noi_dung_acc"
            "         GROUP BY van_tay, loai HAVING COUNT(*) > 1)",
            (han,),
        )
        cu = cur.fetchall()
        if not cu:
            return 0
        for bang in ("noi_dung_acc", "noi_dung_bang", "noi_dung"):
            self._conn.executemany(
                f"DELETE FROM {bang} WHERE van_tay=? AND loai=?", cu
            )
        self._conn.commit()
        return len(cu)

    async def don_noi_dung(self, giu_ngay: int = 30) -> int:
        return await self._run(self._don_noi_dung, giu_ngay)

    # -- chống ảnh/video trùng (xem trunglap.py) ---------------------------

    def _media_trung_hoac_ghi(
        self,
        chat_id: int,
        message_id: int,
        user_id: int,
        loai: str,
        file_uid: str,
        file_hash: str,
        thoi_luong: int,
        giu_giay: int,
        so: Callable[[str, int], int | None] | None,
        lech_toi_da: int,
        lech_xoa: int,
        ghi: bool,
    ) -> tuple[int, int, int, int] | None:
        """Ảnh/video này đã có ai đăng ở nhóm này trong giu_giay giây qua chưa?

        Trả về (message_id, user_id, created_at, độ lệch) của bản cũ GIỐNG NHẤT
        trong phạm vi lech_toi_da, hoặc None nếu chưa thấy. Cùng file thì độ
        lệch là 0. `so` trả về độ lệch vân tay với một dòng đã lưu, None nếu
        không so được (trunglap.bo_so).

        Lệch <= lech_xoa: bản mới sắp bị xoá nên KHÔNG ghi. Còn lại thì ghi (nếu
        ghi=True) - kể cả bản chỉ giống, vì nó vẫn ở lại nhóm.

        Tra và ghi trong cùng một lượt đồng bộ, không có await chen giữa: hai tin
        cùng một tấm ảnh tới song song thì tin sau vẫn thấy tin trước.

        Không cần chỉ mục băng như bộ nhớ chiến dịch: chỉ so trong MỘT nhóm và
        vài ngày, cỡ vài nghìn dòng - so hết chừng 1ms.
        """
        now = int(time.time())
        tu_luc = now - giu_giay
        gan: tuple[int, int, int, int] | None = None

        if file_uid:
            row = self._conn.execute(
                "SELECT message_id, user_id, created_at FROM media_hashes"
                " WHERE chat_id=? AND file_uid=? AND created_at>=? ORDER BY id LIMIT 1",
                (chat_id, file_uid, tu_luc),
            ).fetchone()
            if row:
                gan = (row[0], row[1], row[2], 0)
        if gan is None and file_hash and so is not None:
            # Chỉ đọc cột có trong chỉ mục phủ; tìm được bản gần nhất rồi mới
            # lấy nốt thông tin của đúng một dòng đó.
            id_gan, lech_gan = None, lech_toi_da + 1
            for rid, h, d in self._conn.execute(
                "SELECT id, file_hash, duration FROM media_hashes"
                " WHERE chat_id=? AND media_type=? AND created_at>=? AND file_hash<>''"
                " ORDER BY created_at",
                (chat_id, loai, tu_luc),
            ).fetchall():
                do_lech = so(h, d)
                if do_lech is not None and do_lech < lech_gan:
                    id_gan, lech_gan = rid, do_lech
                    if do_lech == 0:
                        break
            if id_gan is not None:
                mid, uid, ts = self._conn.execute(
                    "SELECT message_id, user_id, created_at FROM media_hashes WHERE id=?",
                    (id_gan,),
                ).fetchone()
                gan = (mid, uid, ts, lech_gan)
        if ghi and (gan is None or gan[3] > lech_xoa):
            self._conn.execute(
                "INSERT INTO media_hashes (chat_id, message_id, user_id, media_type,"
                " file_hash, file_uid, duration, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (chat_id, message_id, user_id, loai, file_hash, file_uid, thoi_luong, now),
            )
            self._conn.commit()
        return gan

    async def media_trung_hoac_ghi(
        self,
        chat_id: int,
        message_id: int,
        user_id: int,
        loai: str,
        file_uid: str,
        file_hash: str = "",
        thoi_luong: int = 0,
        giu_giay: int = 30 * 86400,
        so: Callable[[str, int], int | None] | None = None,
        lech_toi_da: int = 5,
        lech_xoa: int = 0,
        ghi: bool = True,
    ) -> tuple[int, int, int, int] | None:
        return await self._run(
            self._media_trung_hoac_ghi, chat_id, message_id, user_id, loai, file_uid,
            file_hash, thoi_luong, giu_giay, so, lech_toi_da, lech_xoa, ghi,
        )

    def _don_media(self, giu_ngay: int) -> int:
        cur = self._conn.execute(
            "DELETE FROM media_hashes WHERE created_at < ?",
            (int(time.time()) - giu_ngay * 86400,),
        )
        self._conn.commit()
        return cur.rowcount

    async def don_media(self, giu_ngay: int = 30) -> int:
        return await self._run(self._don_media, giu_ngay)

    # -- tự học từ những lần gỡ ban ----------------------------------------

    def _ghi_phan_hoi(self, luat: str, vi_du: str) -> int:
        """Ghi một phiếu "luật này bắt sai". Trả về tổng số phiếu của luật đó."""
        now = int(time.time())
        self._conn.execute(
            "INSERT INTO phan_hoi (luat, so_lan, lan_cuoi, vi_du) VALUES (?,1,?,?)"
            " ON CONFLICT(luat) DO UPDATE SET"
            " so_lan = so_lan + 1, lan_cuoi = excluded.lan_cuoi,"
            " vi_du = CASE WHEN excluded.vi_du != '' THEN excluded.vi_du ELSE vi_du END",
            (luat, now, vi_du[:160]),
        )
        self._conn.commit()
        cur = self._conn.execute("SELECT so_lan FROM phan_hoi WHERE luat=?", (luat,))
        return int(cur.fetchone()[0])

    async def ghi_phan_hoi(self, luat: str, vi_du: str = "") -> int:
        return await self._run(self._ghi_phan_hoi, luat, vi_du)

    def _cac_phan_hoi(self, gioi_han: int) -> list[tuple[str, int, int, str]]:
        cur = self._conn.execute(
            "SELECT luat, so_lan, lan_cuoi, vi_du FROM phan_hoi"
            " ORDER BY so_lan DESC, lan_cuoi DESC LIMIT ?",
            (gioi_han,),
        )
        return [(l, int(n), int(t), v) for l, n, t, v in cur.fetchall()]

    async def cac_phan_hoi(self, gioi_han: int = 15) -> list[tuple[str, int, int, str]]:
        return await self._run(self._cac_phan_hoi, gioi_han)

    def _xoa_phan_hoi(self, luat: str | None) -> int:
        if luat is None:
            cur = self._conn.execute("DELETE FROM phan_hoi")
        else:
            cur = self._conn.execute("DELETE FROM phan_hoi WHERE luat=?", (luat,))
        self._conn.commit()
        return cur.rowcount

    async def xoa_phan_hoi(self, luat: str | None = None) -> int:
        return await self._run(self._xoa_phan_hoi, luat)

    # -- captcha -----------------------------------------------------------

    def _da_qua_captcha(self, user_id: int, trong_ngay: int) -> bool:
        cur = self._conn.execute(
            "SELECT ts FROM captcha_da_qua WHERE user_id=?", (user_id,)
        )
        row = cur.fetchone()
        return row is not None and int(row[0]) >= int(time.time()) - trong_ngay * 86400

    async def da_qua_captcha(self, user_id: int, trong_ngay: int = 90) -> bool:
        return await self._run(self._da_qua_captcha, user_id, trong_ngay)

    def _ghi_qua_captcha(self, user_id: int) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO captcha_da_qua (user_id, ts) VALUES (?,?)",
            (user_id, int(time.time())),
        )
        self._conn.commit()

    async def ghi_qua_captcha(self, user_id: int) -> None:
        await self._run(self._ghi_qua_captcha, user_id)

    # -- sao lưu -----------------------------------------------------------

    def _sao_luu(self, thu_muc: Path, giu: int) -> Path:
        """Chép database sang một file theo ngày, giữ lại `giu` bản gần nhất.

        VACUUM INTO tạo bản sao nhất quán ngay cả khi bot đang ghi - không
        cần dừng bot, không cần khoá.
        """
        thu_muc.mkdir(parents=True, exist_ok=True)
        tep = thu_muc / time.strftime("antispam-%Y%m%d.db")
        if tep.exists():
            tep.unlink()
        self._conn.execute("VACUUM INTO ?", (str(tep),))
        cu = sorted(thu_muc.glob("antispam-*.db"))[:-giu] if giu > 0 else []
        for f in cu:
            f.unlink(missing_ok=True)
        return tep

    async def sao_luu(self, thu_muc: Path, giu: int = 14) -> Path:
        return await self._run(self._sao_luu, thu_muc, giu)

    # -- nhóm cho acc seeding tham gia (xem thamgia.py) --------------------

    def _them_nhom(self, link: str, ten: str = "") -> bool:
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO nhom_tham_gia (link, ten, ts) VALUES (?,?,?)",
            (link, ten[:80], int(time.time())),
        )
        if not cur.rowcount and ten:
            self._conn.execute("UPDATE nhom_tham_gia SET ten=? WHERE link=?", (ten[:80], link))
        self._conn.commit()
        return cur.rowcount > 0

    async def them_nhom(self, link: str, ten: str = "") -> bool:
        """Thêm link nhóm. True nếu là link mới."""
        return await self._run(self._them_nhom, link, ten)

    def _xoa_nhom(self, link: str) -> int:
        cur = self._conn.execute("DELETE FROM nhom_tham_gia WHERE link=?", (link,))
        self._conn.execute("DELETE FROM da_tham_gia WHERE link=?", (link,))
        self._conn.commit()
        return cur.rowcount

    async def xoa_nhom(self, link: str) -> int:
        return await self._run(self._xoa_nhom, link)

    def _cac_nhom(self) -> list[tuple[str, str]]:
        return self._conn.execute(
            "SELECT link, ten FROM nhom_tham_gia ORDER BY rowid"
        ).fetchall()

    async def cac_nhom(self) -> list[tuple[str, str]]:
        """[(link, tên)] theo thứ tự thêm vào - số thứ tự trong menu dựa vào đây."""
        return await self._run(self._cac_nhom)

    def _dat_che_do_seeding(self, user_id: int, che_do: str) -> None:
        self._conn.execute(
            "INSERT INTO seeding_tham_gia (user_id, che_do, ts) VALUES (?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET che_do=excluded.che_do, ts=excluded.ts",
            (user_id, che_do, int(time.time())),
        )
        self._conn.commit()

    async def dat_che_do_seeding(self, user_id: int, che_do: str) -> None:
        await self._run(self._dat_che_do_seeding, user_id, che_do)

    def _luu_phien(self, user_id: int, phien: str) -> None:
        self._conn.execute(
            "INSERT INTO seeding_tham_gia (user_id, che_do, phien, ts) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET phien=excluded.phien, "
            "che_do=excluded.che_do, ts=excluded.ts",
            (user_id, "auto" if phien else "", phien, int(time.time())),
        )
        self._conn.commit()

    async def luu_phien(self, user_id: int, phien: str) -> None:
        """Lưu phiên đăng nhập (chuỗi rỗng = xoá phiên)."""
        await self._run(self._luu_phien, user_id, phien)

    def _thong_tin_seeding(self, user_id: int) -> tuple[str, str] | None:
        row = self._conn.execute(
            "SELECT che_do, phien FROM seeding_tham_gia WHERE user_id=?", (user_id,)
        ).fetchone()
        return (row[0], row[1]) if row else None

    async def thong_tin_seeding(self, user_id: int) -> tuple[str, str] | None:
        """(chế độ, phiên) hoặc None nếu acc chưa từng được hỏi."""
        return await self._run(self._thong_tin_seeding, user_id)

    def _acc_tu_dong(self) -> list[tuple[int, str]]:
        return self._conn.execute(
            "SELECT user_id, phien FROM seeding_tham_gia WHERE phien != ''"
        ).fetchall()

    async def acc_tu_dong(self) -> list[tuple[int, str]]:
        """[(user_id, phiên)] của mọi acc đã đăng nhập cho bot tự vào nhóm."""
        return await self._run(self._acc_tu_dong)

    def _ghi_tham_gia(self, user_id: int, link: str, ket_qua: str) -> None:
        self._conn.execute(
            "INSERT INTO da_tham_gia (user_id, link, ket_qua, ts) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id, link) DO UPDATE SET ket_qua=excluded.ket_qua, ts=excluded.ts",
            (user_id, link, ket_qua[:120], int(time.time())),
        )
        self._conn.commit()

    async def ghi_tham_gia(self, user_id: int, link: str, ket_qua: str) -> None:
        await self._run(self._ghi_tham_gia, user_id, link, ket_qua)

    def _ket_qua_tham_gia(self, user_id: int) -> dict[str, str]:
        return dict(self._conn.execute(
            "SELECT link, ket_qua FROM da_tham_gia WHERE user_id=?", (user_id,)
        ).fetchall())

    async def ket_qua_tham_gia(self, user_id: int) -> dict[str, str]:
        """{link: kết quả} của một acc."""
        return await self._run(self._ket_qua_tham_gia, user_id)

    def _dem_da_vao(self) -> dict[str, int]:
        return dict(self._conn.execute(
            "SELECT link, COUNT(*) FROM da_tham_gia WHERE ket_qua='ok' GROUP BY link"
        ).fetchall())

    async def dem_da_vao(self) -> dict[str, int]:
        """{link: số acc đã vào} - hiện cạnh từng nhóm trong menu."""
        return await self._run(self._dem_da_vao)
