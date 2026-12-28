import base64
import os
from pathlib import Path

import ollama
import streamlit as st

st.set_page_config(page_title="Akbar", page_icon="📊")


@st.cache_data
def _background_image_url() -> str:
    image_path = Path(__file__).parent / "src" / "assets" / "images" / "xts_bg.jpeg"
    encoded_image = base64.b64encode(image_path.read_bytes()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded_image}"

@st.cache_data
def _icon_urls() -> tuple[str, ...]:
    icons_dir = Path(__file__).parent / "src" / "assets" / "icons"
    icon_urls = []
    for icon_path in sorted(icons_dir.glob("*.xml")):
        svg = icon_path.read_text(encoding="utf-8").replace("currentColor", "#00a2ff")
        encoded_icon = base64.b64encode(svg.encode("utf-8")).decode("ascii")
        icon_urls.append(f"data:image/svg+xml;base64,{encoded_icon}")
    return tuple(icon_urls)

st.html(
    f"""
    <style>
        [data-testid="stAppViewContainer"] {{
            background-image: linear-gradient(rgba(8, 17, 31, 0.68), rgba(8, 17, 31, 0.68)),
                url('{_background_image_url()}');
            background-size: cover;
            background-position: center;
            background-attachment: fixed;
        }}

        [data-testid="stHeader"] {{
            background: rgba(0, 0, 0, 0);
        }}

        [data-testid="stAppViewContainer"] .main .block-container {{
            background: rgba(255, 255, 255, 0.92);
            border-radius: 18px;
            padding: 2rem 2.5rem;
            margin-top: 2rem;
            margin-bottom: 2rem;
        }}

        .custom-progress {{
            align-items: center;
            background: rgba(8, 17, 31, 0.08);
            border: 1px solid rgba(8, 17, 31, 0.16);
            border-radius: 999px;
            color: #08111f;
            display: flex;
            gap: 0.65rem;
            margin: 0.75rem 0 1rem;
            padding: 0.65rem 1rem;
        }}

        .custom-progress__icon {{
            animation: custom-progress-pulse 1s ease-in-out infinite;
            background: center / contain no-repeat url('{_icon_urls()[0]}');
            display: inline-flex;
            height: 1.35rem;
            width: 1.35rem;
        }}

        [data-testid="stStatusWidget"],
        [data-testid="stDecoration"] {{
            display: none !important;
        }}

        .custom-header-icon {{
            animation: header-icon-cycle 2.5s steps(1, end) infinite;
            background: center / contain no-repeat url('{_icon_urls()[0]}');
            filter: drop-shadow(0 0 5px rgba(0, 162, 255, 0.85));
            height: 1.35rem;
            position: fixed;
            right: 8.5rem;
            top: 0.75rem;
            width: 1.35rem;
            z-index: 1000001;
        }}

        @keyframes header-icon-cycle {{
            0%, 19% {{ background-image: url('{_icon_urls()[0]}'); }}
            20%, 39% {{ background-image: url('{_icon_urls()[1]}'); }}
            40%, 59% {{ background-image: url('{_icon_urls()[2]}'); }}
            60%, 79% {{ background-image: url('{_icon_urls()[3]}'); }}
            80%, 100% {{ background-image: url('{_icon_urls()[4]}'); }}
        }}

        @keyframes custom-progress-pulse {{
            50% {{ opacity: 0.35; transform: scale(0.8) rotate(45deg); }}
        }}
    </style>
    """
)

st.title("AdmoTron ")
st.caption("AI Analitic Agent & Procedural Document")

question = st.text_area(
    "Ajukan pertanyaan :",
    value="Jelaskan bagaimana Anda cara menghitung Deviasi.",
)

if st.button("Kirim", type="primary"):
    if not question.strip():
        st.warning("Masukkan pertanyaan terlebih dahulu.")
    else:
        ollama_host = os.getenv("OLLAMA_HOST", "http://localhost:11434")
        client = ollama.Client(host=ollama_host)

        progress = st.empty()
        progress.html(
            f"""
            <div class="custom-progress" role="status" aria-live="polite">
                <span class="custom-progress__icon" aria-hidden="true"></span>
                <span>Memproses dengan Ollama...</span>
            </div>
            <div class="custom-header-icon" aria-hidden="true"></div>
            """
        )
        try:
            # Reserve the answer area first so it stays above the thinking details.
            answer_text = st.empty()
            with st.status(":shimmer[Berpikir...]", expanded=True) as thinking_status:
                thinking_text = st.empty()
                thinking = ""
                answer = ""
                thinking_closed = False

                response_stream = client.chat(
                    model="qwen3:1.7b",
                    messages=[{"role": "user", "content": question}],
                    think=True,
                    stream=True,
                )

                for chunk in response_stream:
                    message = chunk.get("message", {})
                    thinking += message.get("thinking", "") or ""
                    new_answer = message.get("content", "") or ""
                    answer += new_answer

                    if thinking:
                        thinking_text.markdown(thinking)
                    if new_answer:
                        if not thinking_closed:
                            thinking_status.update(
                                label="Penalaran selesai",
                                state="complete",
                                expanded=False,
                            )
                            thinking_closed = True
                        answer_text.markdown(answer)

                if not thinking_closed:
                    thinking_status.update(
                        label="Penalaran selesai",
                        state="complete",
                        expanded=False,
                    )
            progress.empty()
        except Exception as error:
            progress.empty()
            st.error(
                "Tidak dapat terhubung ke Ollama. Pastikan Ollama sedang berjalan "
                f"di {ollama_host}. Detail: {error}"
            )
