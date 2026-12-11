# Bot chống spam Telegram (chạy im lặng)

Bot tự động **xoá tin nhắn spam và xử lý người gửi mà không thông báo gì trong nhóm**.
Không có tin "đã ban X", không có cảnh báo, không có phản hồi — thành viên bình thường
gần như không nhận ra bot tồn tại. Mọi thứ chỉ được ghi vào console và (tuỳ chọn) một
kênh log riêng.

Điều khiển hoàn toàn bằng **menu nút bấm** trong chat riêng với bot — không cần nhớ
lệnh, dùng tốt trên điện thoại. Chống được cả **chiến dịch rải hàng trăm tài khoản**
nhờ bộ nhớ vân tay chữ + ảnh xuyên mọi nhóm, có **captcha** chặn bot army ngay ở cửa,
và **tự học** từ mỗi lần bạn gỡ ban.

## Bắt đầu trong 5 phút

1. Tạo bot ở [@BotFather](https://t.me/BotFather), lấy token. Chạy `/setprivacy` → chọn bot → **Disable**.
2. Copy `.env.example` → `.env`, điền `BOT_TOKEN` và `OWNER_IDS` (ID của bạn — nhắn `/id` cho bot là có).
3. Chạy bot (xem *Cài đặt* bên dưới). Thêm bot vào nhóm làm admin với quyền
   *xoá tin, chặn người, hạn chế thành viên*. Bot tự nhận nhóm.
4. Nhắn riêng cho bot, bấm **Start** → menu hiện ra. Vào 🚫 **Từ cấm** bấm chọn vài bộ
   dựng sẵn; vào 👥 **Acc seeding** → 🔍 **Quét** để bot tự nhận nick của bạn.
5. Nên để `ACTION=report` 1–2 ngày đầu để xem log rồi mới bật `ban`.

## Bot bắt được gì

Mỗi luật ở đây **tự nó đủ để xử lý** — khớp là ban, không khớp thì thôi. Không có
cộng dồn, không có ngưỡng, không có "gần đủ điểm".

| Luật | Bật/tắt được |
|---|---|
| Tin nhắn chuyển tiếp (forward) từ người/kênh khác | có |
| Tin gửi dưới danh nghĩa kênh lạ (`sender_chat`) | có |
| Link ngoài whitelist | có |
| Link rút gọn (bit.ly, cutt.ly…), tên miền rác (.xyz, .top, .icu…) | không |
| Link mời vào nhóm riêng `t.me/+…`, `t.me/joinchat/…` | không |
| Link viết né bộ lọc: `abc (dot) com`, `abc [.] com` | không |
| **Nội dung mã QR trong ảnh** | có (`SCAN_QR`) |
| Từ khoá lừa đảo tiếng Việt & tiếng Anh (~110 cụm) — **có xét ngữ cảnh** | không |
| Địa chỉ ví crypto | không |
| Số điện thoại lạ | có |
| Tên giả mạo ban quản trị ("Trợ lý", "QTV", "Admin"…) | có |
| Nhắc `@username` không được phép | có |
| Ký tự vô hình, cắt vụn chữ bằng dấu câu (`l.ừ.a đ.ả.o`) | không |
| Tin chia sẻ story, tin kèm nút bấm | không |
| Dồn tin / lặp nội dung / nhiều acc phối hợp | có (`CHONG_RAI`) |

Từ khoá phủ các nhóm lừa đảo phổ biến: việc nhẹ lương cao, tuyển CTV, cờ bạc/nhà cái,
đầu tư "cam kết lợi nhuận", airdrop crypto, vay nặng lãi, làm bằng giả, chiếm OTP,
mua bán tài khoản ngân hàng, nội dung người lớn.

### Vì sao không còn chấm điểm

Bot này từng cộng điểm: mỗi dấu hiệu một số điểm, vượt ngưỡng thì xử lý. Nghe hợp lý,
nhưng đo trên **1.761 lượt ban thật** của chính nó:

| | Số lượt | |
|---|---|---|
| Có sẵn một luật đủ mạnh, cộng dồn không đổi gì | 1.508 | 99,4% |
| Thật sự do cộng dồn quyết định | **10** | **0,6%** |

Mười lượt đó gần như đều là ban oan: *"số điện thoại + nhiều emoji"*, *"uy tín + đã vi
phạm 1 lần trước đó"*. Lớp điểm số không cứu được ca nào mà chỉ thêm oan sai.

Nguyên nhân sâu hơn: các dấu hiệu yếu **không độc lập với nhau**. Tổ hợp hay gặp nhất
là *"link lạ + thành viên mới gửi link + không có username gửi link"* — nhìn tưởng ba
bằng chứng, thực ra là **một sự việc đếm ba lần**. Cộng lại thành tự tin giả.

Nên bỏ hẳn. Luật nào không đủ chắc để một mình kết tội thì không có lý do tồn tại, và
đã xoá luôn: lạm dụng emoji, viết hoa toàn bộ, nhắc con số tiền, nhắc từ 3 tài khoản
trở lên, "ảnh này *có vẻ* chứa mã QR", và toàn bộ luật về lý lịch người gửi (thành
viên mới, không username, đã từng vi phạm).

**Lý lịch không kết tội.** Người từng vi phạm gửi một tin sạch thì tin đó vẫn sạch.

Chạy lại 1.766 lượt ban cũ qua bộ luật mới: **95% vẫn bị ban**. Phần rơi ra gần như
toàn bộ là luật bill ngân hàng đã bỏ từ trước, cộng đúng những tổ hợp ban oan kể trên.
Bù lại mỗi lần ban giờ chỉ ra được **một lý do đọc hiểu ngay**, thay vì bốn dấu hiệu
mơ hồ cộng lại thành 5/5. Tốc độ: **0,12 ms/tin**.

### Xét ngữ cảnh trước khi kết tội

Bot phổ thông chỉ so chuỗi: thấy "lừa đảo" là ban. Kết quả là ban oan người kể chuyện
phim, người trích tin tức, người đặt câu hỏi. Bot này xét thêm **người viết đang nhắm
vào ai**:

| Câu | Kết luận |
|---|---|
| "nhóm này lừa đảo đấy" | nhắm vào nhóm → xử lý |
| "bộ phim nói về một vụ lừa đảo" | đang kể chuyện → bỏ qua |
| "nhóm này có lừa đảo không?" | đang hỏi → bỏ qua |
| "công an vừa bắt nhóm lừa đảo" | trích tin tức → bỏ qua |
| "sàn kia lừa đảo, qua đây uy tín nè, ib" | kèm dấu hiệu quảng cáo → xử lý |

Áp dụng cho cả từ khoá dựng sẵn lẫn danh sách từ cấm tự đặt. Xem [ngucanh.py](antispam_bot/ngucanh.py).

## Quét mã QR trong ảnh

Bot tải ảnh về, giải mã QR bằng OpenCV, rồi đưa nội dung giải ra qua **đúng bộ luật
link và từ khoá** như chữ trong tin nhắn. Ngoài ra có luật riêng cho QR:

| Nội dung QR | Xử lý |
|---|---|
| QR chuyển khoản ngân hàng (VietQR/EMVCo) | chặn cứng |
| QR chứa ví crypto (`bitcoin:`, `ethereum:`, địa chỉ ví) | chặn cứng |
| QR dẫn tới link ngoài whitelist | chặn cứng |
| QR mời vào nhóm/kênh Telegram (`t.me/+…`, `tg://`) | chặn cứng |
| Ảnh có QR nhưng không đọc được nội dung (mờ, chụp nghiêng) | **bỏ qua** |
| QR dẫn tới domain trong whitelist, QR wifi | **bỏ qua** |

Bot xử lý ảnh (`photo`), file ảnh (`document` mime `image/*`) và sticker tĩnh. Ảnh quá
mờ hoặc QR bị bóp méo nhiều thì có thể không giải được. Riêng việc *dò ra khung QR mà
không đọc nổi* thì **cố ý không tính là vi phạm**: bộ dò nhận nhầm hoa văn ảnh đời
thường (đĩa cơm, vân vải) rất nhiều — đã từng gây 15/15 lượt ban oan liên tiếp.
Chỉ **nội dung giải được** mới bị xét.

**Cần cài thêm OpenCV** (`opencv-python-headless`, đã nằm trong `requirements.txt`).
Nếu không nạp được, bot vẫn chạy bình thường và chỉ ghi một cảnh báo lúc khởi động —
mọi luật khác không bị ảnh hưởng. Tắt hẳn bằng `SCAN_QR=false`.

Bot ưu tiên dùng `QRCodeDetectorAruco` (OpenCV ≥ 4.7) vì bản `QRCodeDetector` cổ điển
bỏ sót QR ở ảnh nhỏ hoặc tương phản thấp — đúng kiểu ảnh spam hay gặp. Ảnh nhỏ được
phóng to trước khi dò, ảnh quá lớn thu nhỏ cho nhanh, và có một lượt thử lại sau khi
tăng tương phản (Otsu) cho ảnh mờ.

> **Lưu ý cho Windows có Smart App Control:** lần import đầu tiên numpy/OpenCV có thể
> bị chặn (`DLL load failed ... Application Control policy has blocked this file`).
> Chạy lại thêm một lần nữa là được — Windows kiểm tra danh tiếng đám mây xong sẽ cho
> phép. Log lúc khởi động cho biết trạng thái: `Quét mã QR trong ảnh: BẬT` hoặc `TẮT`.

## Chống rải hàng loạt

Các luật trên xét **nội dung** từng tin. Phần này xét **hành vi** — bắt được cả
những tin mà đọc riêng từng cái thì hoàn toàn vô hại.

| Kiểu | Bắt khi | Nhớ ở đâu |
|---|---|---|
| Dồn tin | Một người gửi 10 tin trong 10 giây | bộ nhớ tạm |
| Lặp lại | Một người gửi lại cùng nội dung 4 lần trong 2 phút | bộ nhớ tạm |
| **Chiến dịch (chữ)** | **3 tài khoản khác nhau cùng đăng một bài** | **database** |
| **Chiến dịch (ảnh)** | **4 tài khoản khác nhau cùng đăng một tấm ảnh** | **database** |

### Chiến dịch: thứ bot khác không thấy

Đây là kiểu tấn công nguy hiểm nhất, và cũng là thứ bot chống spam thường bỏ lọt
hoàn toàn: từng tin một nhìn không có gì sai, chỉ khi đặt cạnh nhau mới lộ ra.

Đo trên dữ liệu thật của nhóm, chiến dịch lớn nhất:

| | |
|---|---|
| Tài khoản tham gia | **334** |
| Nhóm bị rải | 16 |
| Kéo dài | **27 ngày** |
| Chỗ dày nhất | 14 tin / 5 phút |

Vì rải chậm như vậy nên bộ nhớ tạm vài phút, lại đếm riêng từng nhóm, gần như mù.
Bot này nhớ vân tay nội dung **trong database, đếm trên mọi nhóm, không giới hạn
thời gian**. Chạy lại toàn bộ lịch sử: nhận ra **36 chiến dịch**, bắt được **30%
số lượt ban ngay từ tin đầu tiên**.

Điểm mấu chốt: luật này **không quan tâm tin nhắn nói gì**. Kẻ spam đổi hết từ
khoá, bỏ hết link, viết lại cả bài vẫn dính — vì cái lộ ra không nằm trong một
tin, mà nằm ở chỗ nhiều tài khoản cùng đăng một thứ.

Bắt được rồi thì **hốt cả ổ**: database nhớ ai đã đăng bài đó ở nhóm nào, kể cả
từ nhiều ngày trước, nên đuổi được cả những acc đã đăng xong đi mất từ lâu.

### Xào lại vài chữ cũng không thoát

Vân tay dùng SimHash trên cụm 3 ký tự, nên sửa vặt chỉ làm **lật vài bit** chứ
không đổi hẳn vân tay như hàm băm thường:

| Biến thể | Lệch | Kết luận |
|---|---|---|
| Thêm emoji, đổi HOA/thường, thêm dấu chấm than | 0 bit | cùng một bài |
| Chèn dấu chấm giữa chữ (`S.a.n`) | 0 bit | cùng một bài |
| Thêm một cụm ngắn ở cuối | 5 bit | cùng một bài |
| Đổi con số tiền (`100k` → `200k`) | 6 bit | cùng một bài |
| Đổi hẳn tên sàn | 9 bit | bài khác |
| Hai câu nội dung khác hẳn | 24–35 bit | bài khác |

Ngưỡng đặt ở 6 bit — nằm giữa hai vùng, cách xa cả hai bên.

Tra cứu vân tay gần giống mà không quét cả bảng: cắt 64 bit thành 8 băng rồi
đánh chỉ mục từng băng. Theo nguyên lý chuồng bồ câu, hai vân tay lệch không quá
7 bit thì chắc chắn có ít nhất một băng trùng khít — nên chỉ cần tra khoá chính.

### Vân tay ảnh: chiến dịch không có một chữ nào

19% số lượt ban không có chữ — ảnh, QR, forward. Bộ nhớ chữ mù hoàn toàn trước
kiểu rải bằng ảnh, mà `file_unique_id` của Telegram thì vô dụng: tải lên lại là
có mã mới, dù mắt người nhìn vẫn đúng tấm đó.

Nay dùng **pHash**: đưa ảnh về xám 32×32, DCT, lấy góc trên trái 8×8 — phần
chứa những nét *lớn* của ảnh — rồi so từng hệ số với trung vị.

| Biến dạng | Lệch |
|---|---|
| Nén JPEG q=15, thu nhỏ ½, phóng to 150%, chỉnh sáng | **0 bit** |
| Chèn thêm chữ ở góc | 0 bit |
| Cắt viền 5% | 14 bit — **không nhận ra** |
| Hai ảnh khác nhau | 16–26 bit |

Cắt xén thì thua, đó là giới hạn đã biết của pHash. Bù lại nén và đổi kích
thước — hai thứ Telegram tự làm mỗi lần tải lên — không hề ảnh hưởng.

**Ảnh phẳng bị bỏ qua.** Ảnh gần một màu cho vân tay vô nghĩa và đụng nhau hàng
loạt; bot đo độ tương phản trước, dưới ngưỡng thì không lấy vân tay. Thà bỏ lọt
còn hơn gộp ba tấm ảnh trắng của ba người thành một "chiến dịch".

**Ngưỡng ảnh cao hơn chữ một bậc** (`RAID_USERS_ANH=4`): ba người cùng đăng lại
một tấm meme là chuyện thường, ba người cùng gõ y hệt một đoạn chữ dài thì
không. Hai loại vân tay dùng chung bảng nhưng `loai` nằm trong khoá chính nên
**không bao giờ lẫn nhau** — có test khoá lại điều đó.

### Tự học từ những lần bạn gỡ ban

Mỗi lần bạn gõ `/undo` là bạn đang nói *"luật này bắt sai"*. Đó là dữ liệu quý
nhất bot có — đúng nhóm, đúng người, đúng kiểu tin nhắn của bạn. Trước đây nó bị
vứt đi.

Nay bot làm hai việc:

**1. Tha ngay cái vừa bắt sai.** Gỡ một lượt ban vì chiến dịch rải thì bot tha
luôn nội dung (hoặc tấm ảnh) đó — lần sau ai đăng lại cũng không bị. Hành động
hẹp, chỉ đụng đúng bài bạn vừa tuyên là oan.

**2. Tự tắt luật bắt sai quá nhiều.** Một luật bị gỡ đủ `TU_HOC_NGUONG` lần
(mặc định 5) là nó không hợp với nhóm của bạn — bot tự tắt công tắc tương ứng và
báo rõ trong terminal lẫn tin trả lời.

Ranh giới cố ý hẹp: **bot chỉ tắt được những công tắc mà chính bạn cũng bật lại
được bằng tay trong `/panel`**. Nó không tự nghĩ ra luật mới, không nới lỏng thứ
gì nằm ngoài tầm tay bạn — có test khoá lại đúng điều kiện đó. Từ khoá tự đặt
thì bot chỉ đếm và báo, việc bỏ từ nào là quyết định của bạn.

`/learned` xem bot đã học gì và còn mấy lần nữa thì một luật bị tắt.
`/learned reset` xoá sạch bộ đếm. Tắt hẳn bằng `TU_HOC=false`.

Vì sao không học trọng số như học máy: đã bỏ hệ thống điểm số vì nó không giải
thích được, học ra một mớ trọng số cũng y hệt vậy mà còn khó đoán hơn. Đếm và
tắt thì đọc log là hiểu ngay chuyện gì đã xảy ra.

### Nhân đôi chữ cái — chiêu né rẻ nhất

`normalize()` chỉ gộp khi một chữ lặp **từ 3 lần**, nên gõ đúng **hai lần** là
lọt sạch mọi luật từ khoá — kể cả danh sách tự đặt:

| Viết | Trước | Nay |
|---|---|---|
| `nhà cái uy tín` | chặn | chặn |
| `nhàa cáii uy tínn` | **lọt** | chặn |
| `lừaa đảoo`, `luaa daoo` | **lọt** | chặn |
| `gaii gooi`, `taii xiuu` | **lọt** | chặn |

Gặp ngoài thực tế dưới dạng `lộcc 70k nhắnn tele`. Nay có thêm dạng so khớp
**đã gộp mọi chữ lặp**, áp cho cả hai vế nên không lệch nhau.

Không gộp thẳng trong `normalize()` vì "xoong" và "xong" là hai từ khác nhau —
chỉ dùng làm dạng **dự phòng**, khi các dạng kia đã không khớp. Dạng gộp vẫn
**giữ dấu**, nên `lựa đào` gộp xong vẫn là `lựa đào`, không biến thành
`lua dao`: chống ban oan cũ vẫn nguyên vẹn.

### Đã thử và bỏ: che chữ số

Kẻ rải hay xoay con số (`70k` → `50k`) để tách vân tay. Thử thay mọi chữ số
bằng `#` trước khi lấy vân tay — đo trên lịch sử thật thì **bắt được ÍT hơn**
(635 so với 648 lượt, 39 so với 41 chiến dịch), lại gộp nhầm *"chuyển khoản
500k"* với *"chuyển khoản 200k"*. Ba thành viên khoe bill khác số tiền sẽ bị
tính thành một chiến dịch. Không đáng.

### Để khỏi bắt oan

- **Acc seeding được bỏ qua hoàn toàn** — nick của mình đăng trùng nhau giữa các
  nhóm là chuyện bình thường.
- **Nội dung dưới 25 ký tự không lấy vân tay.** "ok", "chào cả nhà", "cảm ơn nhé"
  bao nhiêu người cùng nói cũng được.
- **`/allow_content`** (reply) — tha một nội dung hay bị đăng lại hợp lệ: nội quy,
  thông báo định kỳ, mẫu đăng ký sự kiện.
- **`/campaigns`** — xem bot đang coi những gì là chiến dịch, trước khi tin nó.
- Luật dồn tin và lặp lại chỉ nhớ trong bộ nhớ tạm, khởi động lại là quên — không
  ai bị phạt vì chuyện hôm qua.

Tắt bằng `CHONG_RAI=false` hoặc trong menu công tắc. Tốc độ: **0,06 ms** cho vân
tay, **0,13 ms** cho cả lượt tra database.

## Chống ảnh/video đăng lại

Khác luật chiến dịch: không đếm bao nhiêu acc, không ban ai. Trong một nhóm, ảnh hay
video nào đã có trong 30 ngày qua (`CHONG_TRUNG_NGAY`) thì bản đăng lại bị xử lý — **với mọi người**, kể cả
chủ nhóm, admin, admin ẩn danh, acc seeding, và cả chính người cũ đăng lại ngay sau
đó. Hợp với nhóm rao vặt, kho ảnh; nhóm trò chuyện thì một tấm meme quay lại là
chuyện thường, nên **chỉ chạy ở nhóm bạn liệt kê**:

```
CHONG_TRUNG_NHOM=-1001234567890,-1009876543210
```

Hai mức:

| | Khi nào | Bot làm gì |
|---|---|---|
| **Trùng** | Cùng một file (chuyển tiếp, gửi lại), hoặc tải lên lại mà vân tay lệch 0 bit (`CHONG_TRUNG_LECH_XOA`) | **Xoá**, hiện tin báo ngắn tự xoá sau 10 giây |
| **Giống** | Vân tay lệch 1–5 bit (`CHONG_TRUNG_LECH`) — ảnh chụp lại, cắt nhẹ, hai tấm chụp liền nhau | **Không xoá**, reply thẳng vào tin đó ("giống ~95% bản đã đăng…") để admin xem tay |

Tin "giống" vẫn ở lại nhóm nên vẫn được ghi nhớ: ai đăng lại đúng tấm đó thì bị xoá.
Reply nghi trùng không tự xoá, và có cả link trong source logs (xem *Ba kênh log*) để soát lần lượt.

Video: vân tay ba khung ở 10%, 50%, 90% thời lượng, lấy khung lệch nhiều nhất, thời
lượng lệch không quá 1 giây. Video quay lại ở cỡ khác thường lệch 2–4 bit nên rơi vào
mức "giống". Video trên 20MB (trần tải của Bot API) chỉ so được cùng file.

Không cần cài thêm gì: pHash dùng chung với vân tay ảnh của luật chiến dịch, còn
video đọc bằng bộ giải mã FFmpeg có sẵn trong OpenCV.

- **Tin bị bắt vì spam vẫn bị ban như thường** và không được ghi nhớ.
- Ảnh gần như một màu (nền trắng, tối om) không có vân tay — chỉ bị xoá khi đúng file.
- Chế độ `report` thì chỉ ghi log, không xoá, không reply.
- Tắt tin báo khi xoá: "Báo trong nhóm khi xoá ảnh/video trùng" trong ⚙️ Công tắc
  (hoặc `CHONG_TRUNG_BAO=false`). Không muốn reply nghi trùng: đặt `CHONG_TRUNG_LECH`
  bằng `CHONG_TRUNG_LECH_XOA`.

## Captcha khi vào nhóm

Mọi luật khác đều xử lý **sau** khi tin đã hiện ra. Chiến dịch 334 tài khoản đo được là
334 lần một tin rác lọt vào rồi mới bị xoá. Captcha chặn ở cửa: vào nhóm là bị khoá,
bấm đúng nút mới được nói. Tài khoản ảo chạy script hầu như không bấm — Shieldy và
Rose đều làm vậy vì đây là thứ hiệu quả nhất chống bot army.

Khác bot khác ở ba chỗ:

- **Qua captcha ở một nhóm thì 20 nhóm còn lại không hỏi lại** (nhớ 90 ngày). Bắt một
  người bấm 20 lần là tự đuổi khách.
- **Trượt thì chỉ bị mời ra** (ban rồi gỡ ngay) để vào lại thử tiếp. Trượt tới lần thứ
  ba mới ban thật và đuổi khỏi mọi nhóm — lúc đó không còn là người vô ý.
- **Trả lại đúng quyền mặc định của nhóm**, không phải "cho hết mọi quyền": nhóm đã
  tắt poll cho thành viên thì người mới cũng không được poll.

Acc seeding, admin, người đã tin cậy không bao giờ bị hỏi. **Mặc định tắt** vì bot chạy
im lặng mà captcha phải hiện một tin trong nhóm (tự xoá ngay khi xong) — bật trong ⚙️
Công tắc khi bị tấn công. Chỉnh thời gian chờ bằng `CAPTCHA_SECONDS`.

**Tự bật khi có đợt vào dồn dập.** Đo trên 30 ngày: đợt dày nhất là 26 người vào một
nhóm trong 2 phút — nhóm bình thường không bao giờ như thế, đó là bot army đang đổ bộ.
Từ 8 người / 2 phút (`CAPTCHA_AUTO_JOINS`), bot tự bật captcha cho **riêng nhóm đó**
trong 30 phút rồi tự tắt, dù công tắc chung đang tắt. Rose bắt admin tự bật tay; ở đây
cửa chắn tự lên đúng lúc mà ngày thường bot vẫn im lặng.

## Chạy trên VPS (Hostinger, DigitalOcean… — kể cả máy đang chạy thứ khác)

Trên Windows, bấm đúp **`chuyen-sang-vps.bat`** (IP đặt sẵn trong file). Nó làm trọn:
gắn khoá SSH của máy này lên VPS (hỏi mật khẩu root **một lần**), cài đặt qua
`deploy/cai-dat-lan-dau.sh`, đẩy `.env` + `antispam.db`, bật dịch vụ, in log.

**Tắt bot trên máy này trước** (F4). Telegram chỉ cho một tiến trình nhận tin cùng token —
hai bot chạy song song là giật tin của nhau, cả hai đều lỗi.

Script cài đặt được viết để **an toàn trên máy dùng chung**: tạo user `antispam` riêng,
mọi thứ nằm trong `/opt/antispam`, **không bật `ufw`** (bật mà chỉ mở SSH là chặn luôn
website đang chạy ở 80/443 — suýt xảy ra thật), không đổi múi giờ của máy (bot nhận giờ
VN qua `Environment=TZ` trong file dịch vụ). Bot chỉ gọi ra ngoài, không cần mở cổng.

Sau đó: `git push` là VPS tự lấy code mới trong 2 phút (`antispam-update.timer`).
Điều khiển trên VPS: `ssh root@IP "cd /opt/antispam/app && /opt/antispam/venv/bin/python -m antispam_bot.cli"`.

## Điều khiển từ terminal (CLI)

Bật/tắt tính năng, xem ai đã bấm Start, thêm acc seeding — **không cần mở `.env`,
không cần khởi động lại bot**. Bấm đúp `cli.bat` là ra menu tương tác (bấm số để đảo
công tắc), hoặc gọi thẳng:

```bash
cli.bat list
```

```bash
cli.bat on captcha
```

```bash
cli.bat starters
```

```bash
cli.bat seeding add 123456789 987654321
```

Trên Linux/VPS: `python -m antispam_bot.cli ...` với cùng tham số.

CLI ghi thẳng vào `antispam.db` **nằm cạnh nó** — bot chạy ở đâu thì chạy CLI ở đó (bot trên
VPS mà bấm `cli.bat` trên Windows là ghi vào file cũ, bot không hề biết; CLI in rõ đường dẫn
đang ghi để khỏi nhầm). SQLite WAL cho phép ghi song song với bot. Ghi xong nó **đánh dấu đổi** (`cfg:version`), bot đang chạy thấy số đó khác là bỏ
cache luật và nạp lại ngay ở tin nhắn kế tiếp. Cùng mật khẩu với lúc mở bot.

## Hỏi bot "acc này được đối xử ra sao?"

`/who 123456789` (hoặc `/who @nick`, hoặc reply vào tin của họ): seeding ở mọi nhóm hay chỉ
vài nhóm, trusted, admin, chặn cứng, đã bấm Start chưa, đang có bao nhiêu lượt ban. Đây là
câu trả lời cho *"thêm rồi mà vẫn bị đá"* — thường là thêm **trong một nhóm** (chỉ nhóm đó)
thay vì nhắn riêng bot (mọi nhóm).

## Acc seeding: lấy ID từ những người đã bấm Start

Bảo từng acc seeding mở chat riêng với bot rồi bấm **Start** một lần. Sau đó:

- Trong bot: 👥 Acc seeding → **📋 Ai đã bấm Start** (hoặc gõ `/starters`) — hiện ID kèm
  tên, ID chưa là seeding gom sẵn một dòng `<code>` để bấm copy, và nút **➕ Thêm cả N acc**.
- Trên terminal: `cli.bat starters` rồi `cli.bat seeding all`.

Đừng bấm "thêm cả" mà không nhìn tên: **ai cũng bấm Start được**, kể cả kẻ spam đi dò
bot. Muốn bot tự lọc thì dùng `/scan_accounts` — nó đếm số nhóm chung, acc có mặt ở
2/3 số nhóm trở lên mới coi là của bạn.

## Ba kênh log

Trước đây mọi thứ đổ chung một kênh. Nay tách ba, mỗi kênh một việc:

| Kênh | Biến trong `.env` | Ghi gì |
|---|---|---|
| **Bot logs** | `LOG_CHAT_ID` | bot tự xử lý spam: ban, xoá, captcha tự bật — như trước |
| **Source logs** | `SOURCE_LOG_CHAT_ID` | bot xoá ảnh/video đăng lại (hoặc nghi trùng) ở nhóm tài nguyên — **gửi kèm luôn tấm ảnh/video đó** |
| **Manual logs** | `MANUAL_LOG_CHAT_ID` | admin tự tay xoá ai: ban/xoá trong Telegram, hoặc lệnh `/ban` |

Để trống `SOURCE_LOG_CHAT_ID` / `MANUAL_LOG_CHAT_ID` thì dùng chung `LOG_CHAT_ID` — cài đặt
cũ không phải sửa gì. Bot phải là admin ở từng kênh (kênh cần quyền *Post Messages*). Lúc
khởi động bot soát cả ba và in một dòng, ví dụ `Logs: bot ✓ · source ✓ · manual → bot logs`.

## Admin xoá tay → bot xoá ở mọi nhóm

Bot bắt không kịp, admin tự tay ban/xoá một người ở nhóm A bằng app Telegram như bình
thường. Bot thấy ngay, lấy ID người đó và **xoá luôn ở mọi nhóm còn lại**, rồi ghi vào
manual logs: ai bị xoá (bấm tên là mở hồ sơ), ID, ở nhóm nào, admin nào, xoá thêm ở mấy nhóm.

- Admin **ban** → nhóm khác cũng ban. Admin chỉ **xoá (mời ra)** → nhóm khác cũng chỉ mời
  ra, vào lại được.
- Admin, acc seeding, người tin cậy ở nhóm khác vẫn được miễn — log ghi rõ miễn mấy nhóm.
- Bot khác (bot captcha…) mời người ra **không** tính, chỉ người là admin mới tính. Admin
  ẩn danh vẫn tính.
- Lượt ban dây chuyền của chính bot không bị coi là xoá tay (không lặp vô tận); admin ban
  cùng một người ở hai nhóm liền tay thì chỉ chạy một lần.
- Lượt xoá tay **không** tính vào phanh tự động, `/last_bans` hay `/undo` — admin xoá
  10 người liền không làm bot tự phanh.

### Chừa lại nhóm nào: bỏ tick

Khách vào nhiều nhóm, admin chỉ muốn giữ lại ở một nhóm? Nếu người bị xoá **còn đang ở**
nhóm khác, bot chưa xoá ngay mà hỏi trước, bằng danh sách đúng những nhóm đó, tick sẵn hết:

```
👮 Admin Tèo vừa xoá Khách Quen (ID 123456789) ở Nhóm A.
Người này còn ở 2 nhóm khác. Nhóm nào muốn giữ lại thì bấm để bỏ tick:
[✅ Nhóm B]
[⬜ Nhóm C — giữ lại]
[🔨 Xoá ở 1 nhóm đã tick] [✋ Không xoá thêm]
```

- **Tick hết rồi bấm xoá** = như cũ: xoá ở mọi nhóm, kể cả chặn trước ở nhóm họ chưa vào.
- **Bỏ tick vài nhóm** = người này là khách, chỉ dọn bớt: nhóm còn tick bot chỉ **mời ra**
  (vào lại được), nhóm bỏ tick giữ nguyên, nhóm họ chưa vào không đụng tới.
- **✋ Không xoá thêm** = chỉ xoá ở nhóm admin vừa xoá.
- **Không ai bấm sau 5 phút** = làm theo các ô đang tick (chưa đụng gì thì là xoá ở mọi
  nhóm) — kẻ rải link vẫn bị dọn dù admin không cầm máy. Mỗi lần bấm tick được thêm 5 phút.

Bot nhắn riêng **người vừa xoá** (cần họ đã bấm Start bot); chưa được thì hỏi trong kênh
manual logs. Người vừa xoá, owner và bot admin bấm được. Xong thì tin hỏi đổi thành kết
quả, manual logs ghi thêm dòng *Giữ lại ở: …* và ai đã chọn. Bot khởi động lại giữa chừng
thì câu hỏi vẫn còn. Không còn ở nhóm nào khác thì không hỏi — xoá ngay như cũ. Lệnh `/ban`
không hỏi. Không muốn hỏi: tắt công tắc *Xoá tay: hỏi trước, chọn nhóm giữ lại* trong
⚙️, hoặc `XOA_TAY_HOI=false`.

**Khi bot chưa xoá kịp** — công tắc *Admin xoá tay là xoá ở mọi nhóm* đang tắt, bot đang
tạm ngưng, hoặc đang ở chế độ thử (`report`) — manual logs ghi rõ là **chưa** xoá ở nhóm
khác và đưa sẵn lệnh để admin xoá:

```
/ban 123456789
```

Hoặc `/ban @nick`, hoặc reply vào tin của người đó rồi gõ `/ban` (xoá luôn tin được
reply). Lệnh này luôn chạy, xoá ở **mọi nhóm**, cũng ghi vào manual logs. `/manual_bans`
xem lại 15 lượt xoá tay gần nhất. Gỡ ở mọi nhóm: nhắn riêng bot `/unban <id>`.

Cần bot là admin ở mọi nhóm — Telegram chỉ báo chuyện ai bị ban/xoá cho admin. Tắt bằng
`BAN_TAY_MOI_NHOM=false` hoặc trong ⚙️ Công tắc.

## Giờ mở / đóng nhóm

Mỗi ngày mở nhóm buổi sáng, đóng buổi tối. **Mọi thao tác làm trong chat riêng với bot**,
không gõ gì trong nhóm. Nhắn riêng bot một lần (hoặc /menu → 🕐 → ✏️ Đổi giờ):

```
/schedule 11:00 23:00
```

- **Đóng** = tắt hết quyền của thành viên (admin vẫn nhắn được).
- **Mở** = bật đúng bộ quyền nhóm dùng: *gửi tin nhắn, ảnh, video, tin nhắn video*. Nhạc,
  tin thoại, file, sticker/GIF, link xem trước, bình chọn… vẫn tắt.
- **Hỏi trước 10 phút, đúng giờ mới làm**: 22:50 bot nhắn riêng owner *"23:00 sẽ đóng
  nhóm"* kèm nút *✅ Đồng ý, 23:00 đóng* · *✋ Không đóng hôm nay* · *🔒 Đóng ngay bây
  giờ*. Đồng ý rồi vẫn đổi ý được. Đúng 23:00 mà không ai bấm thì bot **tự đóng** (tắt
  công tắc *Lịch đóng/mở: không ai bấm thì tự làm* trong ⚙️ thì phải bấm ✅ mới đóng).
  Owner chưa bấm Start với bot thì câu hỏi gửi vào bot logs. Kết quả (đóng được mấy
  nhóm, nhóm nào lỗi và vì sao) ghi vào bot logs. VPS tự cập nhật đúng trong 10 phút đó
  thì bot vẫn nhớ câu hỏi, đúng giờ vẫn làm.
- **Từng nhóm bằng nút**: /menu → 🕐 → **📋 Từng nhóm** — danh sách tên nhóm kèm 🔓 đang
  mở / 🔒 đang đóng. Bấm một nhóm để đóng / mở riêng nhóm đó, hoặc bỏ chọn *Theo lịch*
  cho nhóm mở 24/24.
- **Bằng lệnh**: `/close_group`, `/open_group` — mọi nhóm theo lịch; kèm chat_id
  (`/open_group -100…`) = chỉ nhóm đó. `/schedule off -100…` = nhóm đó không theo lịch.
- `/schedule` xem lịch và lần đóng/mở gần nhất · `/schedule off` / `on` tắt / bật lịch.

Giờ tính theo giờ Việt Nam, lịch lưu trong database nên khởi động lại không mất. Bot cần
quyền *Ban users* (cấm/hạn chế thành viên) ở mỗi nhóm. Người mới qua captcha lúc nhóm
đang đóng vẫn nhắn được bình thường khi nhóm mở lại.

## Sao lưu

Whitelist, acc seeding, từ cấm, bộ nhớ chiến dịch, những gì bot đã học — tất cả nằm
trong một file `antispam.db`. Mỗi ngày bot tự chép nó sang `backup/antispam-YYYYMMDD.db`
(dùng `VACUUM INTO` nên không cần dừng bot), giữ 14 bản gần nhất. Mất máy thì chép file
mới nhất về là chạy tiếp.

## Tự xoá tin nhắn dịch vụ

Những dòng chữ xám do Telegram tự sinh (*"X đã tham gia nhóm"*, *"X đã rời nhóm"*,
*"X đã ghim một tin nhắn"*…) được bot xoá luôn để nhóm sạch. Cấu hình bằng
`DELETE_SERVICE_MESSAGES` — liệt kê cách nhau bằng dấu phẩy, hoặc `all` / `none`:

| Giá trị | Xoá gì |
|---|---|
| `join` | "X đã tham gia nhóm" |
| `leave` | "X đã rời nhóm" |
| `pin` | "X đã ghim một tin nhắn" — tin vẫn được ghim, chỉ mất thông báo |
| `title` | đổi tên nhóm |
| `photo` | đổi / xoá ảnh nhóm |
| `videochat` | bắt đầu / kết thúc cuộc gọi nhóm |
| `forum` | tạo / sửa / đóng chủ đề trong nhóm forum |
| `other` | boost, giveaway, hẹn giờ tự xoá, chia sẻ danh bạ… |

Mặc định `join,leave,pin`. Bot vẫn ghi mốc thời gian gia nhập **trước khi** xoá tin, nên
luật "thành viên mới" không bị ảnh hưởng.

## Người dùng thường tra ID của mình

Ai cũng nhắn riêng cho bot rồi bấm **Start** được — bot trả về ID Telegram của họ và
giữ tin nhắn đó lại để copy. Gõ `/id` bất cứ lúc nào để xem lại.

Trong nhóm, `/id` cũng dùng được cho mọi người nhưng **cả lệnh lẫn phản hồi tự xoá sau
20 giây**, nên không làm ồn.

Menu lệnh được phân quyền để nhóm luôn im lặng: thành viên thường trong nhóm **không
thấy lệnh nào**, chat riêng chỉ thấy `/id`, còn admin nhóm thấy đủ bộ lệnh quản trị.

## Cài đặt

```bash
python -m venv .venv
```

```bash
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Copy `.env.example` thành `.env` rồi điền `BOT_TOKEN` lấy từ [@BotFather](https://t.me/BotFather).

## Chạy

```bash
.venv\Scripts\python.exe -m antispam_bot
```

## Thêm bot vào nhóm

1. Thêm bot vào nhóm, **cấp quyền admin** với ba quyền: *Delete messages*, *Ban users*,
   và *Restrict members* (cần cho captcha).
2. Trong @BotFather chạy `/setprivacy` → chọn bot → **Disable**. Không tắt privacy mode
   thì bot chỉ nhìn thấy lệnh, không đọc được tin nhắn thường và sẽ không lọc được gì.
3. Gõ `/id` trong nhóm để lấy `chat_id` và `user_id` — điền vào `OWNER_IDS`, `LOG_CHAT_ID`
   (và `SOURCE_LOG_CHAT_ID`, `MANUAL_LOG_CHAT_ID` nếu muốn tách kênh log).

## Cấu hình

Toàn bộ nằm trong `.env` (xem mô tả từng dòng trong `.env.example`). Vài mục quan trọng:

- `ACTION` — `ban` (mặc định) | `mute` | `delete` | `report`.
  **Khuyến nghị chạy `report` 1–2 ngày đầu**: bot không đụng gì cả, chỉ ghi log để bạn
  xem nó *sẽ* xử lý những ai. Xem log ổn rồi mới chuyển sang `ban`.
- `BLOCK_PHONES` / `BLOCK_MENTIONS` — tắt là tắt hẳn, không còn "phạt nhẹ" nữa.
- `BLOCK_FORWARDS` / `BLOCK_LINKS` — chặn cứng forward và link lạ. Nếu nhóm bạn hay
  chia sẻ link, đặt `BLOCK_LINKS_NEW_ONLY=true` để chỉ chặn với thành viên mới.
- `WHITELIST_DOMAINS` — các domain được phép. Áp dụng cho cả link trong QR.
- `SCAN_QR` / `QR_MAX_BYTES` — bật/tắt quét QR và giới hạn dung lượng ảnh tải về.
- `DELETE_SERVICE_MESSAGES` — tin dịch vụ nào cần tự xoá (xem mục riêng ở trên).
- `LOG_CHAT_ID` / `SOURCE_LOG_CHAT_ID` / `MANUAL_LOG_CHAT_ID` — ba kênh log (xem *Ba kênh log*).
- `BAN_TAY_MOI_NHOM` — admin xoá tay ở một nhóm thì bot xoá ở mọi nhóm (mặc định bật).
- `XOA_TAY_HOI` — người bị xoá tay còn ở nhóm khác thì hỏi trước, bỏ tick nhóm muốn giữ lại
  (mặc định bật).
- `LICH_TU_LAM` — giờ mở/đóng nhóm: đúng giờ mà không ai bấm thì tự làm (mặc định bật).

Ai **không bao giờ** bị đụng tới: admin nhóm, `OWNER_IDS`, người được `/trust`,
bot khác, admin ẩn danh, và bài đăng tự động từ kênh liên kết.

## Điều khiển: menu nút bấm

Nhắn riêng cho bot và bấm **Start** (hoặc gõ `/menu` ở bất cứ đâu). Mọi thứ đều đến
được bằng nút, mỗi màn hình trả lời đúng ba câu: *đang có gì, làm được gì tiếp, quay
lại đâu.*

| Nút | Làm gì |
|---|---|
| 👥 Acc seeding | Xem/thêm/bớt nick của bạn; 🔍 **Quét** tự tìm sau khi các acc bấm Start |
| 🚫 Từ cấm | Bấm một bộ dựng sẵn là nạp/gỡ ngay; ➕ thêm cụm từ riêng |
| 🔗 Link & @ | Domain, @username, số điện thoại được phép |
| ⚙️ Công tắc | Bật/tắt từng luật, có hiệu lực ngay — kể cả **Captcha** |
| 📡 Chiến dịch | Bot đang coi những gì là chiến dịch rải |
| 🧠 Đã học | Bot học được gì từ những lần bạn gỡ ban |
| 📋 / ↩️ | Ban gần đây / gỡ lượt vừa rồi |
| 🕐 Giờ mở/đóng | Xem lịch, đổi giờ, đóng / mở mọi nhóm hoặc từng nhóm, bật / tắt lịch |
| ⏸ / 🧪 | Tạm ngưng / chuyển chế độ thử (chỉ ghi log, không ban) |

Thêm bất kỳ thứ gì: bấm ➕, bot hỏi một câu, bạn trả lời là xong. Menu gọi **đúng hàm
của lệnh gõ tay**, nên hai đường không bao giờ lệch nhau.

**Lệnh gõ** vẫn dùng được cho người đã quen — gõ `/help` để xem đủ. Quy tắc phạm vi:
*nhắn riêng bot = áp dụng mọi nhóm; gõ trong một nhóm = chỉ nhóm đó.* Trong nhóm, mọi
phản hồi tự xoá sau 20 giây; người không phải admin gõ lệnh thì lệnh bị xoá luôn.

Menu lệnh của Telegram được phân quyền để nhóm luôn im lặng: thành viên thường **không
thấy lệnh nào**, admin nhóm thấy 14 lệnh hay dùng, owner thấy 32 (bot admin 28) trong chat riêng.

## Kiểm thử

```bash
.venv\Scripts\python.exe tests\test_detector.py
```

In ra điểm của từng mẫu spam/tin sạch. Khi bạn thêm từ khoá mới vào
`antispam_bot/detector.py`, thêm mẫu vào `tests/test_detector.py` rồi chạy lại để chắc
chắn không chặn oan tin nhắn bình thường.

```bash
.venv\Scripts\python.exe tests\test_qrscan.py
```

Kiểm thử QR đầu-cuối: tự tạo ảnh QR, giải mã, rồi đưa qua bộ luật. Tự bỏ qua nếu
có OpenCV.

Lần chạy đầu mất khoảng 5–6 giây để biên dịch `.pyc`, các lần sau chỉ hơn 1 giây.
Đừng bấm Ctrl+C khi thấy nó "đứng im" lúc khởi động.

## Cấu trúc

```
antispam_bot/
  config.py     đọc .env
  normalize.py  chuẩn hoá text: bỏ dấu, ký tự ẩn, homoglyph, leetspeak
  detector.py   từ khoá + regex + luật dứt khoát  ← chỉnh ở đây khi muốn thêm luật
  ngucanh.py    xét ngữ cảnh quanh từ cấm trước khi kết luận
  raivai.py     chống rải hàng loạt (dồn tin / lặp / phối hợp)
  vantay.py     vân tay chữ chịu được sửa đổi nhỏ (SimHash)
  anhhash.py    vân tay ảnh chịu được nén/thu nhỏ (pHash)
  trunglap.py   chống ảnh/video đăng lại trong một nhóm
  tuhoc.py      học từ những lần admin gỡ ban
  log_channels.py  ba kênh log + nhận biết admin xoá tay
  kick_choice.py   xoá tay: hỏi xoá thêm ở nhóm nào, bỏ tick nhóm giữ lại (không gọi Telegram)
  group_hours.py   giờ mở / đóng nhóm: bộ quyền, lịch, câu hỏi (không gọi Telegram)
  captcha.py    captcha khi vào nhóm (phần logic thuần)
  menu.py       dựng menu nút bấm từ dữ liệu (không gọi Telegram)
  qrscan.py     giải mã QR trong ảnh (OpenCV, tuỳ chọn)
  ocr.py        đọc chữ trong ảnh (Tesseract, tuỳ chọn)
  control.py    công tắc bật/tắt lúc chạy, tạm ngưng, đổi chế độ
  console.py    mật khẩu mở bot, phím tắt trên terminal
  storage.py    SQLite: thành viên, vi phạm, whitelist, bộ nhớ nội dung, phản hồi
  bot.py        handler Telegram, thực thi hình phạt, lệnh và menu
  __main__.py   khởi chạy
tests/
  test_detector.py  luật + những tin thật từng bị ban oan
  test_vantay.py    vân tay chữ + bộ nhớ chiến dịch
  test_tuhoc.py     vân tay ảnh + tự học
  test_trunglap.py  ảnh/video đăng lại: vân tay, database, xoá / reply nghi trùng
  test_captcha.py
  test_menu.py
  test_log_channels.py  ba kênh log, admin xoá tay, lệnh /ban
  test_kick_choice.py   xoá tay: hỏi, bỏ tick nhóm giữ lại, hết giờ, bấm trùng, khởi động lại
  test_group_hours.py   giờ mở / đóng nhóm, câu hỏi kèm nút, chọn từng nhóm, /schedule
```

## Bot chạy nhưng không thấy làm gì?

Theo thứ tự hay gặp nhất:

1. **Bot chưa là admin, hoặc thiếu quyền.** Không có quyền thì bot im lặng theo đúng
   nghĩa đen — không xoá được tin nào, không ban được ai. Bot tự phát hiện và ghi log
   đỏ ngay khi nhận tin đầu tiên trong nhóm, hoặc gõ `/status` trong nhóm để xem.
2. **Chưa tắt privacy mode** (`/setprivacy` → Disable ở @BotFather). Bot vẫn thấy tin
   dịch vụ (vào/rời nhóm) nhưng **không đọc được tin nhắn thường**, nên chỉ xoá được
   thông báo vào/rời mà không lọc được spam. Sau khi tắt phải **kick bot ra rồi thêm
   lại** thì mới có hiệu lực.
3. **Bạn đang thử bằng tài khoản admin.** Admin nhóm và `OWNER_IDS` luôn được bỏ qua —
   hãy thử bằng một tài khoản thường.
4. **Tin nhắn thử chưa đủ điểm.** Gõ mỗi chữ "lừa đảo" thì **0 điểm** — đó là chủ ý,
   để mọi người còn cảnh báo nhau về lừa đảo. Muốn thử thật, dùng một tin giống spam
   thật, ví dụ:

   > Tuyển CTV online làm việc tại nhà, thu nhập 500k/ngày, không cần kinh nghiệm.
   > Inbox zalo 0912345678

   Hoặc reply `/check` vào tin nhắn bất kỳ để xem nó được bao nhiêu điểm và vì sao.

## Lưu ý

- `ACTION=ban` dùng `revoke_messages=True`, tức là **xoá luôn toàn bộ tin nhắn của
  người đó trong 48h gần nhất** — dọn sạch cả loạt spam chứ không chỉ tin vừa gửi.
- Bot không thể ban admin nhóm; Telegram không cho phép.
- Không có bộ lọc nào chính xác 100%. `/check` và `ACTION=report` là hai công cụ để
  bạn hiệu chỉnh ngưỡng trước khi bật chế độ ban thật.
- Dữ liệu nằm trong `antispam.db` (SQLite, tạo tự động). File `.env` và `*.db` đã
  được `.gitignore` bỏ qua — đừng commit token.
