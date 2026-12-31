# Bot báo giá và phân tích chu kỳ Binance

Bot cho hai loại tín hiệu: **spot** dài hạn (30 ngày, chỉ mua) và **futures** ngắn hạn (24 giờ, LONG hoặc SHORT). Đọc giá không cần API key. Đặt lệnh chỉ chạy trên **tài khoản Demo, tiền ảo**.

## Chạy tự động (Windows)

1. Cài Python 3.9 trở lên, nhớ tick "Add python.exe to PATH".
2. Bấm đúp `start.bat`. Lần đầu nó cài thư viện và hướng dẫn kết nối Telegram, sau đó tự theo dõi liên tục.
3. Muốn bot tự chạy khi mở máy, bấm đúp `autostart.bat`. Bấm lần nữa để tắt.

Bot kiểm tra tín hiệu mỗi 5 phút và chỉ nhắn khi kết luận đổi, ví dụ CHỜ -> MUA. Mỗi 12 giờ nó gửi một tin ngắn để bạn biết bot còn sống. Máy phải bật, không ngủ và có mạng. Chỉ mở một cửa sổ bot, nếu không tin sẽ bị gửi hai lần.

Dưới mỗi tín hiệu có nút mở trang spot của coin đó trên Binance. Bot không bao giờ tự đặt lệnh khi bạn chưa xác nhận. Nhắn `/signal` cho bot để hỏi kết luận bất cứ lúc nào, bot thường trả lời trong vài giây.

Token Telegram nằm trong file `.env`, không gửi file này cho ai.

## Nút đặt lệnh bằng tiền ảo

1. Bấm đúp `setup-demo.bat`, dán API key tạo ở https://demo.binance.com. Không dùng key tài khoản thật.
2. Khởi động lại `start.bat`.
3. Tín hiệu trên Telegram sẽ có nút LONG / SHORT / MUA NGAY. Bấm nút, xem lại khối lượng và mức lỗ, rồi bấm XÁC NHẬN.

Bot làm gì để không cháy tài khoản:

- Tính khối lượng theo số dư, sao cho chạm cắt lỗ mất khoảng 1% số dư, đã gồm phí.
- Futures dùng ký quỹ cô lập, đòn bẩy tối đa 3x, và tự giảm nếu điểm thanh lý không xa ít nhất gấp đôi cắt lỗ.
- Tối đa 3 vị thế futures cùng lúc, mỗi coin một vị thế.
- Đặt cắt lỗ và chốt lời trên sàn ngay sau khi khớp. Nếu đặt không được, bot đóng vị thế ngay.
- Huỷ lệnh nếu giá đã chạy quá 1/4 khoảng cắt lỗ. Nhắc đóng khi hết thời hạn tín hiệu.

Tài khoản futures Demo phải ở One-way Mode. Giá Demo gần giống nhưng không y hệt giá thật.

## Lưu vết và đánh giá

Bot tự ghi mọi thứ vào `journal.db`:

- Mọi kết luận, kể cả CHỜ và tín hiệu bạn không vào lệnh, kèm giá, xác suất, từng phiếu kỹ thuật và lý do bị chặn.
- Kết quả thật của từng tín hiệu khi hết tầm nhìn: chạm chốt lời, cắt lỗ hay hết hạn, lãi lỗ theo R sau phí.
- Lệnh Demo, nút đã bấm, mọi tin đã gửi, và phiên bản code/cấu hình lúc đó.

Xem đánh giá: nhắn `/report` trên Telegram, hoặc bấm đúp `review.bat` để có thêm file `review-NGÀY.zip` mở được bằng Excel. Mỗi tuần bot tự gửi một báo cáo.

Nguyên tắc khi chỉnh bot: chờ ít nhất 30 lệnh, mỗi lần chỉ đổi một thứ, rồi đo lại từ đầu. Chỉnh theo vài lệnh thua gần nhất thường làm bot tệ hơn. Tín hiệu spot cần 30 ngày mới chấm điểm được. Muốn giữ dữ liệu lâu dài thì sao lưu `journal.db`.

## Lệnh gõ tay (không bắt buộc)

```
python -m pip install -r requirements.txt
python bot.py setup
python bot.py demo
python bot.py watch
python bot.py signal
python bot.py posts
python bot.py review
python bot.py compare
python bot.py analyze
```

## Chỉnh config.json

| Mục | Ý nghĩa |
|---|---|
| `symbols` | Các cặp cần theo dõi |
| `alerts` | Báo khi giá đổi `percent` % trong `minutes` phút |
| `cooldown_minutes` | Thời gian chờ trước khi báo lại cùng một loại cảnh báo |
| `interval`, `candles` | Loại nến và số nến lịch sử dùng để phân tích |
| `train` | Số nến dùng để tìm chu kỳ ở mỗi lần kiểm tra |
| `horizon` | Dự báo bao nhiêu nến tới |
| `touch_pct` | Mức % dùng để tính xác suất giá chạm tới |

## Cách đọc kết quả

- **Chu kỳ mạnh nhất, p**: tìm bằng biến đổi Fourier trên lợi suất log. Dữ liệu ngẫu nhiên cũng luôn có một chu kỳ "mạnh nhất". p là xác suất dữ liệu không có chu kỳ vẫn cho đỉnh cao như vậy. p nhỏ hơn 0.05 mới đáng chú ý.
- **Kiểm tra quá khứ**: ở mỗi thời điểm, bot chỉ dùng dữ liệu trước đó để đoán đoạn sau, rồi đếm số lần đúng. Khoảng 50% là như tung đồng xu.
- **P(giá tăng)**: tỷ lệ giá thật sự tăng trong những lần chu kỳ báo giống hiện tại. Khoảng 95% còn chứa mức nền nghĩa là tín hiệu chưa thêm thông tin.
- **Vùng giá 90%, P(chạm)**: mô phỏng 5.000 đường giá từ biến động lịch sử, giả định không có xu hướng. P(chạm) tính theo giá đóng nến nên thường thấp hơn thực tế một chút.
- **Dòng =>**: chỉ báo có dấu hiệu khi cả hai kiểm định đều có p nhỏ hơn 0.05 và đoán đúng trên 50%.

## Đọc kết luận signal

- **Xác suất** lấy từ lịch sử: trong những ngày có tổng phiếu gần giống hôm nay (lệch tối đa 1), bao nhiêu lần giá tăng sau N ngày. Ít mẫu thì xác suất bị kéo về 50%.
- **MUA** khi xác suất tăng từ 55%, **BÁN** khi từ 45% trở xuống, còn lại là **CHỜ**.
- Mỗi coin có hai kết luận riêng, ghi rõ SPOT hoặc FUTURES. Nếu giá hiện tại đã đi quá 1/4 khoảng cắt lỗ so với giá đóng nến, bot chuyển MUA thành CHỜ.
- **NGHIÊNG** nghĩa là cách đoán này chưa chứng minh được là tốt hơn mức nền trên dữ liệu quá khứ.
- **Mức nền** là tỷ lệ tăng của mọi ngày, không xét phiếu. Xác suất gần mức nền nghĩa là các phiếu gần như không thêm thông tin.
- Xác suất spot đổi khi nến ngày đóng (7 giờ sáng Việt Nam), futures đổi mỗi 4 giờ. Giữa hai lần đó, kết luận vẫn có thể đổi nếu giá chạy xa hoặc có bài đăng gây biến động.

- **Cắt lỗ** cách giá vào 2N (N là biên độ dao động trung bình 20 ngày, theo quy tắc Turtle). **Chốt lời** xa gấp 2 lần cắt lỗ với spot, 1,5 lần với futures.
- **Kỳ vọng** tính từ các lần tương tự trong quá khứ, đã trừ phí. Nếu bằng 0 hoặc âm, bot chuyển MUA thành CHỜ.
- **Mua tối đa** tính sao cho chạm cắt lỗ thì mất khoảng 1% vốn cộng phí, và không quá 25% vốn cho một coin.

Đổi vốn và mức rủi ro trong mục `signal` của config.json:

| Mục | Ý nghĩa |
|---|---|
| `check_minutes` | Kiểm tra tín hiệu mỗi bao nhiêu phút |
| `summary_hours` | Gửi tin tóm tắt mỗi bao nhiêu giờ, 0 là tắt |
| `capital_usdt` | Tổng vốn của bạn |
| `risk_percent` | % vốn chấp nhận mất mỗi lệnh |
| `max_position_percent` | % vốn tối đa cho một coin |
| `reward_ratio` | Chốt lời xa gấp mấy lần cắt lỗ |
| `main_days`, `horizons` | Tầm nhìn chính và các tầm nhìn phụ, tính bằng ngày |

Mục `futures`: `main_bars` và `horizons` tính bằng số nến 4 giờ, `max_leverage` là đòn bẩy tối đa, `max_margin_percent` là % số dư tối đa làm ký quỹ một lệnh.

### Quy tắc để không cháy tài khoản

1. Không tăng đòn bẩy hay mức rủi ro 1% để gỡ lỗ.
2. Đặt lệnh OCO trên Binance ngay sau khi mua, để cắt lỗ và chốt lời nằm sẵn trên sàn.
3. Không dời cắt lỗ xuống, không mua thêm khi đang lỗ.
4. Tổng lỗ trong tháng tới 6% vốn thì nghỉ đến tháng sau.

Cắt lỗ không đảm bảo tuyệt đối: giá sập nhanh có thể khớp thấp hơn hoặc không khớp nếu dùng stop-limit, và các coin thường giảm cùng lúc.

## Người có ảnh hưởng

Tất cả nguồn đều miễn phí, không cần tài khoản:

| Nguồn | Đọc lại mỗi | Nội dung |
|---|---|---|
| Kênh Telegram Watcher Guru, BWEnews | 15 giây | Tin nhanh có nhắc Trump, Musk, CZ, Richard Teng, Yi He... |
| Truth Social của Trump, qua trumpstruth.org | 60 giây | Bài gốc của Trump |
| Cointelegraph | 60 giây | Tin có nhắc tên họ |

Tốc độ thật còn phụ thuộc kênh đăng lại nhanh hay chậm, và không phải bài nào trên X cũng được đăng lại. Thêm kênh công khai khác trong `social.feeds` của config.json: `{"name": "Tên", "telegram": "ten_kenh"}`.

- `watch` báo khi có bài mới, rồi báo phản ứng giá sau khoảng 15 phút.
- `posts` liệt kê bài gần đây và thống kê phản ứng giá theo từng người. Dữ liệu dồn dần trong `posts.jsonl`.
- **z** là mức giá đổi so với dao động thường của coin. Từ 3 trở lên là bất thường.
- Trong `signal`, bài đăng chỉ có thể chuyển MUA/BÁN thành CHỜ: khi bài vừa ra chưa đo được, khi giá giật mạnh ngược hướng, hoặc khi đang giật mạnh trong 60 phút đầu. Nó không làm tăng xác suất.
- Bot không tự hiểu bài khen hay chê, và giá đổi sau bài đăng có thể do nguyên nhân khác.
- Bài mời gửi coin để nhận lại gấp đôi luôn là lừa đảo, kể cả khi đăng từ tài khoản thật.

## Đọc bảng compare

Mỗi thuật toán chỉ mua rồi bán (không bán khống, không đòn bẩy) trên nến ngày, dùng tham số kinh điển.

- **Lãi/năm, Sụt max**: sau phí. Luôn so với dòng "Mua rồi giữ".
- **Giữ**: tỷ lệ thời gian nắm coin.
- **p**: xác suất một nhóm 9 thuật toán chọn thời điểm bừa cho kết quả tốt bằng vậy. Đã bù cho việc thử 9 cái cùng lúc trên một cặp, nhưng chưa bù cho việc thử nhiều cặp.
- **ĐẠT**: p nhỏ hơn 0.05, có lãi sau phí, và chọn thời điểm tốt ở cả nửa đầu lẫn nửa sau dữ liệu. Đáng tin hơn khi đạt ở nhiều cặp.
- **Hiện tại**: trạng thái của thuật toán, không phải lời khuyên mua bán.

Muốn đổi phí, thêm vào config.json: `"compare": {"days": 5000, "cost_percent": 0.15}`

## Giới hạn

- Phân tích nhiều cặp nhiều lần thì thỉnh thoảng sẽ có tín hiệu "đẹp" do may mắn.
- Chưa tính phí giao dịch và trượt giá.
- Mô hình không biết tin tức, và quy luật cũ có thể ngừng đúng bất cứ lúc nào.
- Đây là công cụ thống kê, không phải lời khuyên đầu tư.
