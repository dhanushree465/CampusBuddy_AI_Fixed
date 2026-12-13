import html
import os
import streamlit as st
from google import genai
from google.genai import errors, types

import auth

DEFAULT_MODEL = "gemini-3.8-flash"
FALLBACK_MODELS = ("gemini-3.6-flash", "gemini-3.5-flash-lite")

st.set_page_config(
    page_title="CampusBuddy AI",
    page_icon="🎓",
    layout="wide",
    initial_sidebar_state="expanded",
)


def read_setting(*keys):
    """Read the first non-empty value from Streamlit Secrets or environment variables."""
    for key in keys:
        try:
            value = st.secrets.get(key, "")
        except Exception:
            value = ""
        if value:
            return str(value).strip()
    for key in keys:
        value = os.environ.get(key, "")
        if value:
            return value.strip()
    return ""


def build_contents(messages):
    """Convert Streamlit chat history into Gemini Content objects."""
    return [
        types.Content(
            role="model" if msg["role"] == "assistant" else "user",
            parts=[types.Part.from_text(text=msg["content"])],
        )
        for msg in messages
    ]


def extract_answer(response):
    """Safely extract text from a Gemini generate_content response."""
    try:
        text = response.text
    except ValueError:
        text = ""
    if text and text.strip():
        return text

    prompt_feedback = getattr(response, "prompt_feedback", None)
    block_reason = getattr(prompt_feedback, "block_reason", None)
    if block_reason:
        return f"The request could not be answered because it was blocked ({block_reason})."
    return "The AI service returned an empty response. Please try again."


SYSTEM_PROMPT = """
You are CampusBuddy AI, a friendly and accurate college assistant.
Help students with engineering subjects, C/Java/Python programming,
exam preparation, assignments, project planning, resumes, careers and internships.
Explain concepts clearly with examples and numbered steps when useful.
For code questions, provide runnable code and explain its logic.
Do not invent private or official college information.
If you are uncertain, say so honestly.
"""

FOCUS_MODES = {
    "✨ General Study": "",
    "💻 Coding & Debug": "Focus extra on clean runnable code, edge cases, time/space complexity, and step-by-step debugging.",
    "📝 Exam Prep": "Focus on concise revision notes, key formulas/definitions, likely exam questions, and memory tips.",
    "🚀 Projects & Career": "Focus on practical mini-project architectures, tech stacks, resume impact, and interview readiness.",
}

AVATARS = {"user": "🧑‍🎓", "assistant": "🎓"}


def build_system_prompt(focus_mode):
    """Append an optional study focus instruction to the base system prompt."""
    extra = FOCUS_MODES.get(focus_mode, "")
    if not extra:
        return SYSTEM_PROMPT.strip()
    return f"{SYSTEM_PROMPT.strip()}\n\nCurrent mode instruction: {extra}"


def generate_answer(client, models, contents, system_instruction):
    """Call Gemini generate_content, falling back across models on transient 503/404."""
    last_error = None
    for index, candidate_model in enumerate(models):
        try:
            response = client.models.generate_content(
                model=candidate_model,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                ),
            )
            return extract_answer(response), candidate_model
        except errors.APIError as exc:
            last_error = exc
            status = getattr(exc, "code", None)
            has_next = index + 1 < len(models)
            if has_next and status in (404, 503):
                continue
            raise
    raise last_error


def format_chat_markdown(messages):
    """Format conversation history as downloadable Markdown study notes."""
    lines = ["# CampusBuddy AI — Study Notes\n"]
    for msg in messages:
        speaker = "Student" if msg["role"] == "user" else "CampusBuddy AI"
        lines.append(f"## {speaker}\n\n{msg['content']}\n")
    return "\n---\n\n".join(lines)


def complete_login(user, remember_me=False):
    """Persist authenticated user in session state and route to /chat."""
    st.session_state.user = user
    st.session_state.pop("pending_verify_email", None)
    st.session_state.pop("pending_verify_dev_code", None)
    st.session_state.pop("show_forgot_password", None)
    st.session_state.pop("reset_dev_code", None)

    for param_key in ("code", "state", "error", "error_description", "scope", "authuser", "prompt"):
        if param_key in st.query_params:
            del st.query_params[param_key]

    if remember_me:
        token = auth.create_remember_session(user["id"])
        st.session_state.remember_token = token
        st.query_params["session"] = token
    st.query_params["route"] = "chat"


def logout_user():
    """Revoke remembered session, clear state, and redirect to /login."""
    token = st.session_state.pop("remember_token", None) or st.query_params.get("session", "")
    auth.revoke_session_token(token)
    for key in ("user", "messages", "active_model", "pending_prompt"):
        st.session_state.pop(key, None)
    if "session" in st.query_params:
        del st.query_params["session"]
    st.query_params["route"] = "login"
    st.rerun()


def render_password_strength(password):
    """Render live password strength bar and validation checklist."""
    score, label, rules = auth.evaluate_password_strength(password)
    colors = {
        0: "#cbd5e1",
        1: "#ef4444",
        2: "#f59e0b",
        3: "#3b82f6",
        4: "#10b981",
    }
    active_color = colors[score]
    segments = "".join(
        f'<span class="pw-seg" style="background:{active_color if idx < score else "#e2e8f0"};"></span>'
        for idx in range(4)
    )
    def _rule(passed, text):
        cls = "pw-rule ok" if passed else "pw-rule"
        mark = "✓" if passed else "○"
        return f'<span class="{cls}">{mark} {text}</span>'

    st.markdown(
        f"""
        <div class="pw-meter">
          <div class="pw-meter-top">
            <span>Password strength</span>
            <span style="color:{active_color};font-weight:700;">{label}</span>
          </div>
          <div class="pw-bars">{segments}</div>
          <div class="pw-rules">
            {_rule(rules["min_length"], "8+ chars")}
            {_rule(rules["has_upper"], "1 uppercase")}
            {_rule(rules["has_number"], "1 number")}
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def inject_base_styles(is_authenticated):
    sidebar_hide_css = (
        """
        section[data-testid="stSidebar"],
        div[data-testid="collapsedControl"] {
            display: none !important;
        }
        """
        if not is_authenticated
        else ""
    )

    page_bg_css = (
        """
        .stApp {
            background:
                radial-gradient(900px 420px at 12% -5%, rgba(59, 130, 246, 0.14), transparent 60%),
                radial-gradient(760px 380px at 92% 4%, rgba(99, 102, 241, 0.12), transparent 58%),
                #f4f7ff;
        }
        .block-container {
            max-width: 880px;
            padding-top: 1.65rem;
            padding-bottom: 3rem;
        }
        """
        if is_authenticated
        else """
        @keyframes meshDrift {
            0% { background-position: 0% 50%, 100% 0%, 50% 100%; }
            50% { background-position: 100% 50%, 0% 100%, 50% 0%; }
            100% { background-position: 0% 50%, 100% 0%, 50% 100%; }
        }
        header[data-testid="stHeader"] {
            background: transparent !important;
        }
        header[data-testid="stHeader"] * {
            color: rgba(255, 255, 255, 0.72) !important;
        }
        .stApp {
            background-color: #0b1120;
            background-image:
                radial-gradient(62% 58% at 14% 18%, rgba(59, 130, 246, 0.34), transparent 65%),
                radial-gradient(56% 52% at 86% 16%, rgba(139, 92, 246, 0.28), transparent 65%),
                radial-gradient(64% 55% at 52% 92%, rgba(14, 165, 233, 0.24), transparent 65%);
            background-size: 130% 130%;
            animation: meshDrift 16s ease-in-out infinite;
        }
        .block-container {
            max-width: 1060px;
            padding-top: 2.2rem;
            padding-bottom: 2.5rem;
        }
        """
    )

    google_svg = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cpath fill='%23EA4335' d='M12 10.2v3.9h5.5c-.2 1.3-1.5 3.9-5.5 3.9-3.3 0-6-2.7-6-6s2.7-6 6-6c1.9 0 3.1.8 3.8 1.5l2.6-2.5C16.7 3.4 14.6 2.5 12 2.5 6.8 2.5 2.5 6.8 2.5 12s4.3 9.5 9.5 9.5c5.5 0 9.1-3.8 9.1-9.2 0-.6-.1-1.1-.2-1.6H12z'/%3E%3Cpath fill='%234285F4' d='M21.1 12.3c0-.6-.1-1.1-.2-1.6H12v3.9h5.5c-.3 1.3-1.1 2.4-2.2 3.1l3.4 2.6c2-1.8 2.4-4.6 2.4-8z'/%3E%3Cpath fill='%23FBBC05' d='M6 14.3c-.2-.7-.4-1.5-.4-2.3s.2-1.6.4-2.3L2.6 7.1C1.9 8.6 1.5 10.2 1.5 12s.4 3.4 1.1 4.9L6 14.3z'/%3E%3Cpath fill='%2334A853' d='M12 21.5c2.6 0 4.8-.9 6.4-2.3l-3.4-2.6c-.9.6-2 .9-3 .9-2.4 0-4.4-1.6-5.1-3.7l-3.4 2.6c1.6 3.1 4.8 5.1 8.5 5.1z'/%3E%3C/svg%3E"
    github_svg = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='%230f172a'%3E%3Cpath d='M12 1.5C6.2 1.5 1.5 6.2 1.5 12c0 4.6 3 8.6 7.2 10 .5.1.7-.2.7-.5v-1.8c-2.9.6-3.5-1.4-3.5-1.4-.5-1.2-1.2-1.5-1.2-1.5-1-.7.1-.7.1-.7 1.1.1 1.7 1.1 1.7 1.1 1 1.7 2.6 1.2 3.2.9.1-.7.4-1.2.7-1.5-2.3-.3-4.8-1.2-4.8-5.2 0-1.1.4-2.1 1.1-2.8-.1-.3-.5-1.3.1-2.8 0 0 .9-.3 2.9 1.1.8-.2 1.7-.3 2.6-.3s1.8.1 2.6.3c2-1.4 2.9-1.1 2.9-1.1.6 1.5.2 2.5.1 2.8.7.7 1.1 1.7 1.1 2.8 0 4-2.5 4.9-4.8 5.2.4.3.7 1 .7 2v2.9c0 .3.2.6.7.5 4.2-1.4 7.2-5.4 7.2-10 0-5.8-4.7-10.5-10.5-10.5z'/%3E%3C/svg%3E"

    st.markdown(
        f"""
        <style>
        @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500&display=swap');

        html, body, [class*="css"] {{
            font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
        }}
        code, pre {{
            font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace !important;
        }}
        {sidebar_hide_css}
        {page_bg_css}

        /* Landing page hero */
        .landing-left {{
            padding: 1.25rem 1.4rem 1.25rem 0.25rem;
            color: #f8fafc;
        }}
        .landing-pill {{
            display: inline-flex;
            align-items: center;
            gap: 0.45rem;
            padding: 0.34rem 0.85rem;
            border-radius: 999px;
            background: rgba(255, 255, 255, 0.1);
            border: 1px solid rgba(255, 255, 255, 0.18);
            color: #bfdbfe;
            font-size: 0.78rem;
            font-weight: 600;
            margin-bottom: 1.1rem;
        }}
        .landing-title {{
            font-size: 2.65rem;
            font-weight: 800;
            line-height: 1.12;
            letter-spacing: -0.03em;
            color: #ffffff;
            margin: 0 0 0.85rem 0;
        }}
        .landing-title span {{
            background: linear-gradient(90deg, #60a5fa, #a78bfa);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }}
        .landing-desc {{
            font-size: 1.02rem;
            line-height: 1.6;
            color: #cbd5e1;
            margin-bottom: 1.5rem;
        }}
        .landing-features {{
            display: flex;
            flex-direction: column;
            gap: 0.75rem;
        }}
        .landing-feat {{
            display: flex;
            align-items: flex-start;
            gap: 0.75rem;
            padding: 0.8rem 0.95rem;
            border-radius: 14px;
            background: rgba(255, 255, 255, 0.06);
            border: 1px solid rgba(255, 255, 255, 0.1);
            backdrop-filter: blur(10px);
        }}
        .landing-feat-icon {{
            font-size: 1.25rem;
            line-height: 1.2;
        }}
        .landing-feat-title {{
            font-size: 0.92rem;
            font-weight: 700;
            color: #ffffff;
        }}
        .landing-feat-sub {{
            font-size: 0.82rem;
            color: #94a3b8;
            margin-top: 2px;
        }}

        /* Glassmorphism auth card */
        .st-key-auth_card {{
            background: rgba(255, 255, 255, 0.96) !important;
            backdrop-filter: blur(22px) !important;
            -webkit-backdrop-filter: blur(22px) !important;
            border: 1px solid rgba(255, 255, 255, 0.85) !important;
            border-radius: 24px !important;
            padding: 1.5rem 1.65rem 1.65rem 1.65rem !important;
            box-shadow: 0 24px 60px rgba(2, 6, 23, 0.45) !important;
        }}
        .st-key-auth_card label,
        .st-key-auth_card label p,
        .st-key-auth_card [data-testid="stCheckbox"] label,
        .st-key-auth_card [data-testid="stCheckbox"] p {{
            color: #0f172a !important;
            font-weight: 600 !important;
        }}
        .st-key-auth_card button[role="tab"] {{
            color: #475569 !important;
            font-weight: 600 !important;
        }}
        .st-key-auth_card button[role="tab"][aria-selected="true"] {{
            color: #1d4ed8 !important;
            font-weight: 700 !important;
        }}
        .st-key-auth_card [data-baseweb="input"] {{
            background: #f8fafc !important;
            border: 1px solid #cbd5e1 !important;
            border-radius: 12px !important;
        }}
        .st-key-auth_card input {{
            color: #0f172a !important;
        }}
        .st-key-auth_card [data-testid="stAlert"] {{
            border-radius: 12px !important;
        }}
        .auth-card-head {{
            margin-bottom: 0.35rem;
        }}
        .auth-card-title {{
            font-size: 1.35rem;
            font-weight: 800;
            color: #0f172a;
            margin: 0;
        }}
        .auth-card-sub {{
            font-size: 0.86rem;
            color: #64748b;
            margin-top: 0.2rem;
        }}

        /* OR CONTINUE WITH divider */
        .auth-divider {{
            display: flex;
            align-items: center;
            text-align: center;
            margin: 0.95rem 0 0.8rem 0;
            color: #64748b;
            font-size: 0.72rem;
            font-weight: 700;
            letter-spacing: 0.08em;
        }}
        .auth-divider::before,
        .auth-divider::after {{
            content: "";
            flex: 1;
            border-bottom: 1px solid #cbd5e1;
        }}
        .auth-divider span {{
            padding: 0 0.75rem;
        }}

        /* Branded Google & GitHub buttons */
        .st-key-oauth_google button,
        .st-key-oauth_github button {{
            background: #ffffff !important;
            color: #0f172a !important;
            border: 1px solid #cbd5e1 !important;
            border-radius: 12px !important;
            font-weight: 600 !important;
            min-height: 44px !important;
            box-shadow: 0 2px 8px rgba(15, 23, 42, 0.05) !important;
            transition: transform 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease !important;
        }}
        .st-key-oauth_google button:hover,
        .st-key-oauth_github button:hover {{
            border-color: #3157d5 !important;
            background: #f8fafc !important;
            transform: translateY(-1px);
            box-shadow: 0 6px 16px rgba(15, 23, 42, 0.09) !important;
        }}
        .st-key-oauth_google button::before,
        .st-key-oauth_github button::before {{
            content: "";
            display: inline-block;
            width: 18px;
            height: 18px;
            margin-right: 9px;
            background-size: contain;
            background-repeat: no-repeat;
            background-position: center;
            vertical-align: middle;
        }}
        .st-key-oauth_google button::before {{
            background-image: url("{google_svg}");
        }}
        .st-key-oauth_github button::before {{
            background-image: url("{github_svg}");
        }}

        /* Password strength meter */
        .pw-meter {{
            background: #f8fafc;
            border: 1px solid #e2e8f0;
            border-radius: 12px;
            padding: 0.55rem 0.75rem;
            margin: 0.25rem 0 0.65rem 0;
        }}
        .pw-meter-top {{
            display: flex;
            justify-content: space-between;
            font-size: 0.76rem;
            color: #475569;
            margin-bottom: 0.35rem;
        }}
        .pw-bars {{
            display: grid;
            grid-template-columns: repeat(4, 1fr);
            gap: 5px;
            margin-bottom: 0.42rem;
        }}
        .pw-seg {{
            height: 5px;
            border-radius: 999px;
            display: block;
            transition: background 0.2s ease;
        }}
        .pw-rules {{
            display: flex;
            flex-wrap: wrap;
            gap: 0.55rem;
            font-size: 0.73rem;
        }}
        .pw-rule {{
            color: #64748b;
        }}
        .pw-rule.ok {{
            color: #059669;
            font-weight: 600;
        }}

        /* Sidebar polish */
        section[data-testid="stSidebar"] {{
            background: linear-gradient(180deg, #ffffff 0%, #f8faff 100%);
            border-right: 1px solid #e2e8f0;
        }}
        section[data-testid="stSidebar"] > div:first-child {{
            display: flex;
            flex-direction: column;
            height: 100vh;
        }}
        .sidebar-brand {{
            display: flex;
            align-items: center;
            gap: 0.75rem;
            padding: 0.35rem 0 0.5rem 0;
        }}
        .sidebar-logo {{
            width: 42px;
            height: 42px;
            border-radius: 12px;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 1.35rem;
            background: linear-gradient(135deg, #1e3a8a, #3b82f6);
            color: white;
            box-shadow: 0 8px 18px rgba(49, 87, 213, 0.22);
            flex-shrink: 0;
        }}
        .sidebar-brand-title {{
            font-size: 1.15rem;
            font-weight: 800;
            color: #0f172a;
            line-height: 1.15;
        }}
        .sidebar-brand-sub {{
            font-size: 0.78rem;
            color: #64748b;
            margin-top: 2px;
        }}
        .sidebar-card {{
            background: #ffffff;
            border: 1px solid #e2e8f0;
            border-radius: 14px;
            padding: 0.85rem 0.95rem;
            margin: 0.65rem 0;
            box-shadow: 0 2px 8px rgba(15, 23, 42, 0.03);
        }}
        .sidebar-card-title {{
            font-size: 0.75rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.06em;
            color: #475569;
            margin-bottom: 0.5rem;
        }}
        .topic-list {{
            list-style: none;
            padding: 0;
            margin: 0;
            display: flex;
            flex-direction: column;
            gap: 0.42rem;
            font-size: 0.88rem;
            color: #1e293b;
        }}
        .status-pill {{
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            padding: 0.28rem 0.65rem;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 600;
            color: #1d4ed8;
            background: #eff6ff;
            border: 1px solid #bfdbfe;
            margin-top: 0.35rem;
        }}
        .status-dot {{
            width: 7px;
            height: 7px;
            border-radius: 50%;
            background: #22c55e;
            display: inline-block;
        }}
        .sidebar-spacer {{
            height: 1.5rem;
        }}
        .sidebar-profile {{
            display: flex;
            align-items: center;
            gap: 0.7rem;
            padding: 0.7rem 0.8rem;
            border-radius: 14px;
            background: #ffffff;
            border: 1px solid #e2e8f0;
            box-shadow: 0 4px 12px rgba(15, 23, 42, 0.04);
            margin-bottom: 0.5rem;
        }}
        .profile-avatar {{
            width: 38px;
            height: 38px;
            border-radius: 50%;
            object-fit: cover;
            flex-shrink: 0;
            border: 2px solid #dbeafe;
        }}
        .profile-initials {{
            width: 38px;
            height: 38px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            background: linear-gradient(135deg, #3157d5, #6366f1);
            color: #ffffff;
            font-weight: 800;
            font-size: 0.88rem;
            flex-shrink: 0;
        }}
        .profile-meta {{
            min-width: 0;
            flex: 1;
        }}
        .profile-name {{
            font-size: 0.88rem;
            font-weight: 700;
            color: #0f172a;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}
        .profile-email {{
            font-size: 0.74rem;
            color: #64748b;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }}

        /* Chat hero banner */
        .hero {{
            position: relative;
            overflow: hidden;
            padding: 1.75rem 1.85rem;
            border-radius: 22px;
            background: linear-gradient(125deg, #0f172a 0%, #1e3a8a 52%, #3b82f6 100%);
            color: white;
            margin-bottom: 1.4rem;
            box-shadow: 0 18px 38px rgba(30, 58, 138, 0.22);
            border: 1px solid rgba(255, 255, 255, 0.14);
        }}
        .hero::after {{
            content: "";
            position: absolute;
            width: 240px;
            height: 240px;
            right: -60px;
            top: -90px;
            border-radius: 50%;
            background: radial-gradient(circle, rgba(147, 197, 253, 0.28) 0%, transparent 70%);
            pointer-events: none;
        }}
        .hero-badge {{
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            padding: 0.26rem 0.72rem;
            border-radius: 999px;
            background: rgba(255, 255, 255, 0.14);
            border: 1px solid rgba(255, 255, 255, 0.2);
            font-size: 0.76rem;
            font-weight: 600;
            color: #e0e7ff;
            margin-bottom: 0.7rem;
        }}
        .hero h1 {{
            color: white;
            margin: 0;
            font-size: 2.05rem;
            font-weight: 800;
            letter-spacing: -0.02em;
        }}
        .hero p {{
            color: #dbeafe;
            margin: 0.45rem 0 0 0;
            font-size: 0.98rem;
            line-height: 1.5;
        }}
        .hero-chips {{
            display: flex;
            flex-wrap: wrap;
            gap: 0.45rem;
            margin-top: 1rem;
        }}
        .hero-chip {{
            padding: 0.26rem 0.68rem;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 500;
            color: #eff6ff;
            background: rgba(15, 23, 42, 0.28);
            border: 1px solid rgba(255, 255, 255, 0.16);
        }}

        .welcome-sub {{
            font-size: 0.92rem;
            color: #64748b;
            margin-bottom: 0.95rem;
        }}

        /* Starter prompt cards in chat area */
        .st-key-starter_grid .stButton > button {{
            background: #ffffff;
            color: #1e293b;
            border: 1px solid #dbe4f3;
            border-radius: 16px;
            padding: 0.95rem 1.05rem;
            min-height: 68px;
            text-align: left;
            justify-content: flex-start;
            font-weight: 600;
            font-size: 0.92rem;
            line-height: 1.38;
            box-shadow: 0 4px 14px rgba(15, 23, 42, 0.04);
            transition: transform 0.16s ease, box-shadow 0.16s ease, border-color 0.16s ease, background 0.16s ease;
        }}
        .st-key-starter_grid .stButton > button:hover {{
            border-color: #3b82f6;
            background: #f8fbff;
            color: #1e3a8a;
            transform: translateY(-2px);
            box-shadow: 0 10px 24px rgba(49, 87, 213, 0.12);
        }}

        /* Auth card buttons */
        .st-key-auth_card button[kind="primary"],
        .st-key-auth_card button[data-testid="stBaseButton-primary"] {{
            background: linear-gradient(135deg, #1d4ed8, #4f46e5) !important;
            color: #ffffff !important;
            border: none !important;
            border-radius: 12px !important;
            min-height: 44px !important;
            font-weight: 700 !important;
            justify-content: center !important;
            text-align: center !important;
            box-shadow: 0 8px 20px rgba(37, 99, 235, 0.25) !important;
        }}
        .st-key-auth_card button[kind="primary"]:hover,
        .st-key-auth_card button[data-testid="stBaseButton-primary"]:hover {{
            background: linear-gradient(135deg, #1e40af, #4338ca) !important;
            color: #ffffff !important;
        }}
        .st-key-open_forgot_btn button {{
            background: transparent !important;
            border: none !important;
            box-shadow: none !important;
            color: #2563eb !important;
            font-size: 0.85rem !important;
            font-weight: 600 !important;
            min-height: 30px !important;
            padding: 0.15rem 0 !important;
            justify-content: flex-end !important;
        }}
        .st-key-open_forgot_btn button:hover {{
            color: #1e40af !important;
            text-decoration: underline !important;
        }}

        /* Sidebar buttons */
        section[data-testid="stSidebar"] .stButton > button,
        section[data-testid="stSidebar"] .stDownloadButton > button {{
            border-radius: 12px;
            border: 1px solid #dbe4f3;
            background: #ffffff;
            color: #1e293b;
            font-weight: 600;
            min-height: 40px;
            justify-content: center;
            text-align: center;
            box-shadow: none;
        }}
        section[data-testid="stSidebar"] .stButton > button:hover,
        section[data-testid="stSidebar"] .stDownloadButton > button:hover {{
            border-color: #3157d5;
            background: #eff6ff;
            color: #1e3a8a;
            transform: none;
        }}
        .st-key-logout_btn button {{
            border-color: #fecaca !important;
            color: #b91c1c !important;
            background: #fff5f5 !important;
        }}
        .st-key-logout_btn button:hover {{
            border-color: #ef4444 !important;
            background: #fee2e2 !important;
            color: #991b1b !important;
        }}

        /* Chat messages & input */
        div[data-testid="stChatMessage"] {{
            background: #ffffff;
            border: 1px solid #e2e8f0;
            border-radius: 18px;
            padding: 1rem 1.15rem;
            margin-bottom: 0.75rem;
            box-shadow: 0 4px 14px rgba(15, 23, 42, 0.04);
        }}
        div[data-testid="stChatInput"] > div {{
            border-radius: 18px !important;
            border: 1px solid #cbd5e1 !important;
            background: #ffffff !important;
            box-shadow: 0 8px 24px rgba(15, 23, 42, 0.07) !important;
        }}
        div[data-testid="stChatInput"] > div:focus-within {{
            border-color: #3157d5 !important;
            box-shadow: 0 0 0 3px rgba(49, 87, 213, 0.15), 0 8px 24px rgba(15, 23, 42, 0.08) !important;
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def handle_oauth_callback():
    """Process ?code=...&state=... OAuth redirects from Google or GitHub."""
    oauth_error = st.query_params.get("error", "")
    if oauth_error:
        desc = st.query_params.get("error_description", oauth_error)
        st.session_state.oauth_feedback = ("error", f"OAuth sign-in cancelled or failed: {desc}")
        for k in ("error", "error_description", "state"):
            if k in st.query_params:
                del st.query_params[k]
        return

    code = st.query_params.get("code", "")
    state = st.query_params.get("state", "")
    if not (code and state):
        return

    provider = auth.verify_and_consume_oauth_state(state)
    if not provider:
        st.session_state.oauth_feedback = (
            "error",
            "OAuth security state expired or is invalid. Please try signing in again.",
        )
        for k in ("code", "state"):
            if k in st.query_params:
                del st.query_params[k]
        return

    config = auth.get_oauth_config(provider, read_setting)
    with st.spinner(f"Completing {provider.title()} sign-in..."):
        ok, msg, user = auth.exchange_oauth_code(provider, code, config)
    if ok and user:
        complete_login(user, remember_me=True)
        st.rerun()
    else:
        st.session_state.oauth_feedback = ("error", msg)
        for k in ("code", "state"):
            if k in st.query_params:
                del st.query_params[k]


def render_oauth_buttons():
    """Render OR CONTINUE WITH divider and branded Google/GitHub OAuth buttons."""
    st.markdown('<div class="auth-divider"><span>OR CONTINUE WITH</span></div>', unsafe_allow_html=True)

    feedback = st.session_state.pop("oauth_feedback", None)
    if feedback:
        level, msg = feedback
        if level == "error":
            st.error(msg)
        else:
            st.info(msg)

    google_clicked = st.button("Continue with Google", key="oauth_google", use_container_width=True)
    github_clicked = st.button("Continue with GitHub", key="oauth_github", use_container_width=True)

    for clicked, provider, label in (
        (google_clicked, "google", "Google"),
        (github_clicked, "github", "GitHub"),
    ):
        if not clicked:
            continue
        with st.spinner(f"Connecting to {label}..."):
            config = auth.get_oauth_config(provider, read_setting)
            if not config["configured"]:
                env_prefix = provider.upper()
                st.error(
                    f"{label} OAuth is not configured yet. Add `{env_prefix}_CLIENT_ID`, "
                    f"`{env_prefix}_CLIENT_SECRET`, and `APP_URL` to `.streamlit/secrets.toml` "
                    "to enable live OAuth sign-in."
                )
            else:
                auth_url = auth.create_oauth_authorization_url(provider, config)
                st.success(f"Redirecting to {label}...")
                st.markdown(
                    f'<meta http-equiv="refresh" content="0;url={html.escape(auth_url)}">',
                    unsafe_allow_html=True,
                )
                st.link_button(f"Open {label} Sign-In", auth_url, use_container_width=True)


def render_verification_step(email):
    """Render 6-digit OTP email verification flow."""
    st.info(f"Verify **{email}** to activate your account.")
    dev_code = st.session_state.get("pending_verify_dev_code")
    if dev_code:
        st.caption(
            f"Local dev preview (SMTP not configured): your verification code is `{dev_code}`"
        )

    otp_input = st.text_input("6-digit verification code", max_chars=6, key="verify_otp_input")
    col_verify, col_resend, col_back = st.columns([2, 1.5, 1])
    with col_verify:
        if st.button("Verify Email", type="primary", use_container_width=True, key="verify_otp_btn"):
            ok, msg, user = auth.verify_email_otp(email, otp_input)
            if ok and user:
                complete_login(user, remember_me=False)
                st.rerun()
            else:
                st.error(msg)
    with col_resend:
        if st.button("Resend code", use_container_width=True, key="resend_otp_btn"):
            ok, msg, new_code = auth.resend_verification_otp(email, read_setting)
            if ok:
                if new_code:
                    st.session_state.pending_verify_dev_code = new_code
                st.success(msg)
                st.rerun()
            else:
                st.error(msg)
    with col_back:
        if st.button("Back", use_container_width=True, key="verify_back_btn"):
            st.session_state.pop("pending_verify_email", None)
            st.session_state.pop("pending_verify_dev_code", None)
            st.rerun()


def render_forgot_password_flow():
    """Render inline forgot-password OTP reset flow."""
    st.markdown("#### Reset your password")
    reset_email = st.text_input("Account email address", key="reset_email_input")
    if st.button("Send reset code", use_container_width=True, key="send_reset_btn"):
        ok, msg, dev_code = auth.request_password_reset(reset_email, read_setting)
        if ok:
            st.session_state.reset_target_email = auth.normalize_email(reset_email)
            if dev_code:
                st.session_state.reset_dev_code = dev_code
            st.success(msg)
        else:
            st.error(msg)

    if st.session_state.get("reset_target_email"):
        dev_code = st.session_state.get("reset_dev_code")
        if dev_code:
            st.caption(f"Local dev preview (SMTP not configured): reset code is `{dev_code}`")
        reset_code = st.text_input("6-digit reset code", max_chars=6, key="reset_code_input")
        new_pw = st.text_input("New password", type="password", key="reset_new_pw")
        if new_pw:
            render_password_strength(new_pw)
        confirm_new_pw = st.text_input("Confirm new password", type="password", key="reset_confirm_pw")
        if st.button("Update Password", type="primary", use_container_width=True, key="confirm_reset_btn"):
            ok, msg = auth.reset_password_with_otp(
                st.session_state["reset_target_email"],
                reset_code,
                new_pw,
                confirm_new_pw,
            )
            if ok:
                st.session_state.pop("show_forgot_password", None)
                st.session_state.pop("reset_target_email", None)
                st.session_state.pop("reset_dev_code", None)
                st.session_state.signin_banner = msg
                st.rerun()
            else:
                st.error(msg)

    if st.button("Back to Sign In", use_container_width=True, key="close_forgot_btn"):
        st.session_state.pop("show_forgot_password", None)
        st.rerun()


def render_login_page():
    """Render animated gradient mesh landing page + glassmorphism auth card."""
    left_col, right_col = st.columns([1.08, 1], gap="large")

    with left_col:
        st.markdown(
            """
            <div class="landing-left">
              <div class="landing-pill">✨ Powered by Google Gemini · Built for Students</div>
              <h1 class="landing-title">Your Smart <span>CampusBuddy AI</span> Study Partner</h1>
              <p class="landing-desc">
                Master C, Java &amp; Python, generate exam revision timetables, debug tricky
                assignments, and plan standout engineering mini-projects in seconds.
              </p>
              <div class="landing-features">
                <div class="landing-feat">
                  <div class="landing-feat-icon">💻</div>
                  <div>
                    <div class="landing-feat-title">Code &amp; Debugging Mentor</div>
                    <div class="landing-feat-sub">Runnable C, Java, and Python examples with clear step-by-step logic.</div>
                  </div>
                </div>
                <div class="landing-feat">
                  <div class="landing-feat-icon">📝</div>
                  <div>
                    <div class="landing-feat-title">Exam Prep &amp; Exportable Notes</div>
                    <div class="landing-feat-sub">Tailored Study Focus modes and 1-click Markdown study note downloads.</div>
                  </div>
                </div>
                <div class="landing-feat">
                  <div class="landing-feat-icon">🚀</div>
                  <div>
                    <div class="landing-feat-title">Projects, Resumes &amp; Internships</div>
                    <div class="landing-feat-sub">Practical CSE/engineering mini-project ideas and career guidance.</div>
                  </div>
                </div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    with right_col:
        with st.container(key="auth_card", border=True):
            st.markdown(
                """
                <div class="auth-card-head">
                  <div class="auth-card-title">Welcome to CampusBuddy AI</div>
                  <div class="auth-card-sub">Sign in or create an account to access your AI workspace.</div>
                </div>
                """,
                unsafe_allow_html=True,
            )

            if st.session_state.get("pending_verify_email"):
                render_verification_step(st.session_state["pending_verify_email"])
                return

            if st.session_state.get("show_forgot_password"):
                render_forgot_password_flow()
                return

            tab_signin, tab_signup = st.tabs(["Sign In", "Create Account"])

            with tab_signin:
                banner = st.session_state.pop("signin_banner", None)
                if banner:
                    st.success(banner)

                signin_email = st.text_input(
                    "Email address",
                    placeholder="you@example.com",
                    key="signin_email",
                )
                signin_password = st.text_input(
                    "Password",
                    type="password",
                    placeholder="Enter your password",
                    key="signin_password",
                )
                col_rem, col_forgot = st.columns([1.1, 1])
                with col_rem:
                    remember_me = st.checkbox("Remember me", key="remember_me")
                with col_forgot:
                    if st.button("Forgot password?", key="open_forgot_btn", use_container_width=True):
                        st.session_state.show_forgot_password = True
                        st.rerun()

                if st.button("Sign In", type="primary", use_container_width=True, key="signin_submit_btn"):
                    status, msg, user = auth.authenticate_user(signin_email, signin_password)
                    if status == "ok" and user:
                        complete_login(user, remember_me=remember_me)
                        st.rerun()
                    elif status == "unverified" and user:
                        _, _, new_code = auth.resend_verification_otp(user["email"], read_setting)
                        st.session_state.pending_verify_email = user["email"]
                        if new_code:
                            st.session_state.pending_verify_dev_code = new_code
                        st.warning(msg)
                        st.rerun()
                    else:
                        st.error(msg)

            with tab_signup:
                signup_name = st.text_input(
                    "Full Name",
                    placeholder="Aarav Sharma",
                    key="signup_name",
                )
                signup_email = st.text_input(
                    "Email address",
                    placeholder="you@example.com",
                    key="signup_email",
                )
                signup_password = st.text_input(
                    "Create Password",
                    type="password",
                    placeholder="Minimum 8 chars, 1 uppercase, 1 number",
                    key="signup_password",
                )
                render_password_strength(signup_password)
                signup_confirm = st.text_input(
                    "Confirm Password",
                    type="password",
                    placeholder="Re-enter your password",
                    key="signup_confirm",
                )

                if st.button("Create Account", type="primary", use_container_width=True, key="signup_submit_btn"):
                    ok, msg, dev_code = auth.create_user(
                        signup_name,
                        signup_email,
                        signup_password,
                        signup_confirm,
                        read_setting,
                    )
                    if ok:
                        st.session_state.pending_verify_email = auth.normalize_email(signup_email)
                        if dev_code:
                            st.session_state.pending_verify_dev_code = dev_code
                        st.success(msg)
                        st.rerun()
                    else:
                        st.error(msg)

            render_oauth_buttons()


def render_sidebar_profile(user):
    """Render logged-in user avatar, name, email, and logout button in bottom-left sidebar."""
    safe_name = html.escape(user.get("full_name") or "Student")
    safe_email = html.escape(user.get("email") or "")
    avatar_url = user.get("avatar_url") or ""

    if avatar_url:
        avatar_html = f'<img class="profile-avatar" src="{html.escape(avatar_url)}" alt="{safe_name}" />'
    else:
        parts = [p[0].upper() for p in (user.get("full_name") or "S").split() if p]
        initials = html.escape("".join(parts[:2]) or "S")
        avatar_html = f'<div class="profile-initials">{initials}</div>'

    st.markdown(
        f"""
        <div class="sidebar-spacer"></div>
        <div class="sidebar-profile">
          {avatar_html}
          <div class="profile-meta">
            <div class="profile-name">{safe_name}</div>
            <div class="profile-email">{safe_email}</div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    if st.button("🚪 Logout", key="logout_btn", use_container_width=True):
        logout_user()


def render_chat_page(user):
    """Render the protected /chat CampusBuddy AI interface."""
    if "messages" not in st.session_state:
        st.session_state.messages = []

    with st.sidebar:
        st.markdown(
            """
            <div class="sidebar-brand">
              <div class="sidebar-logo">🎓</div>
              <div>
                <div class="sidebar-brand-title">CampusBuddy AI</div>
                <div class="sidebar-brand-sub">Your Smart College Assistant</div>
              </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        focus_mode = st.selectbox(
            "Study Focus",
            options=list(FOCUS_MODES.keys()),
            index=0,
            help="Tailors how CampusBuddy explains answers.",
        )

        st.markdown(
            """
            <div class="sidebar-card">
              <div class="sidebar-card-title">I can help with</div>
              <ul class="topic-list">
                <li>📚 Academic concepts</li>
                <li>💻 C, Java &amp; Python</li>
                <li>📝 Exam preparation</li>
                <li>🧩 Assignments &amp; projects</li>
                <li>🚀 Career guidance</li>
              </ul>
            </div>
            """,
            unsafe_allow_html=True,
        )

        col_clear, col_export = st.columns(2)
        with col_clear:
            if st.button("🗑️ Clear", use_container_width=True):
                st.session_state.messages = []
                st.session_state.pop("active_model", None)
                st.rerun()
        with col_export:
            st.download_button(
                "📥 Notes",
                data=format_chat_markdown(st.session_state.messages),
                file_name="campusbuddy_notes.md",
                mime="text/markdown",
                disabled=not st.session_state.messages,
                use_container_width=True,
            )

        active_label = st.session_state.get("active_model", DEFAULT_MODEL)
        st.markdown(
            f'<div class="status-pill"><span class="status-dot"></span> Gemini · {html.escape(active_label)}</div>',
            unsafe_allow_html=True,
        )

        st.divider()
        render_sidebar_profile(user)

    st.markdown(
        """
        <div class="hero">
          <div class="hero-badge">✨ AI Study &amp; Coding Companion</div>
          <h1>🎓 CampusBuddy AI</h1>
          <p>Your Smart College Assistant · Learn, build and prepare with confidence.</p>
          <div class="hero-chips">
            <span class="hero-chip">C / Java / Python</span>
            <span class="hero-chip">Exam Timetables</span>
            <span class="hero-chip">Mini-Project Ideas</span>
            <span class="hero-chip">Resumes &amp; Internships</span>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    api_key = read_setting("GEMINI_API_KEY", "GOOGLE_API_KEY")
    if not api_key:
        st.error("Gemini API key not found by the app.")
        if read_setting("OPENAI_API_KEY"):
            st.warning(
                "An OPENAI_API_KEY is currently configured, but this app now uses Google Gemini. "
                "Replace it with GEMINI_API_KEY."
            )
        st.info(
            'In Streamlit Community Cloud, open this app → Manage app → Settings → '
            'Secrets. Add exactly:\n\n'
            'GEMINI_API_KEY = "paste-your-key-here"\n\n'
            "Save, then reboot the app. Do not put the key in GitHub or app.py."
        )
        st.stop()

    custom_model = read_setting("GEMINI_MODEL")
    model_name = custom_model or DEFAULT_MODEL
    models_to_try = (model_name,) if custom_model else (DEFAULT_MODEL, *FALLBACK_MODELS)
    client = genai.Client(api_key=api_key)

    if not st.session_state.messages:
        st.subheader(f"Hello, {user.get('full_name', 'Student').split()[0]}! What are you working on today?")
        st.markdown(
            '<div class="welcome-sub">Pick a quick starter below or type your own question.</div>',
            unsafe_allow_html=True,
        )
        starter_cards = [
            ("☕", "Explain OOP in Java with an example"),
            ("🐍", "Write a Python program to check prime numbers"),
            ("🗓️", "Make a 7-day exam study timetable"),
            ("🤖", "Suggest AI mini-project ideas for CSE students"),
        ]
        with st.container(key="starter_grid"):
            cols = st.columns(2)
            for i, (icon, item) in enumerate(starter_cards):
                if cols[i % 2].button(f"{icon}  {item}", use_container_width=True, key=f"starter_{i}"):
                    st.session_state.pending_prompt = item
                    st.rerun()

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"], avatar=AVATARS.get(msg["role"])):
            st.markdown(msg["content"])

    prompt = st.chat_input("Ask CampusBuddy anything...")
    if not prompt and st.session_state.get("pending_prompt"):
        prompt = st.session_state.pop("pending_prompt")

    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user", avatar=AVATARS["user"]):
            st.markdown(prompt)

        with st.chat_message("assistant", avatar=AVATARS["assistant"]):
            with st.spinner("CampusBuddy is thinking..."):
                request_succeeded = False
                try:
                    answer, used_model = generate_answer(
                        client,
                        models_to_try,
                        build_contents(st.session_state.messages),
                        build_system_prompt(focus_mode),
                    )
                    st.session_state.active_model = used_model
                    st.markdown(answer)
                    st.session_state.messages.append(
                        {"role": "assistant", "content": answer}
                    )
                    request_succeeded = True

                except errors.APIError as exc:
                    status = getattr(exc, "code", None)
                    message = getattr(exc, "message", None) or str(exc)
                    upper_msg = message.upper()
                    if isinstance(exc, errors.ClientError):
                        if status in (400, 401, 403) and (
                            "API_KEY" in upper_msg
                            or "API KEY" in upper_msg
                            or status == 401
                        ):
                            st.error(
                                f"Gemini API authentication failed ({status}). The secret is being "
                                "read, but the key is invalid, revoked, or copied incorrectly. "
                                "Create a fresh API key in Google AI Studio and replace the "
                                "Streamlit secret."
                            )
                        elif status == 403:
                            if "FREE TIER" in upper_msg or "BILLING" in upper_msg:
                                st.error(
                                    "Gemini API free tier is not available for this Google Cloud "
                                    "project (403). Use a personal Gmail account in Google AI Studio "
                                    "to create a new project and API key, or enable billing for this "
                                    "project."
                                )
                            else:
                                st.error(
                                    "Gemini API permission denied (403). Check that the Generative "
                                    "Language API is enabled for this key/project and that it can "
                                    "access this model."
                                )
                        elif status == 404:
                            st.error(
                                f"Model or endpoint not found (404). Check the model name and "
                                f"project access. The configured model is {model_name}."
                            )
                        elif status == 429:
                            st.error(
                                "Gemini API quota/rate limit error (429). Check your usage limits, "
                                "available quota, and billing in Google AI Studio."
                            )
                        else:
                            st.error(f"Gemini API client error (HTTP {status}).")
                    elif isinstance(exc, errors.ServerError):
                        st.error(
                            f"Gemini API temporary server error (HTTP {status}). "
                            "Please try again shortly."
                        )
                    else:
                        st.error(f"Gemini API returned HTTP {status}.")
                    st.caption(f"Technical detail: {message}")
                except OSError as exc:
                    st.error(
                        "Could not connect to the Gemini API. Check your network connection "
                        "and try again."
                    )
                    st.caption(f"Technical detail: {exc}")
                except Exception as exc:
                    st.error("Unexpected application error.")
                    st.caption(f"Technical detail: {type(exc).__name__}: {exc}")
                finally:
                    if not request_succeeded and st.session_state.messages:
                        st.session_state.messages.pop()


def main():
    auth.init_db()

    if "user" not in st.session_state:
        handle_oauth_callback()

    if "user" not in st.session_state:
        remember_token = st.query_params.get("session", "")
        if remember_token:
            restored_user = auth.get_user_by_session_token(remember_token)
            if restored_user:
                st.session_state.user = restored_user
                st.session_state.remember_token = remember_token
            else:
                del st.query_params["session"]

    user = st.session_state.get("user")
    is_authenticated = user is not None
    inject_base_styles(is_authenticated)

    if not is_authenticated:
        if st.query_params.get("route") != "login":
            st.query_params["route"] = "login"
        render_login_page()
        st.stop()

    if st.query_params.get("route") != "chat":
        st.query_params["route"] = "chat"
    render_chat_page(user)


main()
