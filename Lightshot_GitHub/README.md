# Lightshot GitHub (Windows)

Tiện ích chụp màn hình kiểu Lightshot. Ứng dụng chạy độc lập, không can thiệp vào CoinGlass Legend.

## Chức năng

- Nhấn **Ctrl + Q** để mở lớp phủ chọn vùng màn hình.
- Kéo chuột để chọn vùng; nhấn **Esc** để huỷ hoặc **Ctrl + A** để chọn toàn màn hình.
- Chú thích ảnh bằng bút tự do, mũi tên, khung chữ nhật, elip và chữ; có hoàn tác.
- Lưu PNG/JPEG vào máy, copy ảnh vào clipboard Windows hoặc upload trực tiếp lên GitHub.
- Tên ảnh đánh số tăng dần `1.png`, `2.png`, `3.png`...; số được dùng chung khi lưu máy và upload GitHub, và được ghi nhớ sau khi đóng ứng dụng. Ảnh upload nằm trực tiếp trong thư mục đã cấu hình, không tự tạo thư mục ngày/tháng/năm.
- Các nút **Lưu ảnh / Copy ảnh / Upload GitHub / Chụp lại** nằm ở thanh trên cùng cửa sổ chỉnh sửa.
- GitHub token được lưu trong **Windows Credential Manager** thông qua `keyring`; không ghi token vào source code hay file cấu hình.

## Chạy bản portable (không cần cài Python)

Bản portable là lựa chọn khuyến nghị nếu chỉ muốn sử dụng ứng dụng:

1. Mở repository trên GitHub → tab **Actions** → workflow **Build Lightshot GitHub Portable (Windows)**.
2. Chọn lần chạy thành công gần nhất và tải artifact `LightshotGitHub-Portable-Windows`.
3. Giải nén toàn bộ ZIP vào một thư mục.
4. Nhấp đúp **RUN_PORTABLE.bat**. Không cần cài Python, pip hoặc các thư viện.

Gói portable có cấu trúc gồm `RUN_PORTABLE.bat` và thư mục `LightshotGitHub` chứa EXE cùng các file runtime. Không di chuyển riêng EXE ra khỏi thư mục này.

## Cài đặt chạy nền

Trong cửa sổ **Cài đặt GitHub**, có hai tuỳ chọn:

- **Chạy ẩn dưới System Tray**: khi bật, ứng dụng khởi động ẩn và có biểu tượng ở khay hệ thống. Đóng cửa sổ chính bằng nút X sẽ ẩn ứng dụng xuống khay thay vì thoát. Nhấn phải biểu tượng để mở Lightshot, chụp vùng bằng Ctrl + Q hoặc thoát.
- **Khởi động cùng Windows**: thêm ứng dụng vào mục chạy tự động của tài khoản Windows hiện tại. Không cần quyền Administrator. Bỏ chọn và nhấn Lưu để gỡ khỏi danh sách khởi động.

Hai tuỳ chọn này độc lập: có thể khởi động cùng Windows nhưng vẫn hiện cửa sổ, hoặc chạy nền dưới khay hệ thống mà không tự khởi động cùng Windows. Nếu dùng bản portable, không di chuyển thư mục ứng dụng sau khi bật khởi động cùng Windows; nếu di chuyển, hãy tắt rồi bật lại tuỳ chọn để cập nhật đường dẫn.

## Chạy từ mã nguồn (dành cho phát triển)

1. Cài Python 3.10 trở lên trên Windows, bật Python Launcher (`py`).
2. Nhấp đúp `INSTALL_AND_RUN.bat`. Script sẽ tự tạo môi trường ảo `.venv`, cài thư viện và chạy ứng dụng.
3. Nếu có lỗi, giữ cửa sổ CMD và gửi ảnh thông báo để kiểm tra.

## Cấu hình GitHub lần đầu

Tạo Fine-grained Personal Access Token trong GitHub Settings → Developer settings → Personal access tokens. Chỉ cấp quyền cho repository đích và bật **Contents: Read and write**. Với repository mặc định, điền:

- Repository: `dkmbm11-pixel/1`
- Branch: `main`
- Thư mục lưu: `screenshots/lightshot`
- GitHub token: token vừa tạo

Nhấn **Lưu**. Token chỉ được lưu trong Credential Manager của tài khoản Windows hiện tại. Không gửi token cho người khác và không commit token vào GitHub.

## Sử dụng

1. Nhấn `Ctrl + Q` để chụp vùng màn hình.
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
- **Không nhận Ctrl + Q**: thử nút **Chụp vùng màn hình** trong cửa sổ chính; kiểm tra ứng dụng còn chạy ở khay hệ thống/cửa sổ nền không.
- **Bản portable không mở**: giải nén toàn bộ ZIP, không chỉ lấy riêng file EXE; thử chạy `LightshotGitHub\\LightshotGitHub.exe` trực tiếp để xem thông báo Windows.
- **Copy ảnh không hoạt động**: xác nhận bản portable tải đầy đủ và Windows không chặn file; ứng dụng sử dụng Windows clipboard.
