"""Cho acc seeding tự vào các nhóm trong danh sách.

VÌ SAO PHẢI ĐĂNG NHẬP
Bot API không cho bot kéo một tài khoản người dùng vào nhóm - kể cả khi bot
là admin. Chỉ chính tài khoản đó mới bấm "Tham gia" được. Nên có hai đường:

- **Tự vào**: bot gửi danh sách link dạng nút, acc bấm từng nút. Không cần gì
  thêm, nhưng 20 nhóm là 20 lần bấm.
- **Tự động**: acc đăng nhập một lần qua bot (số điện thoại + mã Telegram gửi
  về app), bot giữ phiên đăng nhập (Telethon StringSession) và vào hộ hết.
  Cần API_ID / API_HASH lấy ở my.telegram.org và gói `telethon`.

Phiên đăng nhập là chìa khoá của cả tài khoản: chỉ lưu trong database của
bot, không ghi log, và acc có thể huỷ bất cứ lúc nào (nút 🚪 Đăng xuất trong
bot, hoặc Cài đặt → Thiết bị trong app Telegram).

NHẬP MÃ BẰNG BÀN PHÍM SỐ
Telegram huỷ ngay mã đăng nhập nếu thấy nó bị GỬI thành tin nhắn (chống lừa
đảo chiếm tài khoản). Nên mã được bấm trên bàn phím nút của bot - không bao
giờ thành một tin nhắn.

Module này không đụng tới python-telegram-bot. Phần giao diện nằm ở bot.py.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from dataclasses import dataclass
from urllib.parse import urlparse

log = logging.getLogger("antispam.thamgia")

# --------------------------------------------------------------------------
# Chuẩn hoá link
# --------------------------------------------------------------------------

# Tên nhóm công khai: 5-32 ký tự, chữ/số/gạch dưới, bắt đầu bằng chữ.
_TEN = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
# Mã mời: chữ/số/gạch dưới/gạch ngang, đủ dài để không lẫn với tên.
_MA = re.compile(r"^[A-Za-z0-9_-]{10,}$")
# Đường dẫn t.me không phải nhóm.
_KHONG_PHAI_NHOM = {"addstickers", "addemoji", "share", "proxy", "socks", "login",
                    "setlanguage", "addtheme", "bg", "invoice", "boost", "c"}


@dataclass(frozen=True)
class LinkNhom:
    loai: str      # "ten" (nhóm công khai) | "moi" (link mời riêng)
    gia_tri: str   # tên nhóm hoặc mã mời

    @property
    def link(self) -> str:
        """Dạng lưu trong database, cũng là dạng hiện cho người dùng."""
        return f"t.me/{self.gia_tri}" if self.loai == "ten" else f"t.me/+{self.gia_tri}"

    @property
    def url(self) -> str:
        return "https://" + self.link


def chuan_hoa(raw: str) -> LinkNhom | None:
    """Đọc mọi kiểu người dùng hay dán. None nếu không phải link nhóm.

    Nhận: https://t.me/abc, t.me/abc, @abc, telegram.me/abc, t.me/+MA,
    t.me/joinchat/MA, tg://join?invite=MA, tg://resolve?domain=abc,
    t.me/abc/123 (link tới một tin - lấy phần nhóm).
    """
    s = (raw or "").strip().strip("<>").strip()
    if not s:
        return None

    if s.startswith("@"):
        ten = s[1:]
        return LinkNhom("ten", ten.lower()) if _TEN.match(ten) else None

    if s.lower().startswith("tg://"):
        u = urlparse(s)
        q = dict(p.split("=", 1) for p in u.query.split("&") if "=" in p)
        if u.netloc == "join" and _MA.match(q.get("invite", "")):
            return LinkNhom("moi", q["invite"])
        if u.netloc == "resolve" and _TEN.match(q.get("domain", "")):
            return LinkNhom("ten", q["domain"].lower())
        return None

    if "://" not in s:
        s = "https://" + s
    u = urlparse(s)
    host = (u.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in ("t.me", "telegram.me", "telegram.dog"):
        return None
    phan = [p for p in u.path.split("/") if p]
    if not phan:
        return None
    dau = phan[0]
    if dau.startswith("+") or dau.startswith("%2B"):
        ma = dau[3:] if dau.startswith("%2B") else dau[1:]
        return LinkNhom("moi", ma) if _MA.match(ma) else None
    if dau.lower() == "joinchat" and len(phan) > 1:
        return LinkNhom("moi", phan[1]) if _MA.match(phan[1]) else None
    if dau.lower() in _KHONG_PHAI_NHOM:
        return None
    return LinkNhom("ten", dau.lower()) if _TEN.match(dau) else None


def tach_nhieu(raw: str) -> tuple[list[LinkNhom], list[str]]:
    """Tách một tin dán nhiều link (xuống dòng, dấu phẩy, khoảng trắng).

    Trả về (link hợp lệ không trùng, phần không đọc được).
    """
    ra: list[LinkNhom] = []
    hong: list[str] = []
    for phan in re.split(r"[\s,;]+", raw or ""):
        if not phan:
            continue
        ln = chuan_hoa(phan)
        if ln is None:
            hong.append(phan)
        elif ln not in ra:
            ra.append(ln)
    return ra, hong


# --------------------------------------------------------------------------
# Telethon - nạp lười để bot vẫn chạy khi chưa cài gói
# --------------------------------------------------------------------------

def co_telethon() -> bool:
    try:
        import telethon  # noqa: F401
        return True
    except ImportError:
        return False


def _proxy(proxy_url: str):
    """PROXY_URL kiểu socks5://user:pass@host:port -> dạng Telethon hiểu.

    Telethon cần thêm gói python-socks cho proxy; thiếu thì kết nối thẳng.
    """
    if not proxy_url:
        return None
    u = urlparse(proxy_url)
    if not u.hostname or not u.port:
        return None
    return {
        "proxy_type": (u.scheme or "socks5").replace("socks5h", "socks5"),
        "addr": u.hostname,
        "port": u.port,
        "username": u.username,
        "password": u.password,
        "rdns": True,
    }


def tao_client(api_id: int, api_hash: str, phien: str = "", proxy_url: str = ""):
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    return TelegramClient(
        StringSession(phien or None), api_id, api_hash,
        proxy=_proxy(proxy_url),
        device_model="Antispam bot seeding",
        system_version="1.0",
        app_version="1.0",
        # Mạng tới Telegram ở VN chập chờn - như phần bot chính.
        connection_retries=5,
        timeout=30,
    )


class LoiDangNhap(Exception):
    """Lỗi đọc được, hiện thẳng cho người dùng."""


@dataclass
class PhienDangNhap:
    """Một lượt đăng nhập đang dở: đã gửi mã, chờ người dùng bấm mã."""
    client: object
    so_dt: str
    hash_ma: str
    ma: str = ""
    can_mat_khau: bool = False


async def gui_ma(api_id: int, api_hash: str, so_dt: str, proxy_url: str = "") -> PhienDangNhap:
    from telethon import errors

    client = tao_client(api_id, api_hash, proxy_url=proxy_url)
    await client.connect()
    try:
        sent = await client.send_code_request(so_dt)
    except errors.PhoneNumberInvalidError:
        await client.disconnect()
        raise LoiDangNhap("Số điện thoại không hợp lệ.")
    except errors.PhoneNumberBannedError:
        await client.disconnect()
        raise LoiDangNhap("Số này đã bị Telegram khoá.")
    except errors.FloodWaitError as e:
        await client.disconnect()
        raise LoiDangNhap(f"Telegram bắt chờ {_thoi_gian(e.seconds)} rồi mới gửi mã lại.")
    except Exception:
        await client.disconnect()
        raise
    return PhienDangNhap(client=client, so_dt=so_dt, hash_ma=sent.phone_code_hash)


async def nhap_ma(p: PhienDangNhap) -> str:
    """Đăng nhập bằng mã. Trả về StringSession, hoặc đặt p.can_mat_khau."""
    from telethon import errors

    try:
        await p.client.sign_in(phone=p.so_dt, code=p.ma, phone_code_hash=p.hash_ma)
    except errors.SessionPasswordNeededError:
        p.can_mat_khau = True
        return ""
    except errors.PhoneCodeInvalidError:
        p.ma = ""
        raise LoiDangNhap("Mã sai. Bấm lại mã.")
    except errors.PhoneCodeExpiredError:
        raise LoiDangNhap("Mã đã hết hạn. Bấm 🤖 Tự động tham gia để lấy mã mới.")
    return p.client.session.save()


async def nhap_mat_khau(p: PhienDangNhap, mat_khau: str) -> str:
    from telethon import errors

    try:
        await p.client.sign_in(password=mat_khau)
    except errors.PasswordHashInvalidError:
        raise LoiDangNhap("Mật khẩu 2 lớp sai. Gửi lại mật khẩu.")
    return p.client.session.save()


async def dang_xuat(api_id: int, api_hash: str, phien: str, proxy_url: str = "") -> None:
    """Huỷ phiên phía Telegram (biến mất khỏi Cài đặt → Thiết bị)."""
    client = tao_client(api_id, api_hash, phien, proxy_url)
    try:
        await client.connect()
        if await client.is_user_authorized():
            await client.log_out()
    finally:
        await client.disconnect()


def _thoi_gian(giay: int) -> str:
    if giay < 120:
        return f"{giay} giây"
    if giay < 3600:
        return f"{giay // 60} phút"
    gio, phut = divmod(giay // 60, 60)
    return f"{gio} giờ" + (f" {phut} phút" if phut else "")


# Kết quả vào một nhóm
OK = "ok"
CHO_DUYET = "cho_duyet"


async def vao_mot_nhom(client, ln: LinkNhom) -> str:
    """Vào một nhóm. Trả về OK / CHO_DUYET / 'loi:<lý do>'.

    Ném FloodWaitError ra ngoài để vòng lặp quyết định chờ hay dừng.
    """
    from telethon import errors
    from telethon.tl.functions.channels import JoinChannelRequest
    from telethon.tl.functions.messages import ImportChatInviteRequest

    try:
        if ln.loai == "moi":
            await client(ImportChatInviteRequest(ln.gia_tri))
        else:
            await client(JoinChannelRequest(ln.gia_tri))
        return OK
    except errors.UserAlreadyParticipantError:
        return OK
    except errors.InviteRequestSentError:
        # Nhóm bật "duyệt người vào": đã gửi yêu cầu, admin duyệt là xong.
        return CHO_DUYET
    except (errors.InviteHashExpiredError, errors.InviteHashInvalidError):
        return "loi:link mời hết hạn hoặc sai"
    except (errors.UsernameNotOccupiedError, errors.UsernameInvalidError, ValueError):
        return "loi:không tìm thấy nhóm"
    except errors.ChannelPrivateError:
        return "loi:nhóm riêng tư hoặc acc đã bị ban ở đó"
    except errors.ChannelsTooMuchError:
        return "loi:acc đã ở quá 500 nhóm"
    except errors.FloodWaitError:
        raise
    except errors.RPCError as e:
        return f"loi:{e.__class__.__name__}"


async def vao_cac_nhom(
    api_id: int, api_hash: str, phien: str, links: list[LinkNhom],
    gian_cach: float = 20.0, proxy_url: str = "", khi_xong_mot=None,
) -> dict[str, str]:
    """Cho một acc vào lần lượt từng nhóm. {link: kết quả}.

    Vào dồn dập thì Telegram khoá tạm acc (FloodWait) - có khi cả ngày. Nên
    nghỉ `gian_cach` giây (±30% ngẫu nhiên) giữa hai nhóm. Bị bắt chờ ngắn
    thì chờ rồi làm tiếp; chờ dài quá 10 phút thì dừng, lần sau làm nốt.
    `khi_xong_mot(link, ket_qua)` được gọi sau mỗi nhóm để ghi ngay vào DB -
    bot tắt giữa chừng cũng không phải vào lại từ đầu.
    """
    from telethon import errors

    ra: dict[str, str] = {}
    client = tao_client(api_id, api_hash, phien, proxy_url)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise LoiDangNhap("Phiên đăng nhập đã bị huỷ. Đăng nhập lại để bot tự vào nhóm.")
        for i, ln in enumerate(links):
            if i:
                await asyncio.sleep(gian_cach * random.uniform(0.7, 1.3))
            for _lan in range(2):
                try:
                    kq = await vao_mot_nhom(client, ln)
                    break
                except errors.FloodWaitError as e:
                    if e.seconds > 600:
                        kq = f"loi:Telegram bắt chờ {_thoi_gian(e.seconds)}, để lần sau"
                        ra[ln.link] = kq
                        if khi_xong_mot:
                            await khi_xong_mot(ln.link, kq)
                        return ra
                    log.info("FloodWait %ss khi vào %s, chờ rồi thử lại.", e.seconds, ln.link)
                    await asyncio.sleep(e.seconds + 2)
            else:
                kq = "loi:Telegram bắt chờ liên tục"
            ra[ln.link] = kq
            if khi_xong_mot:
                await khi_xong_mot(ln.link, kq)
    except errors.AuthKeyUnregisteredError:
        raise LoiDangNhap("Phiên đăng nhập đã bị huỷ. Đăng nhập lại để bot tự vào nhóm.")
    finally:
        await client.disconnect()
    return ra


def mo_ta_ket_qua(kq: str) -> str:
    if kq == OK:
        return "✅ đã vào"
    if kq == CHO_DUYET:
        return "⏳ chờ admin duyệt"
    return "⚠️ " + kq.removeprefix("loi:")
