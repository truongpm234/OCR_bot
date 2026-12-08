/**
 * Google Apps Script — nhận ảnh PNG từ bot và chèn vào ô trong tab chính.
 *
 * Vì sao cần script này
 * --------------------
 * Service account của bot có Drive quota = 0, nên KHÔNG thể upload file lên
 * Drive (kể cả vào thư mục được share quyền Editor). Nhưng Apps Script chạy
 * dưới quyền CHỦ SHEET (tài khoản của bạn), mà tài khoản đó có quota thật.
 *
 * Luồng xử lý:
 *   1. bot gửi PNG dạng base64 tới web app này,
 *   2. script upload PNG lên Drive của bạn (thư mục LABEL_FOLDER_NAME),
 *   3. script lấy link công khai và gắn vào ô bằng newCellImage().setSourceUrl().
 *
 * Lưu ý: CellImageBuilder KHÔNG có setImage(blob) — chỉ có setSourceUrl(url),
 * nên bắt buộc phải qua một URL, không thể nhét bytes thẳng vào ô.
 *
 * Cách triển khai (làm 1 lần)
 * --------------------------
 * 1. Mở Google Sheet → menu **Tiện ích mở rộng** → **Apps Script**.
 * 2. Xoá nội dung mặc định, dán toàn bộ file này vào, bấm Ctrl+S.
 * 3. Chạy hàm `doGet` MỘT LẦN để cấp quyền:
 *      - chọn hàm `doGet` ở dropdown → **Chạy**
 *      - hiện "Ứng dụng web yêu cầu bạn uỷ quyền..." → **Ủy quyền truy cập**
 *      - nếu hiện "Google chưa xác minh" → **Nâng cao** → **Đi tới ...** → Cho phép
 *    Chưa làm bước này thì Google trả 403 (trang HTML) cho mọi request từ bot
 *    và script không bao giờ được thực thi.
 * 4. Bấm **Triển khai** → **Tuỳ chọn triển khai mới**:
 *      - Loại: **Ứng dụng web**
 *      - Thực thi dưới dạng: **Tôi** (chính bạn)
 *      - Người có quyền truy cập: **Bất kỳ ai**
 * 5. Copy **URL ứng dụng web**, rồi trên Render thêm biến môi trường:
 *      - `LABEL_APPSCRIPT_URL` = URL vừa copy
 *      - `LABEL_APPSCRIPT_SECRET` = đúng chuỗi `SHARED_SECRET` ở dưới
 *
 * `SPREADSHEET_ID`, `TAB_NAME` và `IMAGE_COLUMN` nằm ngay đầu file, sửa trực
 * tiếp ở đó nếu cần.
 *
 * Kiểm tra: mở URL đó bằng trình duyệt (tab ẩn danh), phải thấy
 *   {"ok":true,"message":"...","spreadsheet":"OCR_EQ_PARSER",
 *    "tab":"Trang tính 1","column":8}
 * Nếu chỉ thấy {"ok":true,"message":"..."} thì deployment đang chạy bản CŨ.
 */

// ─── Cấu hình ──────────────────────────────────────────────────────────────
//: Chuỗi bí mật. Phải trùng với LABEL_APPSCRIPT_SECRET trên server.
//: Giá trị dưới đây đã được tạo sẵn cho triển khai này — giữ nguyên, hoặc đổi
//: thì phải đổi cả biến môi trường trên Render cho khớp.
var SHARED_SECRET = 'Fq0UnYZ4SVlWbWyMPHnaOb6w5LYiCQ2-CLJo5MBykZU';

//: ID của spreadsheet OCR_EQ_PARSER (chuỗi giữa /d/ và /edit trên URL).
//: BẮT BUỘC phải có: khi chạy dạng web app, không có spreadsheet nào đang
//: "active" nên getActiveSpreadsheet() trả null. openById() là cách duy nhất
//: lấy được file. Đổi sheet thì đổi ID ở đây.
var SPREADSHEET_ID = '1UAwJU0QX2cKnGniSVZs8hfcGW8TNcItk54ElRdPGCDI';

//: Tên tab nhận ảnh. Tab chính của sheet OCR_EQ_PARSER tên đúng như dưới đây
//: (có dấu cách). Đặt '' để dùng tab đầu tiên — chỉ nên dùng khi sheet chắc
//: chắn có một tab duy nhất, vì getSheets()[0] có thể trỏ nhầm tab phụ.
var TAB_NAME = 'Trang tính 1';

//: Cột nhận ảnh (1 = A ... 7 = G/NOTE, 8 = H/QRCODE). Mặc định H.
var IMAGE_COLUMN = 8;

//: Thư mục Drive trên tài khoản của bạn để chứa ảnh thẻ. Script tự tạo nếu
//: chưa có. Ảnh được chia sẻ "bất kỳ ai có link" để cell image tải được.
var LABEL_FOLDER_NAME = 'MMTB_Labels';

// ─── Xử lý POST từ bot ─────────────────────────────────────────────────────
function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return _json({ ok: false, error: 'no body' });
    }

    var body = JSON.parse(e.postData.contents);

    if (String(body.secret || '') !== String(SHARED_SECRET)) {
      return _json({ ok: false, error: 'bad secret' });
    }

    var row = parseInt(body.row, 10);
    if (!row || row < 1) {
      return _json({ ok: false, error: 'bad row' });
    }

    var b64 = String(body.png_base64 || '');
    if (!b64) {
      return _json({ ok: false, error: 'no image' });
    }

    var ss = _open_spreadsheet();
    if (!ss) {
      return _json({
        ok: false,
        error: 'cannot open spreadsheet: set SPREADSHEET_ID at the top of this script'
      });
    }

    var sheet = TAB_NAME ? ss.getSheetByName(TAB_NAME) : ss.getSheets()[0];

    if (!sheet) {
      // In tên các tab hiện có để thấy ngay lệch tên (dấu cách, chữ hoa...).
      var names = ss.getSheets().map(function (s) { return "'" + s.getName() + "'"; });
      return _json({
        ok: false,
        error: 'tab not found: ' + TAB_NAME + '; available: ' + names.join(', ')
      });
    }

    // Log để lại dấu vết trong Apps Script → Executions khi cần đối chiếu.
    console.log('Writing image to tab "%s" row %s column %s',
                sheet.getName(), row, IMAGE_COLUMN);

    var blob = Utilities.newBlob(
      Utilities.base64Decode(b64),
      'image/png',
      'the_' + (body.code || row) + '.png'
    );

    // CellImageBuilder CHI co setSourceUrl(url) -- khong co setImage(blob).
    // Vi vay phai co mot URL doc duoc cong khai. Script chay duoi quyen chu
    // sheet (co Drive quota that), nen no tu upload roi lay link.
    var file = _upload_to_drive(blob, body.code || String(row));
    if (!file) {
      return _json({ ok: false, error: 'drive upload failed; see Apps Script logs' });
    }

    var image = SpreadsheetApp.newCellImage()
      .setSourceUrl(file.url)
      .setAltTextDescription('The thiet bi ' + (body.code || ''))
      .build();

    var range = sheet.getRange(row, IMAGE_COLUMN);

    // QUAN TRONG: setValue(image) chi tao duoc CellImage khi o da co dinh dang
    // hyperlinkDisplayType = LINKED. Tren mot o trong, setValue(image) chay
    // khong loi nhung luu lai mot o rong -- script van tra ok:true, bot bao
    // "thanh cong", va nguoi dung thay o trong. Dat dinh dang truoc la buoc
    // bat buoc, khong phai to diem.
    range.setFontColor(null);
    range.setShowHyperlink(false);
    range.setShowHyperlink(true);

    range.setValue(image);
    range.setVerticalAlignment('middle');

    // Doc lai o ngay sau khi ghi de bao cao trang thai that, thay vi tin vao
    // viec setValue khong nem loi.
    var after = range.getValue();
    var hasImage = !!(after && typeof after === 'object' && after.getContentUrl);

    return _json({
      ok: true,
      row: row,
      column: IMAGE_COLUMN,
      file_id: file.id,
      url: file.url,
      cell_has_image: hasImage
    });

  } catch (err) {
    return _json({ ok: false, error: String(err) });
  }
}

// ─── Drive ─────────────────────────────────────────────────────────────────
/**
 * Upload PNG len Drive (thu muc LABEL_FOLDER_NAME) va tra {id, url}.
 *
 * Tra ve null neu that bai. Anh duoc chia se "anyone with the link" de moi
 * nguoi mo sheet deu thay, vi =IMAGE / cell image tai anh qua URL.
 */
function _upload_to_drive(blob, code) {
  try {
    var folder = _get_or_create_folder(LABEL_FOLDER_NAME);
    var file = folder.createFile(blob);
    file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);

    console.log('Uploaded %s (id=%s)', file.getName(), file.getId());

    // Dung endpoint "uc?export=view" -- day la dang URL on dinh nhat cho
    // cell image; "thumbnail" bi gioi han kich thuoc.
    return {
      id: file.getId(),
      url: 'https://drive.google.com/uc?export=view&id=' + file.getId()
    };
  } catch (err) {
    console.log('Drive upload failed: %s', err);
    return null;
  }
}

/** Tim thu muc theo ten, tao moi neu chua co. */
function _get_or_create_folder(name) {
  var it = DriveApp.getFoldersByName(name);
  if (it.hasNext()) {
    return it.next();
  }
  return DriveApp.createFolder(name);
}


// ─── Mở spreadsheet ────────────────────────────────────────────────────────
/**
 * Trả về Spreadsheet, hoặc null nếu không mở được.
 *
 * Vì sao không dùng getActiveSpreadsheet(): tài liệu Google ghi rõ các hàm
 * "active" KHÔNG khả dụng khi script chạy dạng web app — không có file nào
 * đang mở, nên hàm này trả null và mọi lệnh sau đó ném TypeError.
 * openById() định danh file tường minh nên chạy đúng trong mọi ngữ cảnh.
 */
function _open_spreadsheet() {
  if (SPREADSHEET_ID) {
    try {
      return SpreadsheetApp.openById(SPREADSHEET_ID);
    } catch (err) {
      console.log('openById failed: %s', err);
      return null;
    }
  }
  // Dự phòng cho script gắn trực tiếp vào sheet (bound script).
  try {
    return SpreadsheetApp.getActiveSpreadsheet();
  } catch (err) {
    return null;
  }
}

// ─── Kiểm tra nhanh bằng trình duyệt (GET) ─────────────────────────────────
function doGet() {
  var ss = _open_spreadsheet();
  if (!ss) {
    return _json({
      ok: false,
      error: 'cannot open spreadsheet: set SPREADSHEET_ID at the top of this script',
      spreadsheet_id: SPREADSHEET_ID || '(empty)'
    });
  }

  var sheet = TAB_NAME ? ss.getSheetByName(TAB_NAME) : ss.getSheets()[0];
  if (!sheet) {
    var names = ss.getSheets().map(function (s) { return "'" + s.getName() + "'"; });
    return _json({
      ok: false,
      error: 'tab not found: ' + TAB_NAME + '; available: ' + names.join(', ')
    });
  }

  // Trả kèm tab đích để đối chiếu ngay trên trình duyệt, không cần đọc log.
  return _json({
    ok: true,
    message: 'Apps Script image endpoint is alive',
    spreadsheet: ss.getName(),
    tab: sheet.getName(),
    column: IMAGE_COLUMN
  });
}

function _json(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
