# Ảnh thẻ thiết bị trong Google Sheet (Apps Script)

## Vì sao cần bước này

Service account của bot (`eqparsing-bot@ocr-mmtb.iam.gserviceaccount.com`) có
**Drive quota = 0**. Google chặn mọi lần upload file từ loại tài khoản này:

```
HttpError 403: Service Accounts do not have storage quota.
```

Điều này đúng **kể cả khi** bạn đã share thư mục `MMTB_Labels` cho nó quyền
**Editor** — đã kiểm chứng trên tài khoản thật: tạo thư mục con thì được,
upload file thì luôn 403 (`storageQuotaExceeded`), có hay không có
`supportsAllDrives`.

Apps Script thì khác: nó chạy dưới quyền **chủ sheet (tài khoản của bạn)**,
mà tài khoản đó **có Drive quota thật**. Vì vậy script làm được việc mà bot
không làm được:

```
bot  ──PNG base64──►  Apps Script  ──upload──►  Drive của bạn (MMTB_Labels)
                            │
                            └──newCellImage().setSourceUrl(link)──►  ô H của sheet
```

> **Điểm quan trọng đã kiểm chứng:** `CellImageBuilder` **không có**
> `setImage(blob)` — chỉ có `setSourceUrl(url)`. Nghĩa là bắt buộc phải có một
> URL công khai; không thể nhét thẳng bytes PNG vào ô. Dùng `setImage()` sẽ
> báo `TypeError: ... setImage is not a function`.
>
> **Điểm quan trọng thứ hai, cũng đã kiểm chứng trên sheet thật:**
> `Range.setValue(CellImage)` **chỉ tạo được ảnh khi ô đã có định dạng
> `hyperlinkDisplayType = LINKED`**. Trên một ô trống bình thường, lệnh này
> chạy **không báo lỗi**, lưu **một ô rỗng**, và script vẫn trả `ok: true` —
> bot báo "thành công" trong khi người dùng thấy ô trống. Vì vậy bot đặt định
> dạng đó **trước** khi gọi script (`_prepare_target_cell` trong
> `bot/services/sheet_image_service.py`), và bản `.gs` cũng gọi
> `setShowHyperlink(true)` trước `setValue`. Không có bước này thì mọi lần
> nhúng ảnh vào ô trống đều thất bại trong im lặng.
>
> API Sheets v4 **không** có trường `image` trong `ExtendedValue` — gửi
> `batchUpdate` với `userEnteredValue.image` bị từ chối
> (`Unknown name "image"`). Vì vậy Apps Script là đường duy nhất, và bước đặt
> định dạng là bắt buộc.

## Cài đặt (làm 1 lần, ~5 phút)

### 1. Mở Apps Script

Trong Google Sheet `OCR_EQ_PARSER` → menu **Tiện ích mở rộng** → **Apps Script**.

### 2. Dán code

Xoá hết nội dung mặc định trong `Code.gs`, rồi dán toàn bộ nội dung file
[`label_image_endpoint.gs`](label_image_endpoint.gs) (cùng thư mục này).

### 3. Chuỗi bí mật

File `label_image_endpoint.gs` đã có sẵn một chuỗi bí mật được tạo riêng cho
triển khai này:

```javascript
var SHARED_SECRET = 'Fq0UnYZ4SVlWbWyMPHnaOb6w5LYiCQ2-CLJo5MBykZU';
```

Giữ nguyên. Nếu bạn đổi nó, phải đổi `LABEL_APPSCRIPT_SECRET` trên server cho
khớp, nếu không bot sẽ nhận `bad secret`.

### 4. Chạy thử + uỷ quyền (BẮT BUỘC — làm TRƯỚC khi deploy)

Bước hay bị bỏ qua nhất. Chưa uỷ quyền thì Google trả **403 trang HTML** cho
mọi request từ bot và script **không bao giờ được thực thi** — sửa secret
cũng không có tác dụng.

1. Trong editor, ở dropdown chọn hàm, chọn **`doGet`**
2. Bấm **Chạy**
3. Hiện **"Ứng dụng web yêu cầu bạn uỷ quyền truy cập..."** → bấm
   **Ủy quyền truy cập**
4. Chọn `truongpm@daidung.com`
5. Nếu hiện "Google chưa xác minh ứng dụng này" → **Nâng cao** →
   **Đi tới … (không an toàn)** → **Cho phép** (bình thường với script cá nhân)
6. Xem **Nhật ký thực thi / Executions**, phải có:
   ```
   {"ok":true,"message":"Apps Script image endpoint is alive",
    "spreadsheet":"OCR_EQ_PARSER","tab":"Trang tính 1","column":8}
   ```

> Nếu màn hình uỷ quyền hiện lúc đang deploy và nút **Xong** bị xám: bấm
> **Huỷ**, làm bước 4 này trước, rồi deploy lại.

### 5. Triển khai thành Web App

Bấm **Triển khai** → **Tuỳ chọn triển khai mới**:

| Trường | Chọn |
|---|---|
| Loại | **Ứng dụng web** |
| Mô tả | (tuỳ ý — ví dụ `label image v2`) |
| Thực thi dưới dạng | **Tôi** (chính bạn — chủ Sheet) |
| Người có quyền truy cập | **Bất kỳ ai** |

> ⚠️ Phải chọn **Bất kỳ ai**, *không phải* "Bất kỳ ai có Tài khoản Google" —
> bot là service account, không có Google session để đăng nhập.
>
> ⚠️ Dùng URL `/exec`, **không** dùng `/dev`.
>
> ⚠️ **Mỗi lần đổi quyền hoặc tạo phiên bản mới, URL sẽ đổi.** URL cũ trả 403
> hoặc trả code cũ. Luôn copy lại URL ở màn hình "Đã cập nhật thành công hoạt
> động triển khai" và cập nhật `LABEL_APPSCRIPT_URL`.

Bấm **Triển khai**, rồi **copy URL ứng dụng web**
(dạng `https://script.google.com/macros/s/AKfy.../exec`).

**Đối chiếu nhanh:** dán URL vào trình duyệt ẩn danh. JSON trả về phải có
**3 trường** `spreadsheet`, `tab`, `column`:

```json
{"ok":true,"message":"Apps Script image endpoint is alive",
 "spreadsheet":"OCR_EQ_PARSER","tab":"Trang tính 1","column":8}
```

Nếu chỉ có `{"ok":true,"message":"..."}` → deployment đang chạy **phiên bản
cũ**, quay lại mục *Cập nhật code sau này* bên dưới.

### 6. Cấu hình bot

**Trên Render** → service bot → **Environment**, thêm:

| Biến | Giá trị |
|---|---|
| `LABEL_APPSCRIPT_URL` | URL ở bước 5 |
| `LABEL_APPSCRIPT_SECRET` | `Fq0UnYZ4SVlWbWyMPHnaOb6w5LYiCQ2-CLJo5MBykZU` |

## Cập nhật code sau này

Sửa `.gs` xong **chưa đủ** — phải tạo phiên bản mới và deploy lại, nếu không
Google vẫn chạy code cũ. Đây là lỗi đã gặp thật (`TypeError: ... setImage is
not a function` dù editor đã có code mới).

1. Dán code mới vào editor → **Ctrl+S**
2. **Triển khai** → **Quản lý triển khai**
3. Bấm **bút chì ✏️** ở deployment đang dùng
4. Ô **Phiên bản** → chọn **"Phiên bản mới"** ← bỏ qua ô này là hỏng
5. Giữ nguyên **Thực thi dưới dạng: Tôi** và **Người có quyền truy cập: Bất kỳ ai**
6. **Triển khai** → màn hình "Đã cập nhật thành công hoạt động triển khai"
7. **Copy URL mới** (ID triển khai đổi → URL đổi) → cập nhật
   `LABEL_APPSCRIPT_URL` ở `.env` và trên Render → restart bot

> Cách chắc chắn nhất để biết đã ăn chưa: dán URL vào trình duyệt ẩn danh. Nếu
> JSON **thiếu** `spreadsheet`/`tab`/`column` thì vẫn là code cũ.

Chạy chẩn đoán để kiểm tra tự động cả 3 bước:

```powershell
.venv\Scripts\python.exe apps_script\probe_endpoint.py
```

**Ở máy local** (`.env`):

```
LABEL_APPSCRIPT_URL=https://script.google.com/macros/s/AKfy.../exec
LABEL_APPSCRIPT_SECRET=Fq0UnYZ4SVlWbWyMPHnaOb6w5LYiCQ2-CLJo5MBykZU
```

## Kiểm tra thật

```powershell
$env:LABEL_APPSCRIPT_URL="https://script.google.com/macros/s/AKfy.../exec"
$env:LABEL_APPSCRIPT_SECRET="Fq0UnYZ4SVlWbWyMPHnaOb6w5LYiCQ2-CLJo5MBykZU"
.venv\Scripts\python.exe "$env:TEMP\test_appscript.py"
```

Kết quả đúng:

```
target tab       : 'Trang tính 1'
target row       : 2 B22402359
label            : 53314 bytes
RESULT           : ok
PASS — image stored inside the sheet by Apps Script.
```

Mở Sheet → ô **H2** hiện ảnh thẻ thiết bị.

## Cấu hình thêm (tuỳ chọn)

Trong file `.gs`:

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `SPREADSHEET_ID` | `1UAwJU0QX...` | **Bắt buộc.** ID sheet, giữa `/d/` và `/edit` trên URL. Không có thì `getActiveSpreadsheet()` trả `null` trong web app. |
| `TAB_NAME` | `'Trang tính 1'` | Tab nhận ảnh. Phải khớp **chính xác** kể cả dấu cách. Đặt `''` = tab đầu tiên. |
| `IMAGE_COLUMN` | `8` | Cột nhận ảnh: 1=A, 7=G (NOTE), 8=H (QRCODE), 9=I |
| `LABEL_FOLDER_NAME` | `'MMTB_Labels'` | Thư mục Drive **của bạn** chứa ảnh. Script tự tạo nếu chưa có. |

Trên server (biến môi trường):

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `LABEL_APPSCRIPT_TIMEOUT` | `25` | Giây chờ Apps Script trước khi bỏ qua |
| `LABEL_EMBED_IN_SHEET` | `true` | `false` = tắt hoàn toàn việc chèn ảnh |

## Xử lý sự cố

| Log | Nguyên nhân | Cách sửa |
|---|---|---|
| `skipped: apps script not configured` | Thiếu `LABEL_APPSCRIPT_URL` hoặc `SECRET` | Thêm 2 biến môi trường, restart bot |
| `skipped: apps script bad secret` | `LABEL_APPSCRIPT_SECRET` ≠ `SHARED_SECRET` | Sửa cho khớp nhau |
| `skipped: apps script HTTP 403 — deployment is not public` | Script **chưa uỷ quyền** (bước 4), hoặc "Người có quyền truy cập" chưa phải **Bất kỳ ai**, hoặc URL là `/dev` | Xem mục *Sửa lỗi 403* |
| `apps script TypeError: ... setImage is not a function` | Bản `.gs` **cũ** vẫn đang chạy — `CellImageBuilder` không có `setImage` | Dán lại file `.gs` mới nhất, deploy lại |
| `cannot open spreadsheet` | `SPREADSHEET_ID` trống hoặc sai | Copy ID từ URL sheet (giữa `/d/` và `/edit`) |
| `tab not found: ...; available: ...` | `TAB_NAME` sai | Log liệt kê mọi tab — copy đúng tên (chú ý dấu cách) |
| `drive upload failed` | Script không tạo được file trong Drive | Xem **Executions** để đọc lỗi chi tiết |
| `skipped: apps script HTTP 404 — URL is wrong` | Dùng URL `/dev` hoặc deployment bị xoá | Copy lại URL `/exec` |
| `skipped: apps script <Exception>` | Mạng/timeout | Thử lại |

### Sửa lỗi 403

Đã gặp thật khi triển khai. Có **hai** nguyên nhân, phải xử lý theo thứ tự:

**a) Script chưa uỷ quyền** (nguyên nhân đã gặp) — biểu hiện: màn hình
"Ứng dụng web yêu cầu bạn uỷ quyền truy cập vào dữ liệu của bạn" với nút
**Xong** bị xám, hoặc URL trả 403 HTML.
→ Làm **bước 4** (chọn hàm `doGet` → Chạy → Ủy quyền truy cập → Cho phép).

**b) Deployment chưa public** — script đã uỷ quyền nhưng "Người có quyền
truy cập" ≠ **Bất kỳ ai**.
→ Apps Script → **Triển khai** → **Quản lý triển khai** → bút chì →
**Người có quyền truy cập** = **Bất kỳ ai** → **Triển khai** → copy URL mới.

Kiểm tra bằng trình duyệt **tab ẩn danh** (Ctrl+Shift+N) — tab đang đăng nhập
luôn qua được nên che mất lỗi. Hoặc chạy script chẩn đoán, nó tự phân loại:

```powershell
.venv\Scripts\python.exe "$env:TEMP\probe_endpoint.py"
```

Script này kiểm 3 bước liên tiếp và in PASS/FAIL cho từng bước:
1. GET `/exec` — deployment có public + đã uỷ quyền chưa
2. POST với secret — secret có khớp không (dùng `row: 0`, không ghi gì)
3. POST ảnh 1×1 pixel vào dòng 2 — rồi mở sheet xem ô H2

> Dấu hiệu phân biệt: 403 + body bắt đầu bằng `<!DOCTYPE html>` và có
> `ppConfig` → Google chặn trước khi chạy script, **chưa** tới phần kiểm tra
> secret. Vì vậy sửa secret không có tác dụng khi gặp lỗi này.


Sau khi sửa, log phải hiện:

```
[EMBED] Row 2 now shows the label image (stored by Apps Script).
```

## Ghi chú kỹ thuật

- Bot gửi `POST` với JSON: `{secret, row, code, png_base64}`.
- `requests` tự theo redirect 302 của Google; body trả về là JSON trong cả
  trường hợp thành công và lỗi.
- Ảnh khoảng 50–60 KB (PNG 300 DPI của thẻ 11×7 cm). Apps Script cho phép
  payload tới vài MB nên còn nhiều dư địa.
- Nếu Apps Script lỗi, bot **vẫn lưu dòng thành công** — chỉ ảnh bị bỏ qua và
  ghi log lý do. Việc lưu dữ liệu không bao giờ phụ thuộc vào bước này.
- Khi `LABEL_APPSCRIPT_URL` + `LABEL_APPSCRIPT_SECRET` đã đặt, Apps Script là
  **đường duy nhất được thử**: bot **không** gọi Drive, nên log không còn lỗi
  `storageQuotaExceeded` và nguyên nhân thật không bị che khuất.
- Mã trạng thái trả về được ghi kèm gợi ý sửa lỗi, ví dụ
  `skipped: apps script HTTP 403 — deployment is not public: set 'Who has access' to 'Anyone' and use the /exec URL, not /dev`.
- Ảnh được chia sẻ `ANYONE_WITH_LINK` / `VIEW` để cell image tải được. Ai có
  link đều xem được ảnh thẻ — chấp nhận được vì ảnh chỉ chứa thông tin thiết
  bị vốn đã nằm trong sheet.
- URL ảnh dùng dạng `https://drive.google.com/uc?export=view&id=<id>` — ổn
  định hơn `thumbnail?id=...` (bị giới hạn kích thước).
