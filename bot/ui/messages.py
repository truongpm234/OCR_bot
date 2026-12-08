"""User-facing Vietnamese guide sections and message templates."""

from bot.constants import NO_CODE_PLACEHOLDER


#: One section per topic, so the guide is a tap away instead of one huge wall
#: of text that no one reads on a phone. ``detail`` is rendered on demand.
GUIDE_SECTIONS: dict = {
    "OCR": (
        "📷 Đọc & lưu thiết bị",
        "<b>📷 Đọc 1 hình</b> — gửi ảnh nhãn máy → chọn engine OCR → kiểm tra "
        "kết quả → xác nhận. Bot lưu vào Google Sheets và gửi kèm <b>thẻ in</b> "
        "+ <b>mã QR</b>.\n\n"
        "Trạng thái mặc định là <b>Đang hoạt động</b>. Cần đổi thì bấm "
        "<b>✏️ Sai, sửa lại</b> rồi chọn <b>⚡ Trạng thái</b>.\n\n"
        "<b>📚 Đọc nhiều hình</b> — gom nhiều ảnh rồi đọc một lượt.\n\n"
        "Trong bước kiểm tra bạn có thể bấm <b>📋 Chọn field khác để sửa</b> để "
        "nhảy thẳng tới đúng trường cần sửa, không phải đi qua hết các trường.\n"
        "Đổi ý giữa chừng? Bấm <b>↩️ Quay lại danh sách</b> — bot về menu trường, "
        "<b>không lưu</b> và không ghi gì vào trường đang mở.\n\n"
        "<b>Ghi chú (cột NOTE)</b> có 3 nút chọn nhanh:\n"
        "• ⛔ Không mã\n• ⏸️ Dừng chờ kế hoạch\n• 🔁 Kiểm tra lại\n"
        "hoặc bấm <b>📝 Nhập ghi chú khác</b> để tự viết."
    ),
    "ADD": (
        "✍️ Thêm máy mới (không cần quét)",
        "<code>/n</code> — thêm <b>một máy</b> bằng tay, không cần chụp ảnh nhãn.\n\n"
        "Bot hỏi lần lượt từng trường: Tên thiết bị → Mã MMTB → Model → "
        "Xưởng → Vị trí → Trạng thái.\n"
        "• Gửi <code>-</code> để bỏ qua một trường.\n"
        "• Bấm <b>📋 Chọn field khác để sửa</b> để nhảy thẳng tới trường cần nhập, "
        "không phải đi qua hết.\n"
        "• Đổi ý? Bấm <b>↩️ Quay lại danh sách</b> — về menu trường, không lưu "
        "trường đang mở.\n\n"
        "💡 <b>Mẫu máy</b>: ở bước Tên thiết bị, bot hiện sẵn các mẫu đã khai "
        "trong tab <b>Danh sách các mẫu máy</b>. Bấm một mẫu là điền luôn tên "
        "và model — xem mục <b>📋 Danh sách mẫu máy</b>.\n\n"
        "🚫 <b>Không có thông tin</b>: OCR đọc sai một trường (hoặc đọc ra thứ "
        "không có trên tem)? Bấm nút này để <b>để trống</b> trường đó — ô trong "
        "Sheets sẽ trống và bạn điền tay sau. Riêng <b>Mã MMTB</b> thì nút có "
        f"tên <b>⛔ Máy không có tem</b> và bot lưu là "
        f"<code>{NO_CODE_PLACEHOLDER}</code> (ô trống ở cột mã khó phân biệt "
        "với dòng nhập dở). Nút này có ở <b>mọi bước</b>, kể cả menu chọn "
        "trường — không cần đi hết các bước mới sửa được mã sai.\n\n"
        f"💡 Máy <b>chưa có tem</b>? Bấm <b>⛔ Máy không có tem</b> — bot lưu "
        f"là <code>{NO_CODE_PLACEHOLDER}</code>. Nhiều máy cùng chưa có mã vẫn "
        f"lưu được (không bị coi là trùng). Khi tìm lại tem, dùng "
        f"<code>/sua</code> để điền mã thật.\n\n"
        "Lưu xong có thể chạy <code>/n</code> tiếp để nhập máy kế tiếp."
    ),
    "SUA": (
        "✏️ Sửa một thiết bị đã có",
        "<code>/sua &lt;Mã MMTB&gt;</code> — mở đúng dòng trong Sheets và sửa "
        "tại chỗ.\n"
        "Ví dụ: <code>/sua B22401844</code>\n\n"
        "<code>/f &lt;Mã MMTB&gt;</code> — lệnh cũ, chức năng y hệt.\n\n"
        "Bot chỉ ghi <b>đúng những cột bạn đã sửa</b>, nên sửa <i>Vị trí</i> "
        "không làm thay đổi <i>TÊN MMTB</i>, và sửa trường khác không xoá ghi chú.\n\n"
        "Mẹo: quét mã QR trên máy rồi bấm <b>✏️ Sửa thiết bị này</b> cũng mở "
        "được luồng này."
    ),
    "LIST": (
        "📋 Xem danh sách thiết bị",
        "<code>/list</code> — tổng quan số lượng theo từng xưởng.\n"
        "<code>/list &lt;xưởng&gt;</code> — chi tiết máy của một xưởng.\n"
        "Ví dụ: <code>/list AH2</code>\n\n"
        "Danh sách hiện <b>tên máy, mã MMTB, vị trí và trạng thái</b>. Xưởng "
        "nhiều máy sẽ được chia trang, bấm ‹ › để xem tiếp.\n\n"
        "Chọn xưởng bằng nút bên dưới cũng được — bot tự dò các xưởng đang có "
        "trong Sheets, không cần gõ tay."
    ),
    "THE": (
        "🖨️ In thẻ & mã QR",
        "<code>/the &lt;Mã MMTB&gt;</code> — in lại thẻ cho một máy.\n"
        "<code>/qr &lt;Mã MMTB&gt;</code> — lệnh cũ, chức năng y hệt.\n\n"
        "Thẻ gồm 6 trường + ngày kiểm tra + QR <b>3×3 cm</b>. In ở khổ "
        "<b>100%</b> (300 DPI) thì mã QR mới quét được.\n\n"
        "📷 Dòng 1 của QR chứa toàn bộ thông tin máy → quét bằng camera "
        "thường là thấy ngay, <b>không cần mạng</b>.\n"
        "🔗 Dòng 2 là link mở bot để tra cứu dữ liệu <b>mới nhất</b> trên Sheets.\n\n"
        "<b>🔄 Tạo lại QR sau khi sửa dữ liệu</b>\n"
        "<code>/qrrefresh</code> — bot hỏi phạm vi trước: <b>tất cả dòng</b> "
        "hoặc <b>một máy</b> theo mã MMTB.\n"
        "<code>/qrrefresh &lt;Mã MMTB&gt;</code> — tạo lại ngay cho một máy, "
        "không cần hỏi.\n\n"
        "Mã QR chứa sẵn thông tin máy, nên khi bạn sửa dữ liệu — bằng bot "
        "hoặc sửa tay trực tiếp trong Google Sheets — mã QR cũ sẽ <b>sai</b>. "
        "Chạy <code>/qrrefresh</code> để bot đọc lại dòng đó và ghi <b>ảnh thẻ "
        "thiết bị</b> mới vào cột <b>QRCODE</b>. Bot chỉ ghi những dòng thật sự "
        "thay đổi."
    ),
    "CFG": (
        "⚙️ Cấu hình xưởng & vị trí",
        "<code>/x</code> — màn hình chọn <b>Xưởng / Tổ / Vị trí</b> mặc định.\n"
        "<code>/l &lt;vị_trí&gt;</code> — đổi nhanh vị trí cột.\n"
        "Ví dụ: <code>/l B6-7</code>\n\n"
        "Cấu hình này được điền sẵn mỗi khi OCR, đỡ phải nhập lại nhiều lần.\n\n"
        "<code>/start</code> — xem lại cấu hình hiện tại\n"
        "<code>/cancel</code> — huỷ thao tác đang dở"
    ),
    "TEMPLATE": (
        "📋 Danh sách mẫu máy",
        "Khi thêm máy bằng <code>/n</code>, bot hiện sẵn các <b>mẫu máy</b> để "
        "bấm chọn thay vì gõ lại tên dài trên điện thoại.\n\n"
        "<b>Cách khai báo mẫu</b>\n"
        "Mở tab <b>Danh sách các mẫu máy</b> trong Google Sheets:\n"
        "• Cột <code>A</code> — TÊN MÁY\n"
        "• Cột <code>B</code> — MODEL\n"
        "• Cột <code>C</code> — XƯỞNG\n"
        "Dòng 1 là tiêu đề, dữ liệu từ dòng 2. Tối đa <b>10 mẫu</b>.\n\n"
        "<b>Bấm một mẫu thì bot điền gì?</b>\n"
        "• Tên máy — luôn điền\n"
        "• Model — điền nếu ô đó đang trống\n"
        "• Mã MMTB, Xưởng, Vị trí — <b>không</b> điền, vì mỗi máy một khác\n\n"
        "<code>/top10</code> — xem danh sách mẫu đang dùng\n"
        "<code>/top10 reload</code> — nạp lại sau khi sửa tab\n\n"
        "<i>Bot giữ danh sách trong bộ nhớ nên hiện rất nhanh. Sửa tab xong "
        "nhớ chạy <code>/top10 reload</code>, không cần khởi động lại bot.</i>"
    ),
}
