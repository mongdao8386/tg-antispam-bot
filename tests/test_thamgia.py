"""Nhóm cho acc seeding tham gia: đọc link, lưu trữ, menu (không cần Telegram)."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from antispam_bot import menu, thamgia
from antispam_bot.storage import Storage


def _db() -> Storage:
    return Storage(Path(tempfile.mkdtemp()) / "thu.db")


def _ma(kb) -> list[str]:
    return [b.callback_data for hang in kb.inline_keyboard for b in hang if b.callback_data]


# --- Đọc link ---------------------------------------------------------------

def test_chuan_hoa_moi_kieu_link_cong_khai():
    for raw in ("https://t.me/NhomABC", "t.me/nhomabc", "@NhomABC", "http://telegram.me/nhomabc",
                "https://www.t.me/nhomabc/", "t.me/nhomabc/1234", "tg://resolve?domain=nhomabc",
                "  <https://t.me/nhomabc>  "):
        ln = thamgia.chuan_hoa(raw)
        assert ln == thamgia.LinkNhom("ten", "nhomabc"), raw
        assert ln.link == "t.me/nhomabc" and ln.url == "https://t.me/nhomabc"


def test_chuan_hoa_link_moi_giu_nguyen_hoa_thuong():
    ma = "AbCdEf123_-xyZ"
    for raw in (f"https://t.me/+{ma}", f"t.me/joinchat/{ma}", f"tg://join?invite={ma}",
                f"https://t.me/%2B{ma}"):
        ln = thamgia.chuan_hoa(raw)
        assert ln == thamgia.LinkNhom("moi", ma), raw
        assert ln.link == f"t.me/+{ma}"


def test_chuan_hoa_tu_choi_thu_khong_phai_nhom():
    for raw in ("", "abc", "https://google.com/abc", "t.me/", "t.me/addstickers/abc",
                "t.me/share/url?url=x", "t.me/+ngan", "@ab", "t.me/c/123/45", "t.me/1abcde"):
        assert thamgia.chuan_hoa(raw) is None, raw


def test_tach_nhieu_bo_trung_va_bao_phan_hong():
    raw = "t.me/nhom1\nhttps://t.me/nhom1, @nhom2 ; rac\n t.me/+AbCdEfGhIjKl"
    ok, hong = thamgia.tach_nhieu(raw)
    assert [l.link for l in ok] == ["t.me/nhom1", "t.me/nhom2", "t.me/+AbCdEfGhIjKl"]
    assert hong == ["rac"]


def test_proxy_doi_sang_dang_telethon():
    p = thamgia._proxy("socks5://u:p@127.0.0.1:1080")
    assert p["addr"] == "127.0.0.1" and p["port"] == 1080 and p["username"] == "u"
    assert thamgia._proxy("") is None


# --- Lưu trữ ----------------------------------------------------------------

def test_them_xoa_nhom():
    db = _db()
    assert db._them_nhom("t.me/a", "Nhóm A")
    assert not db._them_nhom("t.me/a")          # trùng: không thêm lần hai
    assert db._them_nhom("t.me/+Ma1234567890")
    assert [l for l, _ in db._cac_nhom()] == ["t.me/a", "t.me/+Ma1234567890"]
    assert dict(db._cac_nhom())["t.me/a"] == "Nhóm A"
    db._ghi_tham_gia(1, "t.me/a", "ok")
    assert db._dem_da_vao() == {"t.me/a": 1}
    assert db._xoa_nhom("t.me/a") == 1
    # Xoá nhóm thì xoá luôn kết quả tham gia: thêm lại là vào lại được.
    assert db._ket_qua_tham_gia(1) == {}
    assert db._xoa_nhom("t.me/a") == 0


def test_phien_va_che_do_seeding():
    db = _db()
    assert db._thong_tin_seeding(5) is None
    db._dat_che_do_seeding(5, "")
    assert db._thong_tin_seeding(5) == ("", "")
    db._dat_che_do_seeding(5, "tay")
    assert db._thong_tin_seeding(5) == ("tay", "")
    db._luu_phien(5, "PHIEN")
    assert db._thong_tin_seeding(5) == ("auto", "PHIEN")
    assert db._acc_tu_dong() == [(5, "PHIEN")]
    # Đăng xuất: mất phiên, quay về "chưa trả lời" để được hỏi lại.
    db._luu_phien(5, "")
    assert db._thong_tin_seeding(5) == ("", "")
    assert db._acc_tu_dong() == []


def test_ghi_tham_gia_cap_nhat_ket_qua():
    db = _db()
    db._ghi_tham_gia(7, "t.me/a", "loi:mạng")
    db._ghi_tham_gia(7, "t.me/a", "ok")
    db._ghi_tham_gia(7, "t.me/b", "cho_duyet")
    assert db._ket_qua_tham_gia(7) == {"t.me/a": "ok", "t.me/b": "cho_duyet"}
    assert db._dem_da_vao() == {"t.me/a": 1}


# --- Menu -------------------------------------------------------------------

def test_man_nhom_co_nut_mo_va_xoa_tung_nhom():
    nhom = [("t.me/a", "Nhóm <A>"), ("t.me/+Ma1234567890", "")]
    chu, kb = menu.man_nhom(nhom, {"t.me/a": 3}, 10, 2, True)
    assert "&lt;A&gt;" in chu and "3 acc đã vào" in chu
    urls = [b.url for hang in kb.inline_keyboard for b in hang if b.url]
    assert urls == ["https://t.me/a", "https://t.me/+Ma1234567890"]
    ma = _ma(kb)
    assert "m:nx:a" in ma and "m:nx:+Ma1234567890" in ma
    assert "m:nhap:nhom" in ma and "m:main" in ma
    assert all(len(m.encode()) <= 64 for m in ma)


def test_man_nhom_bao_khi_chua_bat_tu_dong():
    chu, _ = menu.man_nhom([], {}, 0, 0, False)
    assert "API_ID" in chu and "(trống)" in chu


def test_loi_moi_co_hai_lua_chon():
    _, kb = menu.loi_moi(5, True)
    assert _ma(kb) == ["tg:auto", "tg:tay"]
    # Chủ bot chưa bật: chỉ còn tự vào.
    _, kb = menu.loi_moi(5, False)
    assert _ma(kb) == ["tg:tay"]


def test_ds_link_tu_vao_bo_nhom_da_vao():
    nhom = [("t.me/a", "A"), ("t.me/b", "B")]
    chu, kb = menu.ds_link_tu_vao(nhom, {"t.me/a": "ok"}, False)
    urls = [b.url for hang in kb.inline_keyboard for b in hang if b.url]
    assert urls == ["https://t.me/b"] and "1/2" in chu


def test_ban_phim_ma_khong_lo_ma():
    chu, kb = menu.ban_phim_ma(3)
    assert "●●●" in chu
    ma = _ma(kb)
    assert {f"tg:so:{d}" for d in "0123456789"} <= set(ma)
    assert {"tg:xoa", "tg:xong", "tg:huy"} <= set(ma)


def test_main_menu_co_nut_nhom():
    from tests.test_menu import _tt
    _, kb = menu.man_chinh(_tt(), True)
    assert "m:nhom" in _ma(kb)


def test_nhap_nhom_co_lenh():
    assert menu.NHAP["nhom"].lenh == "/add_join" and menu.NHAP["nhom"].ve == "nhom"


# --- Vòng lặp vào nhóm, với client giả ------------------------------------

def _client_gia(hanh_vi: dict):
    """hanh_vi: {giá trị nhóm: [ngoại lệ hoặc None, ...]} theo thứ tự từng lần gọi."""
    import pytest
    errors = pytest.importorskip("telethon.errors")

    class Client:
        da_ngat = False

        async def connect(self):
            pass

        async def disconnect(self):
            Client.da_ngat = True

        async def is_user_authorized(self):
            return True

        async def __call__(self, req):
            khoa = getattr(req, "hash", None) or getattr(req, "channel", None)
            lan = hanh_vi.get(khoa, [None])
            loi = lan.pop(0) if len(lan) > 1 else lan[0]
            if loi:
                raise loi

    return Client, errors


def _chay(coro):
    import asyncio
    return asyncio.run(coro)


def test_vao_cac_nhom_xu_ly_tung_loai_ket_qua(monkeypatch):
    import pytest
    errors = pytest.importorskip("telethon.errors")
    flood_ngan = errors.FloodWaitError(request=None, capture=1)
    Client, _ = _client_gia({
        "nhoma": [None],
        "Ma1234567890": [errors.InviteRequestSentError(request=None)],
        "nhomb": [flood_ngan, None],                         # chờ 1s rồi vào được
        "nhomc": [errors.UserAlreadyParticipantError(request=None)],
        "Hethan123456": [errors.InviteHashExpiredError(request=None)],
    })
    monkeypatch.setattr(thamgia, "tao_client", lambda *a, **k: Client())
    ngu: list[float] = []

    async def _ngu(s):
        ngu.append(s)
    monkeypatch.setattr(thamgia.asyncio, "sleep", _ngu)

    ghi = {}

    async def _ghi(l, k):
        ghi[l] = k

    links, _ = thamgia.tach_nhieu("t.me/nhoma t.me/+Ma1234567890 t.me/nhomb t.me/nhomc t.me/+Hethan123456")
    kq = _chay(thamgia.vao_cac_nhom(1, "h", "phien", links, gian_cach=10, khi_xong_mot=_ghi))
    assert kq == {
        "t.me/nhoma": "ok", "t.me/+Ma1234567890": "cho_duyet", "t.me/nhomb": "ok",
        "t.me/nhomc": "ok", "t.me/+Hethan123456": "loi:link mời hết hạn hoặc sai",
    }
    assert ghi == kq and Client.da_ngat
    assert 3 in ngu                                   # FloodWait 1s + 2s đệm
    assert all(7 <= s <= 13 for s in ngu if s != 3)   # nghỉ 10s ±30% giữa các nhóm


def test_vao_cac_nhom_dung_khi_bi_bat_cho_lau(monkeypatch):
    import pytest
    errors = pytest.importorskip("telethon.errors")
    Client, _ = _client_gia({"nhoma": [errors.FloodWaitError(request=None, capture=3600)]})
    monkeypatch.setattr(thamgia, "tao_client", lambda *a, **k: Client())

    async def _ngu(s):
        pass
    monkeypatch.setattr(thamgia.asyncio, "sleep", _ngu)
    links, _ = thamgia.tach_nhieu("t.me/nhoma t.me/nhomb")
    kq = _chay(thamgia.vao_cac_nhom(1, "h", "phien", links))
    # Dừng ngay ở nhóm đầu, nhóm sau để lần sau - không cố vào khi đang bị phạt.
    assert list(kq) == ["t.me/nhoma"] and "1 giờ" in kq["t.me/nhoma"]
