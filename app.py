# ============================================================
# NEXORA AI — Single-file Render app
# Features: Gemini chat, Hindi/English/Bengali, image/PDF/audio
# understanding, browser chat history, new chat, model selector,
# voice recording input, image generation (if API access is enabled).
# ============================================================

import os
import html
import uuid
import mimetypes
import tempfile
from copy import deepcopy
from pathlib import Path

import gradio as gr
from google import genai
from google.genai import types


# -------------------- CONFIG --------------------

APP_NAME = "NEXORA AI"
API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()
IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "imagen-4.0-generate-001").strip()

client = genai.Client(api_key=API_KEY) if API_KEY else None

SYSTEM_PROMPT = """
You are NEXORA AI, a helpful multilingual AI assistant.
- Understand and respond in Hindi, English, and Bengali.
- Reply in the same language as the user unless they ask for another language.
- Be accurate, clear, friendly, and reasonably concise.
- Never invent facts. If unsure, say so.
- Use the uploaded image, PDF, or audio when provided.
- For coding requests, provide complete, safe, well-explained code.
- Do not claim that an action was completed unless it actually was.
"""

MODEL_CHOICES = [
    ("Gemini 3.8 Flash — Recommended", "gemini-3.8-flash"),
    ("Gemini 4 Hydrogen — Preview", "gemini-4-hydrogen"),
]


# -------------------- HELPERS --------------------

def safe_text(value):
    return str(value or "").strip()


def get_mime_type(path):
    mime, _ = mimetypes.guess_type(str(path))
    return mime or "application/octet-stream"


def make_contents(history, latest_message, attachment_path=None, audio_path=None):
    """Build Gemini contents from prior text turns and the current user turn."""
    contents = []

    for item in (history or [])[-16:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant") or not isinstance(content, str):
            continue
        contents.append(
            types.Content(
                role="user" if role == "user" else "model",
                parts=[types.Part.from_text(text=content)]
            )
        )

    current_parts = []
    if latest_message:
        current_parts.append(types.Part.from_text(text=latest_message))
    elif attachment_path or audio_path:
        current_parts.append(types.Part.from_text(text="Please inspect the attached file and help me understand it."))

    for path in (attachment_path, audio_path):
        if not path:
            continue
        path = str(path)
        if not os.path.isfile(path):
            continue
        size = os.path.getsize(path)
        if size > 20 * 1024 * 1024:
            raise ValueError("File 20 MB से बड़ा है। कृपया छोटी फाइल अपलोड करें।")
        mime = get_mime_type(path)
        allowed = (
            mime.startswith("image/")
            or mime == "application/pdf"
            or mime.startswith("audio/")
        )
        if not allowed:
            raise ValueError("केवल Image, PDF या Audio फाइल सपोर्ट होती है।")
        with open(path, "rb") as file_handle:
            data = file_handle.read()
        current_parts.append(types.Part.from_bytes(data=data, mime_type=mime))

    contents.append(types.Content(role="user", parts=current_parts))
    return contents


def save_session(history, sessions, active_id):
    sessions = deepcopy(sessions or [])
    if not active_id:
        active_id = str(uuid.uuid4())
        sessions.append({
            "id": active_id,
            "title": "New chat",
            "messages": []
        })

    for session in sessions:
        if session.get("id") == active_id:
            session["messages"] = deepcopy(history or [])
            first_user = next(
                (m.get("content", "") for m in (history or [])
                 if m.get("role") == "user" and isinstance(m.get("content"), str)),
                ""
            )
            if first_user:
                session["title"] = first_user[:38] + ("…" if len(first_user) > 38 else "")
            break
    return sessions, active_id


def history_choices(sessions):
    return [
        (session.get("title") or "Chat", session.get("id"))
        for session in (sessions or [])
    ]


# -------------------- CHAT --------------------

def respond(message, history, model, attachment, audio, sessions, active_id):
    message = safe_text(message)
    history = deepcopy(history or [])
    sessions = deepcopy(sessions or [])

    if not message and not attachment and not audio:
        yield history, "", None, None, sessions, gr.update(), active_id
        return

    if not client:
        answer = (
            "⚠️ Gemini API key सेट नहीं है। Render → Environment में "
            "GEMINI_API_KEY जोड़ें, फिर Redeploy करें।"
        )
        history.extend([
            {"role": "user", "content": message or "Uploaded a file"},
            {"role": "assistant", "content": answer}
        ])
        sessions, active_id = save_session(history, sessions, active_id)
        yield history, "", None, None, sessions, gr.update(
            choices=history_choices(sessions), value=active_id
        ), active_id
        return

    display_user = message or "फ़ाइल के बारे में बताइए"
    if attachment:
        display_user += f"\n\n📎 Attachment: {Path(str(attachment)).name}"
    if audio:
        display_user += f"\n\n🎙️ Audio: {Path(str(audio)).name}"

    history.append({"role": "user", "content": display_user})
    sessions, active_id = save_session(history, sessions, active_id)

    yield history, "", None, None, sessions, gr.update(
        choices=history_choices(sessions), value=active_id
    ), active_id

    try:
        # Rebuild context from text-only messages; current attachment is added separately.
        prior_history = history[:-1]
        contents = make_contents(
            prior_history,
            message,
            attachment_path=attachment,
            audio_path=audio
        )

        answer = ""
        try:
            stream = client.models.generate_content_stream(
                model=model or DEFAULT_MODEL,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    temperature=0.65,
                    max_output_tokens=4096
                )
            )
            for chunk in stream:
                chunk_text = getattr(chunk, "text", None)
                if chunk_text:
                    answer += chunk_text
                    live_history = history + [{"role": "assistant", "content": answer + " ▌"}]
                    yield live_history, "", None, None, sessions, gr.update(
                        choices=history_choices(sessions), value=active_id
                    ), active_id
        except Exception:
            if not answer:
                response = client.models.generate_content(
                    model=model or DEFAULT_MODEL,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=SYSTEM_PROMPT,
                        temperature=0.65,
                        max_output_tokens=4096
                    )
                )
                answer = safe_text(getattr(response, "text", ""))

        if not answer:
            answer = "मुझे इस बार उत्तर नहीं मिला। कृपया दोबारा कोशिश करें।"

    except Exception as exc:
        # Show a readable message without exposing secrets or server internals.
        error_text = str(exc)
        if "API_KEY" in error_text or "api key" in error_text.lower():
            answer = "⚠️ Gemini API key सही नहीं है। Render Environment में key जाँचें।"
        elif "not found" in error_text.lower() or "404" in error_text:
            answer = "⚠️ चुना गया Gemini model उपलब्ध नहीं है। Model selector में दूसरा model चुनें।"
        else:
            answer = f"⚠️ अभी जवाब नहीं मिल पाया। कृपया कुछ देर बाद फिर कोशिश करें।\n\nDetails: {html.escape(error_text[:350])}"

    history.append({"role": "assistant", "content": answer})
    sessions, active_id = save_session(history, sessions, active_id)
    yield history, "", None, None, sessions, gr.update(
        choices=history_choices(sessions), value=active_id
    ), active_id


def start_new_chat(history, sessions, active_id):
    if active_id or history:
        sessions, active_id = save_session(history or [], sessions or [], active_id)
    else:
        sessions = deepcopy(sessions or [])
    new_id = str(uuid.uuid4())
    sessions.append({"id": new_id, "title": "New chat", "messages": []})
    return [], sessions, new_id, gr.update(
        choices=history_choices(sessions), value=new_id
    ), "", None, None


def load_chat(chat_id, sessions):
    for session in (sessions or []):
        if session.get("id") == chat_id:
            return deepcopy(session.get("messages", [])), chat_id
    return [], chat_id


# -------------------- IMAGE GENERATION --------------------

def generate_image(prompt):
    prompt = safe_text(prompt)
    if not prompt:
        return None, "पहले इमेज का विवरण लिखें।"
    if not client:
        return None, "Render Environment में GEMINI_API_KEY सेट करें।"

    try:
        result = client.models.generate_images(
            model=IMAGE_MODEL,
            prompt=prompt,
            config=types.GenerateImagesConfig(
                number_of_images=1,
                output_mime_type="image/png"
            )
        )
        if not getattr(result, "generated_images", None):
            return None, "इमेज नहीं बनी। कृपया दूसरा prompt आज़माएँ।"

        image_obj = result.generated_images[0].image
        temp_path = os.path.join(tempfile.gettempdir(), f"nexora_{uuid.uuid4().hex}.png")

        image_bytes = getattr(image_obj, "image_bytes", None)
        if image_bytes:
            with open(temp_path, "wb") as output:
                output.write(image_bytes)
        elif hasattr(image_obj, "save"):
            image_obj.save(temp_path)
        else:
            return None, "Image API ने ऐसा format लौटाया जिसे सेव नहीं किया जा सका।"

        return temp_path, "इमेज तैयार है।"
    except Exception as exc:
        message = str(exc).lower()
        if "allowlist" in message or "permission" in message or "403" in message:
            return None, (
                "Image generation आपके Gemini API project में enabled नहीं है "
                "या access की अनुमति नहीं है। फिलहाल Text Chat और File Understanding इस्तेमाल करें।"
            )
        return None, "इमेज नहीं बन पाई। API access और model availability जाँचें।"


# -------------------- UI --------------------

CSS = """
.gradio-container {max-width: 1250px !important; margin: auto !important;}
#app-title {text-align:center; margin-bottom:0;}
#app-subtitle {text-align:center; opacity:.72; margin-top:0;}
#chatbot {border-radius:16px;}
#composer-row {align-items:end;}
#send-btn {min-width:100px;}
#new-chat-btn {width:100%;}
.small-note {font-size:12px; opacity:.7; text-align:center;}
"""

with gr.Blocks(title=APP_NAME) as demo:
    sessions_state = gr.State([])
    active_chat_state = gr.State(None)

    gr.Markdown("# ✨ NEXORA AI", elem_id="app-title")
    gr.Markdown("आपका multilingual AI assistant — हिंदी • English • বাংলা", elem_id="app-subtitle")

    with gr.Row():
        with gr.Column(scale=1, min_width=220):
            new_chat_btn = gr.Button("＋ New Chat", variant="primary", elem_id="new-chat-btn")
            history_select = gr.Dropdown(
                label="Chat History",
                choices=[],
                value=None,
                interactive=True,
                allow_custom_value=False
            )
            gr.Markdown(
                "### Features\n"
                "- 💬 AI Chat\n"
                "- 🌐 Hindi, English, Bengali\n"
                "- 🖼️ Image understanding\n"
                "- 📄 PDF understanding\n"
                "- 🎙️ Audio input\n"
                "- 🎨 Image generation\n"
                "- 📋 Session chat history\n"
            )
            gr.Markdown(
                "<div class='small-note'>Chats are kept in this browser session. "
                "They may reset when the server restarts.</div>"
            )

        with gr.Column(scale=4, min_width=320):
            model_select = gr.Dropdown(
                label="AI Model",
                choices=MODEL_CHOICES,
                value=DEFAULT_MODEL if DEFAULT_MODEL in [v for _, v in MODEL_CHOICES] else "gemini-3.8-flash",
                interactive=True
            )

            chatbot = gr.Chatbot(
                label="NEXORA AI Chat",
                height=470,
                buttons=["copy", "copy_all"],
                placeholder="नमस्ते! NEXORA AI में आपका स्वागत है। कुछ भी पूछें।"
            )

            with gr.Row():
                attachment = gr.File(
                    label="Image / PDF",
                    file_types=[".png", ".jpg", ".jpeg", ".webp", ".pdf"],
                    type="filepath",
                    scale=2
                )
                audio_input = gr.Audio(
                    label="🎙️ Record / Upload Audio",
                    sources=["microphone", "upload"],
                    type="filepath",
                    scale=2
                )

            message_box = gr.Textbox(
                label="Message",
                placeholder="NEXORA AI से कुछ भी पूछें...",
                lines=2,
                max_lines=6
            )

            with gr.Row(elem_id="composer-row"):
                send_btn = gr.Button("➤ Send", variant="primary", elem_id="send-btn")
                clear_btn = gr.Button("Clear input")

            gr.Markdown("---")
            gr.Markdown("### 🎨 AI Image Generator")
            image_prompt = gr.Textbox(
                label="Image prompt",
                placeholder="Describe the image you want to create...",
                lines=2
            )
            image_btn = gr.Button("Generate Image", variant="secondary")
            generated_image = gr.Image(label="Generated image", type="filepath")
            image_status = gr.Markdown()

    send_inputs = [
        message_box, chatbot, model_select, attachment, audio_input,
        sessions_state, active_chat_state
    ]
    send_outputs = [
        chatbot, message_box, attachment, audio_input,
        sessions_state, history_select, active_chat_state
    ]

    send_btn.click(
        fn=respond,
        inputs=send_inputs,
        outputs=send_outputs
    )
    message_box.submit(
        fn=respond,
        inputs=send_inputs,
        outputs=send_outputs
    )

    new_chat_btn.click(
        fn=start_new_chat,
        inputs=[chatbot, sessions_state, active_chat_state],
        outputs=[
            chatbot, sessions_state, active_chat_state, history_select,
            message_box, attachment, audio_input
        ]
    )

    history_select.change(
        fn=load_chat,
        inputs=[history_select, sessions_state],
        outputs=[chatbot, active_chat_state]
    )

    clear_btn.click(
        fn=lambda: "",
        inputs=None,
        outputs=[message_box]
    )

    image_btn.click(
        fn=generate_image,
        inputs=[image_prompt],
        outputs=[generated_image, image_status]
    )


# -------------------- RENDER START --------------------

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    demo.queue(default_concurrency_limit=8).launch(
        server_name="0.0.0.0",
        server_port=port,
        show_error=False,
        theme=gr.themes.Soft(),
        css=CSS,
        max_file_size="20mb"
)
