# Lightshot GitHub (Windows)

Tiện ích chụp màn hình kiểu Lightshot, viết bằng Python/Tkinter. Chạy độc lập, không can thiệp vào CoinGlass Legend.

## Chức năng

- Nhấn **PrtSc** hoặc **Ctrl + Shift + S** để mở lớp phủ chọn vùng màn hình.
- Kéo chuột để chọn vùng; nhấn **Esc** để huỷ hoặc **Ctrl + A** để chọn toàn màn hình.
- Chú thích ảnh bằng bút tự do, mũi tên, khung chữ nhật, elip và chữ; có hoàn tác.
- Lưu PNG/JPEG vào máy, copy ảnh vào clipboard Windows hoặc upload trực tiếp lên GitHub.
- Ảnh tải lên được lưu theo thư mục `screenshots/lightshot/YYYY/MM/`, tên file có timestamp để không ghi đè ảnh cũ.
- GitHub token được lưu trong **Windows Credential Manager** thông qua `keyring`; không ghi token vào source code hay file cấu hình.

## Cài đặt và chạy

1. Cài Python 3.10 trở lên trên Windows, bật Python Launcher (`py`).
2. Nhấp đúp `INSTALL_AND_RUN.bat`. Script ưu tiên Python 3.13 nếu đã cài, tự tạo môi trường ảo `.venv`, cài thư viện và chạy ứng dụng. Giữ cửa sổ đen mở để xem lỗi nếu có.
3. Nhấn **Cài đặt GitHub** trong ứng dụng.

Sau khi cài lần đầu, có thể chạy `RUN.bat` để mở nhanh mà không cài lại thư viện. Nếu ứng dụng không mở, chạy `CHECK_ENV.bat`; file `diagnostic.txt` sẽ ghi kết quả kiểm tra Python, Tkinter, thư viện, chụp màn hình và clipboard.

## Cấu hình GitHub lần đầu

Tạo Fine-grained Personal Access Token trong GitHub Settings → Developer settings → Personal access tokens. Chỉ cấp quyền cho repository đích và bật **Contents: Read and write**. Với repository mặc định, điền:

- Repository: `dkmbm11-pixel/1`
- Branch: `main`
- Thư mục lưu: `screenshots/lightshot`
- GitHub token: token vừa tạo

Nhấn **Lưu**. Token chỉ được lưu trong Credential Manager của tài khoản Windows hiện tại. Không gửi token cho người khác và không commit token vào GitHub.

## Sử dụng

1. Nhấn `PrtSc` hoặc `Ctrl + Shift + S`.
2. Kéo vùng muốn chụp.
3. Dùng thanh công cụ để vẽ/chèn chú thích nếu cần.
4. Chọn **Copy ảnh**, **Lưu ảnh**, hoặc **Upload GitHub**.
5. Sau upload, ứng dụng hiện URL của ảnh và có thể copy link.

Ảnh lưu trên máy nằm trong `Pictures\\Lightshot GitHub`. Cấu hình ứng dụng nằm trong `%APPDATA%\\Lightshot GitHub\\settings.json`.

## Quyền riêng tư

Repository mặc định `dkmbm11-pixel/1` hiện là **public**. Vì vậy, ảnh upload vào repository này có thể được người khác xem. Không upload ảnh chứa mật khẩu, token, thông tin tài khoản hoặc nội dung riêng tư. Muốn giữ ảnh riêng tư, hãy đổi cấu hình sang một repository **private** mà token có quyền ghi.

Ứng dụng chỉ upload ảnh khi người dùng bấm **Upload GitHub**; không tự chụp hoặc upload nền.

## Xử lý lỗi thường gặp

- **401**: token sai, hết hạn hoặc bị revoke.
- **403**: token chưa có quyền `Contents: Read and write`, hoặc GitHub giới hạn request.
- **404**: sai repository/branch hoặc token không được cấp quyền truy cập.
- **Không nhận PrtSc**: thử `Ctrl + Shift + S` hoặc nút **Chụp vùng màn hình**. Trên Windows, có thể cần tắt tuỳ chọn dùng phím Print Screen để mở Snipping Tool.
- **Ứng dụng không mở**: không chạy file `.py` bằng cách nhấp đúp. Hãy chạy `INSTALL_AND_RUN.bat`; nếu vẫn lỗi, chạy `CHECK_ENV.bat` và gửi nội dung `diagnostic.txt`.
- **Copy ảnh không hoạt động**: chạy lại `INSTALL_AND_RUN.bat` để cài `pywin32`.
