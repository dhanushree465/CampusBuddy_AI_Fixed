# CampusBuddy AI

Streamlit-based college assistant using the Google Gemini API.

## Run
```bash
python -m pip install -r requirements.txt
streamlit run app.py
```

## API key
Add `GEMINI_API_KEY = "your-key"` to Streamlit Community Cloud → Manage app → Settings → Secrets (or set the `GEMINI_API_KEY` environment variable locally). Get a key from Google AI Studio. Never commit the key to GitHub or put it in app.py.
