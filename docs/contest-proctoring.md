# Kỳ thi có giám sát: hướng dẫn cho giáo viên

Học sinh làm cả kỳ thi trong một trang gọi là phòng thi: đọc đề, viết code, chạy
thử và nộp bài. OJ ghi lại lúc rời trang, quá trình gõ và một số dấu hiệu khác để
giáo viên xem. OJ không tự trừ điểm và không tự kết luận gian lận.

## Trước buổi thi

1. Mở trang **Chỉnh sửa** của kỳ thi, bật **Kỳ thi có giám sát**. Các tính năng
   đi kèm đều bật sẵn, tắt cái nào không cần.
2. Với bài về nhà kéo dài nhiều ngày, đặt thêm giới hạn thời gian cho mỗi lượt làm.
   Học sinh đã vào phòng thì không tự rời được cho tới khi hết giờ hoặc kết thúc
   bài. Ô này chỉ có ở trang quản trị. Nên tắt yêu cầu mã phòng cho loại bài này.
3. Báo trước cho học sinh những gì được ghi lại. Màn hình vào phòng cũng liệt kê.
4. Dặn học sinh dùng Chrome hoặc Edge bản mới, trên máy tính.
5. Dặn học sinh lưu và đóng việc khác, rồi bật chế độ không làm phiền để thông báo
   của máy không kéo các em ra ngoài:
   - Windows: bấm vào đồng hồ ở góc phải dưới, bật **Không làm phiền**.
   - macOS: mở Trung tâm điều khiển, chọn **Tập trung**, bật **Không làm phiền**.

### Tiện ích trình duyệt

Trang web không tắt được tiện ích và chỉ nhận ra một phần. Muốn chặn chắc chắn thì
phải chuẩn bị máy:

- **Phòng máy của trường:** đặt chính sách `ExtensionInstallBlocklist` với giá trị
  `*` cho Chrome và Edge.
- **Máy cá nhân:** cửa sổ Khách (Guest) của trình duyệt có thể giúp, nhưng chưa
  được thử với phòng thi. Hãy thử trước, đừng dùng lần đầu trong buổi thi thật.
- **Kỳ thi quan trọng:** cân nhắc Safe Exam Browser. OJ chưa tích hợp phần mềm này.

## Trong buổi thi

### Mã phòng

Mở kỳ thi, chọn tab **Giám sát**, bấm **Mã phòng** rồi chiếu lên bảng. Mã đổi mỗi
phút, mã vừa đổi vẫn dùng được thêm một phút. Học sinh nhập mã khi:

- vào phòng lần đầu;
- chuyển sang trình duyệt hoặc máy khác;
- mở lại phòng sau khi mất kết nối quá 2 phút.

Nên để trang mã mở suốt buổi. Nếu nghi mã bị lộ, bấm **Đổi khóa**. Mã không ngăn
được việc học sinh trong lớp nhắn mã cho bạn ở ngoài, nên hãy xem thêm cột IP.

### Màn hình giám sát

Tab **Giám sát** hiện cả lớp và tự cập nhật. Bấm tên học sinh để xem chi tiết. Có
thể bật hoặc tắt từng tính năng cho cả lớp, hoặc chọn vài học sinh rồi đặt riêng.
Thay đổi có hiệu lực sau vài giây và được ghi lại.

Nếu phòng thi trục trặc với một học sinh, chọn học sinh đó rồi bấm **Tắt giám sát
cho học sinh đã chọn**. Em làm tiếp trên trang bài tập thông thường, bài đã nộp vẫn
giữ nguyên.

### Kết thúc bài

Học sinh bấm **Kết thúc bài thi**, xem bảng tổng kết rồi xác nhận. OJ không tự nộp
code còn dở. Em nào bấm nhầm thì mở trang chi tiết của em đó, bấm **Mở lại bài**;
em vào lại bằng mã phòng và không được cộng thêm giờ.

### Bảo vệ đề bài

Công tắc **Bảo vệ đề bài** mặc định tắt. Khi bật, đề không nằm trong mã nguồn trang,
in ra bị trắng, và phần lớn cách lưu trang hay tiện ích đọc chữ không lấy được đề. Học
sinh vẫn đọc, cuộn và tìm bằng `Ctrl+F` như thường. Bật hoặc tắt giữa giờ chỉ có tác
dụng khi học sinh tải lại phòng thi.

Đề bị làm mờ khi học sinh sang cửa sổ khác hoặc giữ phím Windows, và bị ẩn khi mở công
cụ nhà phát triển. Phím `PrtSc` và công cụ nhà phát triển được ghi thành tín hiệu bất
thường. Các bước này chỉ làm khó: không chặn được điện thoại, phần mềm quay màn hình và
đề dạng PDF.

### Hết giờ và truất quyền

Khi còn 5 phút và 1 phút, phòng thi hiện một dải nhắc trên đỉnh trang, kèm tên các
bài có code chưa nộp. Hết giờ, đề và khung code được thay bằng màn hình **Đã hết giờ
làm bài**, nút **Chạy** và **Nộp bài** bị khóa, rồi trang tự về kỳ thi sau 10 giây.

Em nào bị truất quyền sẽ thấy thông báo riêng và lời nhắc liên hệ giáo viên. Nếu
truất quyền nhầm, bấm bỏ truất quyền trên bảng xếp hạng rồi bảo em đó vào lại kỳ thi.

## Đọc số liệu

| Số liệu | Nghĩa |
|---|---|
| Rời trang | Rời khỏi OJ từ 2 giây trở lên: đổi tab, đổi cửa sổ, đóng trang |
| Liếc ra ngoài | Rời dưới 2 giây; thường do thông báo hoặc bấm nhầm |
| Xem trang khác trong OJ | Chuyển sang tab OJ khác, có ghi trang nào |
| Mất kết nối | Máy chủ không nhận được tín hiệu; thường do mạng |
| Không thao tác | Không động vào chuột và bàn phím từ 4 phút; phòng thi hỏi thăm từ phút thứ 3. Có thể em đang nghĩ hoặc làm nháp |
| Chặn dán | Thử dán nội dung từ ngoài phòng thi |
| Lần chèn lớn nhất | Số ký tự nhiều nhất thêm vào trong một lần |
| Không rõ nguồn gốc | Đoạn chèn trên 40 ký tự không trùng nội dung nào đã có trong phòng thi |
| Tín hiệu bất thường | Có dấu hiệu tiện ích can thiệp vào trang |

Một con số riêng lẻ không chứng minh gian lận. Hãy xem lúc rời trang và đoạn code
xuất hiện ngay sau đó, phát lại quá trình gõ, rồi hỏi học sinh.

## Giới hạn

- Không thấy được điện thoại, máy thứ hai hay người ngồi cạnh.
- Không biết học sinh mở trang nào bên ngoài OJ, chỉ biết em đã rời đi.
- Trình duyệt không cho chặn mọi phím tắt, ví dụ `Alt+Tab` và phím Windows. Khi
  dùng chúng, việc rời trang vẫn được ghi.
- Người rành kỹ thuật vẫn có thể sửa dữ liệu mà trình duyệt gửi lên.
- Thông báo của Zalo, Messenger hay hệ điều hành không tắt được từ trang web.

## Lưu dữ liệu

Sau 30 ngày kể từ lúc kỳ thi kết thúc, OJ xóa quá trình gõ, bản nháp, nhật ký ra
vào, địa chỉ IP và thông tin trình duyệt. Chỉ còn các số tổng. Bài nộp và điểm
không bị ảnh hưởng. Trang chi tiết của từng học sinh ghi rõ ngày xóa.

## Dành cho người vận hành máy chủ

Khi triển khai:

1. Sao lưu cơ sở dữ liệu, rồi chạy `python manage.py migrate`.
2. Chạy `python manage.py compilemessages` để có tiếng Việt.
3. Chạy `collectstatic` và `compress` như mỗi lần cập nhật giao diện.
4. Khởi động lại web, Celery worker và Celery beat. Beat chạy việc xóa dữ liệu
   lúc 01:00 hằng ngày.

Các máy chủ web phải dùng chung cache để giới hạn số lần nhập sai mã. Nếu chạy
nhiều máy chủ thì đồng hồ của chúng phải khớp nhau. Đổi số ngày lưu bằng
`PROCTOR_RETENTION_DAYS`.

Mỗi lượt chạy thử giữ một tiến trình web cho tới khi có kết quả. Hãy bảo đảm số
tiến trình web đủ cho lúc nhiều học sinh cùng bấm **Run**.

Để dừng giám sát ngay, tắt **Kỳ thi có giám sát** ở kỳ thi đó. Công cụ MCP đọc số
liệu giám sát được mô tả trong [mcp.md](mcp.md).
