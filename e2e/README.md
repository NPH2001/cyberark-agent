# Kiểm thử E2E và benchmark giao diện CyberArk

Chuỗi được dựng trên `127.0.0.1`, chỉ có fake và tài khoản thử:

```
Chromium → ITSM frontend (vite preview của bản build production, :14173)
        → ITSM BFF (/api/security, :18080) → CyberArk Agent (:18000)
        → Fake PVWA (:18100) + Fake ITSupport (:18200)
```

`stack.py` tạo API key, batch/reason admin key, token và mật khẩu ngẫu nhiên cho mỗi lần chạy. Agent chạy với `ENVIRONMENT=simulation`, nên từ chối mọi host ngoài allowlist của simulator. AI Review tắt, nên không gọi AI Gateway. Agent được nạp qua `e2e/agent_app.py`: vẫn là `app.main:app`, chỉ thay bộ phân loại lý do bằng bản giả đọc kịch bản từ `classifier.json` trong workdir (`stack.script_classifier(...)`). Không có file thì trả `disabled`, giống khi tắt AI. BFF dùng `create_app()` thật nhưng không chạy scheduler, MCP hay SDP. `fake_cyberark_e2e.py` bổ sung các điều khiển chỉ dành cho test dưới `/sim/e2e/*`: seed request, đổi request ngoài luồng, trì hoãn Confirm.

## Chuẩn bị

```bash
python -m venv /tmp/root-venv && /tmp/root-venv/bin/pip install -r requirements-dev.txt playwright
python -m venv /tmp/itsm-venv && /tmp/itsm-venv/bin/pip install <dependencies trong ../itsm-agent/backend/pyproject.toml>
(cd ../itsm-agent/frontend && npm ci)
```

Biến môi trường:

| Biến | Ý nghĩa |
|---|---|
| `E2E_ROOT_PYTHON` | Python có dependency của repo này (mặc định: interpreter đang chạy) |
| `E2E_ITSM_PYTHON` | Python có dependency của ITSM backend |
| `ITSM_AGENT_REPO` | Checkout `itsm-agent` (mặc định `../itsm-agent`) |
| `E2E_CHROMIUM` | Đường dẫn Chromium/headless-shell khi bản Playwright cần chưa được cài |
| `PLAYWRIGHT_NODEJS_PATH` | Node.js hệ thống khi Node đi kèm Playwright không chạy được (ví dụ thiếu `libatomic`) |
| `E2E_SKIP_BUILD=1` | Dùng `frontend/dist` đã build sẵn |
| `E2E_BFF_TIMEOUT` | Số giây BFF chờ agent, mặc định 5 (ca timeout dựa vào giá trị này) |

## Chạy

```bash
python -m pytest e2e -p no:cacheprovider          # 23 kịch bản
python e2e/stack.py                               # chỉ dựng stack để thử bằng tay
python e2e/bench.py --baseline-dist <frontend cũ đã build> --runs 30 --out bench.json
```

Tài khoản thử (mật khẩu in trong `E2E_PASSWORD` của stack): `e2e_viewer`, `e2e_operator`, `e2e_operator2`, `e2e_admin` (scope security), `e2e_noscope` (chỉ có scope itsm).

Mỗi kịch bản E2E so sánh ba nguồn: nội dung hiển thị trên giao diện, `confirm_count` của fake PVWA, và các sự kiện trong audit log của agent.
