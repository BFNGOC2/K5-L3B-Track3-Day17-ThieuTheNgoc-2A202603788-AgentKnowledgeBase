# Báo cáo Lab Day 17 — Agent Knowledge Base

**Họ tên:** Thiều Thế Ngọc · **MSSV:** 2A202603788 · **Provider / model:** Ollama, `qwen3:4b` cho cả hai tầng.

## 0. Đọc repo (mục 0.1)

1. Sáu hệ thống dùng cùng 25 câu và cùng model sinh. Năm hệ thống có truy hồi dùng chung prompt sinh, còn `closed_book` dùng prompt riêng vì không có ngữ cảnh. Chi phí chấm được tách khỏi chi phí trả lời. Bộ đếm token của mỗi worker nằm trong biến theo luồng; `llm.imap` cộng vào bộ đếm của luồng gọi dưới khóa.
2. Metadata có `url`, `title`, `section`, `prev`, `next`, `links`, `symbols`; khi đọc, mã lấy thêm `slug` từ tên file. Agent dùng `links` và `next` khi theo liên kết. Graph dùng `next`, `links`, `section`, `symbols` để tạo cạnh. `prev` được lưu nhưng không trực tiếp tạo cạnh riêng.
3. Có 13 câu `single_hop`, 4 `multi_hop`, 3 `cross_component`, 2 `aggregation`, 2 `unanswerable`, 1 `conflict`. Giả thuyết ban đầu là flat hay thiếu nguồn ở câu nhiều bước, liên thành phần hoặc mâu thuẫn.

## 1. Khám phá corpus

| Section | Số trang |
|---|---|
| about / basics / best-practices / examples | 5 / 8 / 7 / 13 |
| features / graph-nexus / installing / integrations / site | 12 / 3 / 10 / 6 / 1 |
| timeline-js / timeline-react | 24 / 21 |

Thân Markdown dài nhất là `graph-nexus-timeline-js-api` (41.246 ký tự), ngắn nhất là `examples-teammessages` (105). So shingle 5 từ giữa các section với Jaccard ≥ 0,5 cho 16 ánh xạ trang gần trùng. Các symbol xuất hiện trên nhiều trang nhất là `Chart.load` (12), `Chart.layout` (10) và `Chart.foreground` (8).

Các bản JS và React có thể chiếm nhiều chỗ trong top-k cho cùng một chủ đề. Một câu hỏi có nhiều vế hoặc nguồn mâu thuẫn cần đủ trang, nên chỉ tìm được một đoạn đúng chủ đề có thể vẫn thiếu bằng chứng.

## 2. Chunking, BM25, flat RAG

| Câu hỏi | Số gold page | `fixed` tìm được | `heading` tìm được |
|---|---|---|---|
| q01 | 1 | 1 | 1 |
| q04 | 2 | 2 | 2 |
| q09 | 2 | 1 | 1 |
| q11 | 3 | 2 | 3 |
| q18 | 2 | 1 | 1 |
| q23 | 3 | 3 | 3 |

Trên 23 câu có gold page, cả hai cách đều tìm được ít nhất một trang đúng cho 23/23 câu. `fixed` tìm đủ gold trên 19/23 câu (30/34 lượt gold), còn `heading` tìm đủ trên 20/23 câu (31/34). Chênh lệch nằm ở q11. Breadcrumb đưa tên trang và tên mục vào mỗi đoạn để BM25 nhận ra chủ đề kể cả khi thân đoạn không nhắc lại tên. Tokenizer giữ nguyên symbol và tách `camelCase` để hỗ trợ cả câu hỏi dùng tên hàm lẫn câu hỏi dùng cụm từ tự nhiên.

## 3. Agentic loop

| Câu | Số bước | Chuỗi hành động | Dừng vì |
|---|---|---|---|
| q01 | 1 | `answer` | Judge thấy đủ nguồn cho `GraphNexus.webGLSupport()`. |
| Liệt kê liên kết đi ra từ trang PDF Export (câu thử riêng, yêu cầu gọi công cụ) | 2 | `follow_links(graph-nexus-features-pdf-export)` → `answer` | Bổ sung mục `#links`, trả về API Index, Cross-Origin Images, Chart Export và trang Next. |
| q24 | 2 | `search` → `search` lặp | Lượt đầu thêm một chunk, lượt sau lặp truy vấn nên vòng lặp dừng; generator từ chối đúng. |

Trên 25 câu benchmark, agentic dùng 51 lời gọi so với 25 của flat, trung bình thêm 1,04 lời gọi và khoảng 615 token mỗi câu. Agent không tự chọn `follow_links` trên tập benchmark; ví dụ có liên kết ở trên là một phép thử riêng của cùng model và cùng mã.

## 4. Compiled wiki

- Wiki ghi: `CONFLICT: PDF export requires no dependency [graph-nexus-features-pdf-export] vs PDF export requires PDFKit for PDF generation [graph-nexus-integrations-third-party-libraries]`. Đối chiếu mục Dependencies của PDF Export: trình ghi PDF tích hợp sẵn. Mục Runtime dependencies của Platforms and Dependencies liệt kê PDFKit và tùy chọn SVG-to-PDFKit. Trong ba cảnh báo wiki, dòng về kích thước SVG và hỗ trợ trình duyệt là dương tính giả vì hai phát biểu không loại trừ nhau và được trích từ cùng một trang.
- Index wiki: 22 bài từ 110 trang, 132 lời gọi, 165.314 token vào và 35.334 token ra.

## 5. Knowledge graph

| Loại node / quan hệ | Số lượng | Lớp |
|---|---|---|
| Page / Section / Symbol / Object | 110 / 11 / 266 / 11 | deterministic |
| IN_SECTION / NEXT / LINKS_TO / MENTIONS / MEMBER_OF | 110 / 95 / 347 / 434 / 256 | deterministic |
| RELATED / MENTIONED_IN | 428 / 848 | derived |
| Value / Feature / Option / Method / Library / Component / Event / Mode | 133 / 118 / 99 / 69 / 57 / 29 / 16 / 10 | LLM, ngoài các symbol được dùng lại |
| REQUIRES / PART_OF / CONFIGURED_BY / DEFAULT_IS | 334 / 153 / 140 / 124 | LLM |
| INCOMPATIBLE_WITH / REPLACED_BY / ALTERNATIVE_TO / IGNORES | 44 / 28 / 23 / 16 | LLM |

- Có 929 node và 3.380 cạnh, gồm 1.242 cạnh deterministic, 862 cạnh LLM và 1.276 cạnh derived. Trong 1.209 ứng viên đọc được, loại 65 do ontology (5,4%) và 282 do evidence (23,3%). Bốn trang vẫn lỗi định dạng sau lượt thử lại, nên không có ứng viên để tính vào mẫu số. Index graph ghi 114 lời gọi, 144.890 token vào và 88.783 token ra.
- Ba triple hữu ích là `map mode –REQUIRES→ Leaflet` (Platforms and Dependencies), `PDF export –REQUIRES→ PDFKit` (cùng trang, là một phía của mâu thuẫn) và `PDF export –ALTERNATIVE_TO→ SVG export` (PDF Export, khi cần hỗ trợ Unicode đầy đủ).
- Triple sai lọt qua: `Nexus –REQUIRES→ HTML5 Canvas` từ Architecture. Canvas là một phương thức render được hỗ trợ. `REQUIRES` thuộc ontology, và bộ lọc từ vựng chấp nhận câu trích dù quan hệ suy ra sai. Cần kiểm ngữ nghĩa của quan hệ để nhận ra lỗi này.

## 6. GraphRAG

- Với graph đầy đủ, q11 có 143 node và 373 cạnh. Cả subgraph và top-6 chunk flat đều có đủ PDF Export, Security và Platforms and Dependencies. Flat còn lấy Architecture, trang Graph Nexus và Chart Export. Graph đưa thêm các đoạn về export của Timeline JS/React vào ngữ cảnh.
- Bỏ hub cut-off tăng lên 374 node và 870 cạnh, vẫn giữ 3/3 gold page. Trên graph chưa có lớp LLM, bỏ cùng giới hạn tăng từ 22 lên 122 node và đưa Map Mode vào nhóm passage. Giới hạn hub giúp giảm số node cần duyệt mà vẫn giữ đủ nguồn gold ở phép đo này.
- Cả hai cấu hình đều sinh câu từ chối ở q11, mặc dù ngữ cảnh chứa trích dẫn trình ghi PDF tích hợp sẵn và trích dẫn PDFKit. Hạ số node duyệt giúp giảm nhiễu cấu trúc, nhưng chưa cải thiện câu trả lời ở ví dụ này.

## 7. Benchmark

Điểm dưới đây do judge tự động chấm, trên 150 lượt đã hoàn tất.

| system | accuracy | gold-page recall | latency (s) | LLM calls | tokens in / out | cost / q (USD) | errors |
|---|---|---|---|---|---|---|---|
| closed_book | 46% | 0% | 1.46 | 1.0 | 69 / 53 | 0.0000 | 0 |
| flat | 88% | 93% | 1.63 | 1.0 | 1023 / 43 | 0.0000 | 0 |
| agentic | 84% | 92% | 2.82 | 2.0 | 1608 / 73 | 0.0000 | 0 |
| wiki | 80% | 94% | 2.29 | 1.0 | 2184 / 30 | 0.0000 | 0 |
| graph | 88% | 78% | 2.77 | 1.0 | 2573 / 29 | 0.0000 | 0 |
| hybrid | 92% | 98% | 2.71 | 1.0 | 2901 / 31 | 0.0000 | 0 |

1. **Theo loại câu.** Flat và agentic dẫn nhóm single hop (13/13 theo judge). Graph và hybrid dẫn multi hop (4/4 so với flat 3/4); ở q17, hai hệ thống ghép được trạng thái beta với chính sách triển khai và rủi ro nâng cấp. Hybrid dẫn aggregation (2/2 so với 1/2), nhưng câu q07 được chấm quá cao. Cả sáu hòa ở cross component (2/3) và đều sai q14. Ở conflict, flat/wiki/graph/hybrid được 1 ở q11, nhưng kiểm tra tay cho thấy điểm đó sai. Ở unanswerable, năm hệ thống có ngữ cảnh đạt 2/2; closed book đạt 1/2.
2. **Recall và độ đúng.** Q14 là ví dụ cả năm hệ thống có truy hồi đạt recall 100% nhưng đều từ chối, dù tham chiếu nói thay đổi Timeline 2.0 áp dụng giống nhau và trang React trỏ sang migration guide JS. Q17 cũng có recall 100% ở flat và graph, nhưng chỉ graph đưa ra đủ các ý. Nhãn trang đúng không đo được đoạn bằng chứng đã được chọn hay cách generator dùng nó.
3. **Hòa vốn.** Dùng tổng token làm đơn vị so sánh, số câu hòa vốn là token index chia cho số token tiết kiệm mỗi câu so với flat. Flat dùng khoảng 1.066 token/câu; wiki dùng 2.214, graph dùng 2.602 và hybrid dùng 2.932. Chênh lệch tiết kiệm đều âm, nên không có điểm hòa vốn theo token trong lượt chạy này. Wiki và graph lần lượt tốn thêm 200.648 và 233.673 token khi build.
4. **Rà tay 5 câu, đồng ý 3/5.** Q01 flat (tay/judge 1/1) gọi đúng API WebGL. Q07 hybrid (0,5/1) đúng PageRank và eigencentrality nhưng thiếu betweenness. Q11 graph (0/1) chỉ từ chối dù cần nêu hai nguồn mâu thuẫn. Q17 graph (1/1) đủ beta, được triển khai và rủi ro thay đổi. Q24 flat (1/1) từ chối đúng vì tài liệu không nêu giá. Judge có thể ưu tiên cách diễn đạt quen thuộc của cùng model hoặc câu trả lời dài. Quan sát cụ thể ở đây là judge diễn giải sự im lặng hoặc một câu thiếu ý như đã trả lời đủ. Mẫu 5 câu chọn để kiểm tra cả trường hợp đúng lẫn đáng ngờ, nên 3/5 không phải ước lượng tỷ lệ đồng ý trên toàn bộ 150 lượt.
5. **Bootstrap ghép cặp.** Lấy mẫu lại 25 ID có hoàn lại 1.000 lần (seed 42), giữ điểm các hệ thống của cùng câu trong một cặp. So với flat, chênh lệch accuracy theo điểm judge và CI 95% lần lượt là hybrid +4 điểm % [−8, +20], graph 0 [−12, +12], wiki −8 [−20, 0] và agentic −4 [−12, 0]. Tất cả khoảng chứa 0, nên chưa đủ bằng chứng xác định chênh lệch ổn định.

Giới hạn: 25 câu, có nhóm chỉ 1–2 câu, mỗi câu chạy một lần. Cùng model `qwen3:4b` thực hiện sinh, điều phối, lập chỉ mục và chấm. Ollama chạy trên máy nên chi phí API ghi 0 USD. Phân tích hòa vốn dùng token và không tính giá điện, phần cứng hoặc công vận hành.

## 8. Khuyến nghị

Với bộ tài liệu SDK tương tự, tôi sẽ khởi đầu bằng flat RAG theo heading vì đạt 88% theo judge, có latency trung bình 1,63 giây và ít token nhất trong các hệ thống có truy hồi. Tôi sẽ thử hybrid cho các câu nhiều bước như q17 nếu nhu cầu đó đủ lớn để trả thêm chi phí lập chỉ mục và ngữ cảnh. Tôi sẽ dùng wiki làm công cụ kiểm tra tài liệu, vì nó phát hiện được mâu thuẫn PDFKit nhưng vẫn cần người xác nhận các cảnh báo. Trước khi triển khai rộng, tôi sẽ tăng số câu kiểm thử và dùng người chấm hoặc một judge độc lập để kiểm lại các trường hợp từ chối và trả lời thiếu ý.
