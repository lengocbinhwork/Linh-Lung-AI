import os

try:
    from google import genai
except ImportError:
    genai = None

from config import ALL_GEMINI_KEYS, FALLBACK_MODELS, MODEL_ID


def mask_key(k: str) -> str:
    k = (k or "").strip()
    if len(k) <= 10:
        return "***"
    return f"{k[:6]}...{k[-4:]}"


def main():
    if genai is None:
        print("Thiếu thư viện google-genai. Hãy cài đặt trước khi kiểm tra key.")
        return

    keys = [k.strip() for k in (ALL_GEMINI_KEYS or []) if isinstance(k, str) and k.strip()]
    if not keys:
        print("Không tìm thấy key nào trong ALL_GEMINI_KEYS (hãy kiểm tra file .env).")
        return

    model_to_test = os.getenv("TEST_MODEL_ID", MODEL_ID or "gemini-3.5-flash-lite").strip()
    print(f"Đang kiểm tra {len(keys)} key với model: {model_to_test} (fallback: {', '.join(FALLBACK_MODELS)})\n")

    ok_count = 0
    for idx, key in enumerate(keys, start=1):
        masked = mask_key(key)
        try:
            client = genai.Client(api_key=key)
            resp = client.models.generate_content(
                model=model_to_test,
                contents="Trả lời đúng 1 từ: OK",
            )
            out = (getattr(resp, "text", None) or "").strip()
            print(f"[{idx:02d}/{len(keys):02d}] {masked} -> OK ({out[:30] or 'có phản hồi'})")
            ok_count += 1
        except Exception as e:
            err_msg = " ".join(str(e).splitlines())[:160]
            print(f"[{idx:02d}/{len(keys):02d}] {masked} -> LỖI: {err_msg}")

    print(f"\nTổng kết: {ok_count}/{len(keys)} key hoạt động.")


if __name__ == "__main__":
    main()
