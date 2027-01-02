# Nhật ký cải thiện JayFlow

## Điểm tiếp quản
- Repo 0x23null/JayFlow, nhánh `agent/desktop-latency`, nền `origin/main` 040c891 (flower5). Checkout ban đầu c927372 đã cũ. Không đưa key, log người dùng hoặc runtime vào Git.
- Mục tiêu là giảm thời gian từ yêu cầu tới thao tác đúng, giữ quyền kiểm soát của người dùng. Môi trường Linux, không có desktop Windows. Đã đọc AGENTS, PROJECT_CONTEXT, ROADMAP và ISSUE_TRIAGE.
- Đã đối chiếu mã trong MSI Freefall 0.3.1 thật. ZIP AIO chạy Python trong MSI, không chạy vendor/freefall/src. MSI và SBOM khớp SHA256SUMS. Trên máy này dùng `. /workspace/scratch/env.sh` để có Rust, MinGW và hai biến runtime AIO. Nếu chuyển máy xem tools/README-portable.md.
- Trước sửa, 28 test app qua, cargo check Windows GNU qua. MeoAI /v1/models có deepseek/deepseek-v4.1-flash-1214. Thử streaming Chat Completions bằng DeepSeekProvider của MSI với ảnh giả lập 3 nút, 3 yêu cầu tiếng Việt độc lập, không thực thi lệnh. Cả 3 trúng, 3266 token đầu vào/lượt, thời gian tới token đầu 3.721, 2.346, 2.349 s. Đây là phép đo API, không phải desktop E2E.

## Phát hiện và kế hoạch
1. Hướng dẫn cố định 5794 byte lẫn bài vẽ hoa trong mọi yêu cầu, mâu thuẫn lưới DeepSeek. Chỉ hướng dẫn đúng tác vụ, dùng lệnh chuẩn có kiểm tra. Bỏ luật chặn toolbar toàn cục. Đo lại cùng fixture.
2. UI gán Background ngay cả khi yêu cầu mở app. Tách mở cục bộ, ràng buộc app đang chạy và Drive. Hiển thị phạm vi thực lúc xin quyền.
3. Thêm preset MeoAI tách riêng key. Áp dụng mức tốc độ ở WinCapture và nhận diện thay đổi cấu hình khi dùng lại brain. Đo thời gian từng mốc. Giảm lần chụp khi di chuyển chuột, làm mới sau tác động trong Background.
4. Chạy các lệnh trong AGENTS, test gói AIO, cross-build EXE không key. Chưa xác nhận native Windows, cần smoke test thật trước khi kết luận.

## Mốc 2 — thay đổi lõi 0.2.4
- Đã tách hướng dẫn trong src/guidance.rs, bỏ ví dụ bắt buộc vẽ hoa, lệnh chờ 700 ms và hệ tọa độ tự chế. MeoAI dùng DeepSeekProvider (tên model có tiền tố deepseek/, thinking disabled, norm1000), URL cố định và kho DPAPI riêng, là mặc định cho cài mới. Không chuyển key cũ. Lệnh mở rõ ràng ưu tiên Drive và danh sách cục bộ, app riêng vẫn phải có cửa sổ đang chạy.
- Mức tốc độ nay đi tới WinCapture/WIC thật. Chậm 1440/80, cân bằng 1280/74, nhanh 1024/66. Đổi mức sẽ đổi fingerprint brain. Thêm đo thời gian từ worker, bỏ đếm log mỗi khung UI. Dừng khi khởi tạo được kiểm tra giữa các lần thăm dò.
- Đã tái hiện **14/40 test session_fake thất bại trên core cũ**. Bản cũ biến cả lỗi Guide và sai cửa sổ thành thành công, lấy tọa độ ảnh khác thay ảnh hết hạn, đồng nhất các chuỗi gõ cùng độ dài. Runtime MSI bỏ qua observed.hint. Đã trả lỗi thật cho brain, không cho note tạo input, giữ lệnh vẽ chuẩn, bỏ phê duyệt Enter/Space bằng chuỗi và khoảng bỏ qua người dùng 2,5 s. Chỉ kiểm tra lặp tọa độ khi ảnh vẫn như cũ, giữ guard của brain. Gộp chụp sau thao tác trong khoảng 50 ms, duy trì ảnh định kỳ.
- Thử lại MeoAI thật với ảnh giả 3 nút + lặp xen kẽ cả hai cấu hình. Cũ 6/6 trúng, mới 6/6 trúng. TTFT giây, cũ [3.721,2.346,2.349,2.716,1.764,2.020], mới [1.291,2.072,0.969,1.125,0.970,1.759]. Mỗi lượt 3266 → 1660 token. Dùng phần prompt và provider của MSI, ảnh JPEG giả lập 1920x1080/70 hoặc 1280x720/74 bằng PIL, LineParser đối chiếu vùng nút. Không chạy thao tác OS. Mạng/cache có thể ảnh hưởng.
- Tiếp theo kiểm tra test và cross-build lần cuối. Mã thử tạm không chứa key ở /workspace/scratch/{trial,paired}.py, không được lưu key vào file hoặc tham số.

## Tiếp quản 02/01/2027 ICT — codex/portable-stabilization
- Đã fetch và đối chiếu main tại `6ba5bf4682587c94d61c969927ef2eb287207038` (20 tệp của Cris, 0.2.4). Giữ nguyên mốc này làm gốc.
- GitHub Actions 53210612807 (Linux và Windows) và 53210612829 (native Windows smoke) đều thành công. Smoke kiểm tra chụp màn hình, focus/Unicode, từ chối ô mật khẩu, nhập nền và Esc hai lần trên fixture. Chưa build hoặc chạy EXE AIO trong các job này.
- Máy mới chạy Linux, không có runtime đã đóng gói. Tiếp theo kiểm tra MSI và SBOM 0.3.1, đóng gói lại theo tools/README-portable.md, kiểm tra khởi động Windows và phục hồi khi dừng. Không dùng key hay dịch vụ AI thật.

## Đóng gói 0.2.5
- Bản sửa tiếp theo tăng patch từ 0.2.4. Đã kiểm tra SHA256SUMS (ghim theo release), MSI và SBOM Freefall 0.3.1. Tách bằng msiextract, không chạy MSI. ZIP cục bộ `d40ab05e2a97a755a42055c84b4d99db9277c374a3cce2ae9f933520b213e91d` gồm brain, giấy phép và SBOM. ZIP cũ không có trên máy này.
- Thêm quy trình build Windows x64, từ chối biến key cá nhân, kiểm tra AIO, mở chính EXE và nạp CLI từ runtime vừa giải nén. Chưa có kết quả Windows ở mốc này.
- Đồng bộ hai job theo cùng SHA của nhánh, đặt ZIP trong workspace của job Windows để đường dẫn hợp lệ ngay khi đánh giá cấu hình.

## Luồng lần đầu, chẩn đoán và phục hồi
- Cho mở ô lệnh từ pill khi chưa có key. Chỉ lệnh chính xác trong danh sách có thể mở app cục bộ. Lỗi kiểm tra đầu vào giữ nguyên nội dung để sửa. Hiển thị riêng chế độ app riêng.
- Không ghi prompt, câu trả lời, URL, dữ liệu focus hay log thô ra tệp khi sao chép chẩn đoán. Chỉ giữ mốc đã lọc và số đo. Dừng thắng kết quả đang chờ; nếu worker ngắt kênh, không tự phát lại tác vụ dang dở.
- Linux: app và kiểm tra phục hồi mới qua. Bản trước thay đổi UI qua test AIO (gồm giải nén, tái dùng, phục hồi), core lib/session_fake/spec qua. Đã sửa tham chiếu workspace chưa hợp lệ ở cấu hình workflow đầu tiên. Cho job đang build chạy đến hết để giữ bằng chứng Windows.

## Khởi động và bố cục
- Actions 53212582782 build Windows MSVC và test AIO thành công nhưng EXE thoát mã 1 trước khi thấy cửa sổ. Chưa rõ nguyên nhân ở lần này. Giữ Glow mặc định, thử DX12 nếu khởi tạo OpenGL báo lỗi. Thêm chẩn đoán theo loại lỗi đồ họa trên máy ảo, không xuất stderr thô.
- Renderer Linux cũ kiểm tra cứng số dòng log và sai kích cỡ. Đã tái hiện chữ chồng nút Dừng và Cài đặt, rút gọn nhãn và chuyển trạng thái dài xuống thẻ. Kiểm tra lại ảnh dựng egui ở 400/470/760 px. Chưa phải kiểm tra UI Windows.

## Kiểm tra tích hợp Windows ngoại tuyến
- Thêm test chỉ chạy trên Windows VM dùng một lần. Dùng Guide thật, brain AIO và mock LM Studio chỉ tại 127.0.0.1, kiểm tra hình đã đến trong RAM rồi bỏ, không ghi ảnh hay nội dung. Dừng ở bước xin quyền, gửi lại có nhớ quyền và chạy lại với cùng phạm vi. Thử DPAPI bằng dữ liệu giả. Chưa đo model thật.
- Linux cargo check --locked --target x86_64-pc-windows-msvc --features aio và kiểm tra với --tests đều qua. Đợi chạy native, không dùng cross-check làm bằng chứng chạy.

## Dừng trước khi có khung hình
- Trước đây hook chỉ hoạt động sau khi brain sẵn sàng, worker không đọc sự kiện khi đợi câu trả lời. Bản vá nhỏ vendor Windows dùng InputArbiter hiện có để báo KillAll ngay trên hook, vẫn chuyển nguyên sự kiện cho core. Không đổi quy tắc takeover, phân biệt phím của agent và phím người dùng hay giao thức. Test native kiểm tra cờ trước khi drain. Kiểm tra lại thời hạn khi nhận quyết định.
- Có thể hủy lúc chờ khóa hoặc đang giải nén. Linux AIO đã kiểm tra hủy sau vài mục trong ZIP, dọn staging, cài lại, dùng lại và phục hồi. Cross-check MSVC với --tests qua. Chờ xác minh native.

## Gói phát hành và kiểm tra lệnh cục bộ
- Dựng lại ZIP lần hai, cmp trùng khớp, 2.543 tệp runtime khớp MSI. ZIP của runner Ubuntu có cùng digest. Cập nhật hướng dẫn tiếng Việt, phiên bản và lệnh tái tạo từ đầu. Linux fmt, test, check và core lib/session_fake/spec qua. Windows smoke 53213547342 qua gồm kiểm tra Esc trước khi drain.
- Mở rộng smoke của EXE trên VM GitHub trống: đo phím tắt, kiểm tra đúng HWND có focus rồi gửi “open notepad”, chỉ xác nhận khi có cửa sổ Notepad mới. Chưa kết luận trước khi workflow chạy.

## Bằng chứng khởi động và phụ thuộc trước giải nén
- Run 53213343880 tại 8b26935, Windows Server 2025 x64: xác nhận OpenGL không khả dụng, DX12 hoạt động. Thấy cửa sổ sau 719 ms, runtime sẵn sàng sau 3479 ms, CLI nạp được. DPAPI dữ liệu giả qua. Guide qua loopback, dừng ở consent trước khi chụp, lượt nhớ quyền và dùng lại mất 275/114 ms. Đây là hai lượt có reply lập trình sẵn, không phải latency model.
- Kiểm tra EXE tải về: SHA khớp, PE GUI x64, ZIP nhúng đúng từng byte. Bản thử còn import VCRUNTIME140.dll trước khi có thể giải nén. Chuyển launcher sang CRT tĩnh, giữ nguyên DLL riêng của Python. Chưa phát bản thử đó.

## Phản hồi khi lỗi và kiểm tra phím tắt
- Windows Server 2025, 53213922682 (b28a480): EXE mở được, phím tắt mở rộng pill và thấy cửa sổ Notepad mới 128 ms sau Enter. Mốc 1118 ms của phím tắt gồm cả chi phí SendWait, nên tách thời gian gọi và quan sát 5 lần đổi trạng thái. 53214209035 (Linux và Windows) và 53214209024 (native) qua trên d5a73ac.
- App riêng kiểm tra đúng tiến trình trước khi chuẩn bị AI. Nếu không tìm được, không đổi sang Drive, không đưa tên cửa sổ khác vào thông báo. Cho sửa lệnh sau lỗi hoặc Dừng, không tự chạy lại. Lệnh local báo đã gửi yêu cầu tới Windows, không khẳng định kết quả AI. Tránh trả focus khi lệnh không hợp lệ. Test demo không cần cài runtime vào hồ sơ thật.
- Linux test, AIO và MSVC cross-check với test qua trước cập nhật preview. Đã xem thẻ phục hồi ở 400 px. Xác minh cuối bằng workflow riêng cùng SHA với bản phát, ghi kết quả và mã băm trong PR #87.

## Kiểm tra UX từ pill 02/01/2027 ICT — codex/pill-acceptance
- Giữ nguyên PR #87 và EXE 0.2.5 từ f41a9ba, artifact 18431497253 (SHA-256 9f591a8db332fa63745df846bb509ed9561fb12a560a789778d3c39622b9f8e9). Tạo nhánh riêng để đo từ bên ngoài, không build lại nếu ứng dụng không đổi.
- Windows runner không có cách cấp key MeoAI riêng trong một phiên tương tác. Dùng endpoint mô phỏng trên loopback, chỉ dữ liệu giả. Mục tiêu: một lệnh mở Notepad và gõ, đọc lại độc lập, dừng lượt riêng rồi thử lại. Không dùng kết quả này để đánh giá trí tuệ model.
- Thêm phép đo ngoài ứng dụng trên VM Windows sạch. Kiểm tra hash EXE, runtime, gửi lệnh qua Ctrl+Shift+Space, chỉ cấp quyền một lần, dùng WM_GETTEXT kiểm tra ô Edit trước/sau. Giữ phản hồi ở lượt Dừng để kiểm tra hủy, sau đó dùng cùng tiến trình để thử lại. Chưa có kết quả ở checkpoint này.
- 53218196810: bộ đo bắt HWND tạm lúc 81 ms, mất cửa sổ này khi khởi tạo đồ họa. Đợi cửa sổ hiện và tìm lại HWND đúng PID sau khi runtime sẵn sàng. Chưa kết luận lỗi ứng dụng.
- 53218315848, EXE 0.2.5: Enter → Notepad trống 133 ms → xin quyền 771 ms → WM_GETTEXT khớp jf9bb39319 ở 2204 ms → thẻ kết quả 2277 ms. Lượt sau vẫn ở hộp xin quyền khi con trỏ nằm sẵn tại chỗ cũ. Bổ sung chuyển động chuột trong cửa sổ trước khi bấm và quan sát đóng hộp thoại. Không thay đổi ứng dụng.

### Kết quả UX 0.2.5 trên Windows Server 2025, 06:47 ICT
- [Run 53218441144, job 164803168437](https://github.com/0x23null/JayFlow/actions/runs/53218441144/job/164803168437) qua tại b01bffeffbbb91f2c7e847c532c0d04b182a6e17. EXE gốc f41a9ba36eb3967287b3c703628652b135fafe2a đúng hash. Cửa sổ hiện sau 344 ms, runtime đã xác minh sau 1706 ms. Cùng PID 1304, Ctrl+Shift+Space → pill có focus 11 ms cả ba lượt. Mỗi lượt bấm Chỉ lần này một lần, không cần bấm lại.
- Lệnh `open notepad and type jff3910108`. Sau Enter thấy Notepad trống sau 163 ms, hộp quyền sau 854 ms, WM_GETTEXT trả đúng toàn bộ chuỗi sau 2313 ms (587 ms kể từ cấp quyền), thẻ kết quả sau 2396 ms. Đọc trực tiếp Edit trước khi endpoint gửi done.
- Lượt riêng mở Notepad trống sau 92 ms. Giữ phản hồi đầu ở loopback, bấm Dừng. Thẻ kết quả sau 52 ms từ nhả chuột, chẩn đoán stopped=true actions=0 khi vẫn giữ phản hồi. Kết nối đóng, không có chữ sau khi thả phản hồi. Không thử ngắt giữa lúc đang gõ.
- Lệnh mới `open notepad and type jf74402f02`, không khởi động lại. Sau Enter thấy Notepad trống và hộp quyền ở 90 ms, đúng chuỗi ở 1457 ms (482 ms sau cấp quyền), thẻ ở 1570 ms. Kiểm tra lại cả ba ô Edit đều đúng, ứng dụng thoát sạch.
- Một lần đo ở 96 DPI trên VM. Thời gian từ Enter gồm chờ và bấm cấp quyền theo kịch bản (~0,88 s). Endpoint chỉ trả lệnh định sẵn, không đánh giá MeoAI, TTFT thật hay khả năng lập kế hoạch. Không có cơ chế cấp key chỉ trong phiên trên runner. Không thấy lỗi ứng dụng cần sửa trong phạm vi này. Giữ nguyên EXE, PR #87 và main.

## 02/01/2027 ICT — codex/navigation-recovery
- Bắt đầu từ 2b99fb3, kế thừa EXE f41a9ba (kiểm lại SHA-256 9f591a8db332fa63745df846bb509ed9561fb12a560a789778d3c39622b9f8e9). Giữ nguyên PR #87 và main 6ba5bf4.
- MeoAI thực trên máy người dùng: Paint dừng sau hai thao tác (35731 ms), YouTube bốn thao tác rồi bị từ chối (20285 ms). Chưa đủ log để kết luận lỗi mạng hoặc phím Enter. Kiểm tra đường duyệt, focus, thời gian và kết quả thực trên desktop trước khi phát bản mới.
- Xác định phạm vi kiểm tra trên runner Windows: cần Paint có cửa sổ thực và trình duyệt HTTPS để đo kết quả hai lệnh. Chạy bước kiểm tra môi trường trước khi chọn phương pháp đọc lại.
- 53308545264: Windows Server 2025 có Paint cổ điển, MSPaintView và HTTPS mặc định Edge. 0.2.6: chỉ lệnh mở YouTube khớp trọn vẹn mới gửi URL hằng qua ShellExecuteW. Lệnh mở Paint rồi vẽ ưu tiên Paint có sẵn hoặc mở mspaint.exe, phần vẽ vẫn do AI sau khi cấp quyền. Dùng cấu hình chi tiết cho vẽ. Kiểm tra chéo MSVC với AIO qua.
- Đối chiếu https://meoai.top/docs và /v1/models: model Flash 1214 nhận ảnh, có reasoning, SSE và cache tự động. Không thấy cam kết chuyển tiếp mức effort cho model này. https://api-docs.deepseek.com/guides/thinking_mode mô tả low/high/max khi bật thinking trên dịch vụ gốc. DeepSeekProvider của MSI đã gửi thinking disabled và stream=true trong 0.2.5. Giữ nguyên adapter, không hạ chất lượng hay thử cờ chưa tài liệu hóa.
- Kiểm tra MSI 0.3.1: server/dispatch.py yêu cầu 60 s, JayFlow giới hạn 30 s. safety/gate.py có thể hỏi Return khi thiếu focus hay field có thể gửi. UIA Windows báo field/document, không tự suy diễn ô Search. Phím Enter qua xác minh lại ngay trước khi gõ, kể cả sau Duyệt. Hộp duyệt trước đây có thể chiếm focus và làm hỏng lệnh. Không thể suy ra chính xác lệnh bị chặn từ log 0.2.5.
- Thay đổi 0.2.6: WS_EX_NOACTIVATE khi duyệt Drive và so lại HWND/PID/thời gian tạo tiến trình trước khi trả lời. Cùng một hạn chót cho UI và worker. Giữ nguyên quyền, theo dõi takeover, chặn trường bảo mật và Stop. Vendor protocol đọc clock.report có sẵn (bỏ qua bản không tương thích), core/session không hành động theo số đo, core/runner chỉ xuất các mốc số và nhóm từ chối cố định. Không ghi lệnh, tên cửa sổ hay ID vào chẩn đoán.
- Kiểm tra Linux, protocol, core và session_fake qua sau khi dùng lại đồng hồ của vòng lặp để tránh làm thay đổi thời điểm refresh. Đã gỡ bước thăm dò VM khỏi bản phát. Chờ gói Windows để kiểm tra giao diện thực.
- Nhánh codex/navigation-desktop đo ngoài gói phát. Lặp lại yêu cầu duyệt Return trên 0.2.5 bằng Notepad trắng có chuỗi giả, đọc focus và ký tự xuống dòng thực tế. Chỉ cho phép phím xuống dòng đã lập trình với đúng ô thử nghiệm trên VM sạch.
- 53309303411 xác nhận lỗi gói 0.2.5: sau bấm Duyệt, focus ở pill, ô Edit không nhận Return. Chỉ dùng ký tự giả. Bản 0.2.6 từ 8d9dedce015c4bde0eb3ffeea31eb3e039fe3d11, run 53309165253, SHA-256 49e1625092fd071cc3a653dc7e1bf98801a9197e734615a8b1eb21f55f0c5b3e. Tách từng ca Paint, Edge, duyệt và Dừng/thử lại trên VM sạch. Endpoint cục bộ chỉ gửi nét kéo hoặc nội dung thử, không cấp key.
- 53309704196: 6 cạnh nhà đủ 19/19 điểm mỗi cạnh, Enter vào Notepad sau duyệt đã xuống dòng. Dừng 156 ms trong lúc giữ phản hồi, thử lại đúng nội dung. Không đọc được nút chẩn đoán sau hai ca thành công, Edge mở nhưng chưa xác nhận được tab YouTube. Tìm hàng nút theo pixel vùng giao diện nghỉ và quan sát đúng cửa sổ Edge, không xuất ảnh hay tên cửa sổ bất kỳ.
- 53309883331: Paint đủ 114/114 mẫu sau repaint, thẻ kết quả 3420 ms từ Enter. Duyệt Return 858 ms, giữ focus, đọc lại đúng xuống dòng. Dừng 31 ms, phục hồi đọc đúng 1501 ms. Ca Edge chưa qua, cửa sổ đầu không có tiêu đề tab và không nhận lệnh sao chép địa chỉ. Thử trình duyệt mặc định đã khởi động ở about:blank trên VM sạch, không đưa URL vào lệnh chuẩn bị.
- 53310032760, Edge mở sẵn tab trắng: từ Enter đến cửa sổ 95 ms, tiêu đề YouTube 462 ms, đọc lại đúng https://www.youtube.com/ sau 774 ms. Không gọi model. Chạy lại các ca cùng SHA, bổ sung VM không có tiến trình Edge, chỉ đặt chính sách ẩn màn hình hướng dẫn lần đầu trong hồ sơ thử nghiệm. Không đặt policy trong ứng dụng.

### Đối chứng 0.2.6 từ EXE đã kiểm SHA-256 (21:24 ICT)
- [Cả 5 ca](https://github.com/0x23null/JayFlow/actions/runs/53310162838) qua tại a8440705f232468e17f4b35ce404ecbe6db7fd9d trên Windows Server 2025 96 DPI. Không sửa EXE của PR #88 sau build 53309165253. CI 53309165190 và native smoke 53309165191 qua.
- “Hãy mở paint và vẽ 1 gì đó”: Paint cổ điển hiện sau 868 ms, xin quyền 889 ms, nét đầu 2575 ms (803 ms sau cấp quyền), thẻ kết quả 3478 ms. Mẫu thử trả 6 drag vẽ ngôi nhà trên vùng trắng, 114/114 điểm trúng trước done và sau repaint. Brain sẵn sàng 737 ms, chụp 246 ms, gửi tác vụ 2110 ms, xác nhận thao tác đầu 428 ms sau gửi.
- “mở youtube”: kiểm tiêu đề và địa chỉ HTTPS đúng sau 815 ms (Edge mở sẵn), 1920 ms (chưa chạy Edge, ẩn onboarding bằng chính sách VM). Không gọi AI. Không tự xử lý onboarding của người dùng.
- Duyệt 839 ms trong 940 ms dispatch, header loopback 7 ms. Notepad giữ focus, WM_GETTEXT có CRLF sau Duyệt khác với 0.2.5. Dừng khi giữ phản hồi 51 ms, không có thao tác, phục hồi cùng PID gõ đúng sau 1453 ms. Thời gian đơn lẻ gồm chờ bấm quyền theo kịch bản.
- Xác minh PE GUI x64, ZIP nhúng đúng byte, không cần CRT động. Không có kênh cấp key một phiên cho Windows hosted runner. Chưa đo chất lượng MeoAI thật, Windows 11 Paint hay DPI khác. Không gộp nhánh.
- Theo yêu cầu giao từng tệp, bổ sung workflow phân phối riêng, tải đúng artifact 18470572229 của 8d9dedc, đối chiếu hash cố định trước khi tải lên hai tệp không nén. Kiểm tra lại trên runner độc lập. Không checkout, không biên dịch, không tạo GitHub Release.
- [53310976623](https://github.com/0x23null/JayFlow/actions/runs/53310976623) tải lên EXE 18471615213 và SHA 18470672448 bằng upload-artifact v7 archive=false. Job độc lập 165097953129 tải cả hai không giải nén và xác minh EXE dài 50.384.384 byte, SHA-256 49e1625092fd071cc3a653dc7e1bf98801a9197e734615a8b1eb21f55f0c5b3e đúng bản đã thử.
