# bot.py
import os
import io
import tempfile
import base64
import asyncio
import logging
from threading import Thread

import requests
from bs4 import BeautifulSoup
from gtts import gTTS

# Telegram
from telegram import Update, InputFile
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler, ContextTypes, filters
)

# Google Gemini
import google.generativeai as genai

# Optional: replicate for image generation (if provided)
try:
    import replicate
    HAS_REPLICATE = True
except Exception:
    HAS_REPLICATE = False

# Flask to open a port so Render is happy (fake web endpoint)
from flask import Flask

logging.basicConfig(level=logging.INFO)

TELEGRAM_TOKEN = os.getenv("8126930463:AAFC_RZZIRrutpqVY_8o9E0qvwaaBC2u-YE")
GEMINI_API_KEY = os.getenv("AIzaSyBQhSmCbsEhatk0dgyT6Xlkh-cOUxiaESo")
REPLICATE_TOKEN = os.getenv("r8_aoGOuBcnHyms48vv5Ff6n8EzcesYija3mxnew")

if not TELEGRAM_TOKEN or not GEMINI_API_KEY:
    logging.warning("TELEGRAM_TOKEN or GEMINI_API_KEY not set. Set env vars before running.")

genai.configure(api_key=GEMINI_API_KEY)
# choose text-capable model
GEMINI_MODEL = "gemini-2.0-flash"

# Flask app to bind a port (for platforms that expect a web service)
app = Flask(__name__)

@app.route("/")
def home():
    return "Telegram bot running"

def run_flask():
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)

# ---------------- Utility helpers ----------------

def fetch_page_text(url, timeout=15):
    headers = {"User-Agent": "TelegramBot/1.0 (+https://example.com/bot-info)"}
    r = requests.get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for s in soup(["script", "style", "noscript"]):
        s.decompose()
    lines = [ln.strip() for ln in soup.get_text().splitlines() if ln.strip()]
    return "\n".join(lines)

def chunk_text(text, max_chars=3000):
    paragraphs = text.split("\n")
    chunks, cur = [], ""
    for p in paragraphs:
        if len(cur) + len(p) + 1 > max_chars:
            chunks.append(cur)
            cur = p
        else:
            cur = cur + "\n" + p if cur else p
    if cur:
        chunks.append(cur)
    return chunks

async def tts_send_and_delete(update: Update, text: str):
    # generate tts, send as voice, then delete temp file
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
        tts = gTTS(text, lang="fa")
        tts.save(tf.name)
    with open(tf.name, "rb") as f:
        await update.message.reply_voice(f)
    try:
        os.remove(tf.name)
    except Exception:
        pass

# ---------------- Gemini text helper ----------------
def gemini_generate_text(prompt: str, max_output_chars: int = 3000):
    model = genai.GenerativeModel(GEMINI_MODEL)
    # Use simple text prompt - may adjust according to SDK behavior
    resp = model.generate_content(prompt)
    # try to access text safely
    try:
        return resp.text if hasattr(resp, "text") else str(resp)
    except Exception:
        return str(resp)

# ---------------- Commands & Handlers ----------------

async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "سلام! من بات چندکاره‌ام.\n"
        "دستورات:\n"
        "/image <prompt> — ساخت تصویر\n"
        "/browse <url> — خلاصه صفحه\n"
        "/download <url> — دانلود فایل از URL (مسئولیت قانونی با شما است)\n"
        "ارسال عکس → آنالیز عکس\n"
        "هر پیام متنی → پاسخ Gemini"
    )

# ------------- image generation -------------
async def image_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prompt = " ".join(context.args).strip()
    if not prompt:
        await update.message.reply_text("استفاده: /image <توصیف تصویر>")
        return

    await update.message.reply_text("در حال ساخت تصویر... لطفا صبور باش.")
    # Prefer Replicate if token and lib available
    if REPLICATE_TOKEN and HAS_REPLICATE:
        try:
            client = replicate.Client(api_token=REPLICATE_TOKEN)
            # model and version depend on replicate model you choose; user may change:
            # example: stability-ai/stable-diffusion or sd-labels; here is a generic placeholder
            # NOTE: user should replace "model/version" with a valid replicate model version id.
            prediction = client.create("stability-ai/stable-diffusion", input={"prompt": prompt})
            # poll until output available
            while prediction.status not in ("succeeded", "failed"):
                prediction = client.get(prediction.id)
            if prediction.status == "succeeded":
                img_url = prediction.output[0]
                r = requests.get(img_url)
                await update.message.reply_photo(photo=io.BytesIO(r.content), caption=f"Prompt: {prompt}")
                return
        except Exception as e:
            logging.exception("Replicate image generation failed: %s", e)
            # fallthrough to try Gemini

    # Fallback: try Gemini image generation (may or may not be available depending on account)
    try:
        model = genai.GenerativeModel(GEMINI_MODEL)
        # attempt to ask Gemini to generate image and return inline data (this depends on API support)
        resp = model.generate_content([
            {"role": "user", "parts": [f"Generate a photorealistic image of: {prompt}"] }
        ])
        # try to extract inline image bytes if available
        try:
            # this parsing may vary with SDK response structure
            candidate = resp.candidates[0]
            parts = getattr(candidate, "content", {}).get("parts", [])
            # search parts for inline_data
            for p in parts:
                inline = p.get("inline_data") if isinstance(p, dict) else None
                if inline:
                    b64 = inline.get("data")
                    if b64:
                        img_bytes = base64.b64decode(b64)
                        await update.message.reply_photo(photo=io.BytesIO(img_bytes), caption=f"Prompt: {prompt}")
                        return
        except Exception:
            pass
        # if not returned binary, try to send text output (maybe url)
        text_out = getattr(resp, "text", str(resp))
        await update.message.reply_text("نتیجه از Gemini:\n" + str(text_out))
    except Exception as e:
        logging.exception("Image generation failed: %s", e)
        await update.message.reply_text(f"خطا در ساخت تصویر: {e}")

# ------------- photo analysis -------------
async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.photo:
        return
    await update.message.reply_text("در حال آنالیز تصویر...")

    photo = update.message.photo[-1]
    file = await photo.get_file()
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
        await file.download_to_drive(tf.name)
        tf_path = tf.name

    # send image bytes to Gemini for caption/analysis (if supported)
    try:
        model = genai.GenerativeModel(GEMINI_MODEL)
        with open(tf_path, "rb") as f:
            img_bytes = f.read()
            # try to use generate_content with image part -- SDK shapes vary
            resp = model.generate_content([
                {"role": "user", "parts": [
                    {"mime_type": "image/jpeg", "data": img_bytes},
                    "این تصویر را به فارسی توصیف کن و موارد مهم را بگو."
                ]}
            ])
        # try to extract text
        text = getattr(resp, "text", None)
        if not text:
            # fallback stringification
            text = str(resp)
        await update.message.reply_text(text)
    except Exception as e:
        logging.exception("photo analyze failed: %s", e)
        await update.message.reply_text("خطا در آنالیز تصویر: " + str(e))
    finally:
        try:
            os.remove(tf_path)
        except Exception:
            pass
    # ------------- browse -------------
async def browse_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("مثال: /browse https://example.com/article")
        return
    url = context.args[0]
    await update.message.reply_text("در حال دریافت و خلاصه‌سازی صفحه... (ممکن است چند ثانیه طول بکشد)")
    try:
        text = fetch_page_text(url)
        chunks = chunk_text(text)
        summaries = []
        for c in chunks:
            # create a short prompt for Gemini
            prompt = f"متن زیر را به فارسی خلاصه کن و ۵ نکتهٔ کلیدی آن را جدا کن:\n\n{c}"
            s = gemini_generate_text(prompt)
            summaries.append(s)
        final = "\n\n---\n\n".join(summaries)
        # if too long, trim
        if len(final) > 4000:
            final = final[:3900] + "\n\n[خلاصه طولانی‌تر حذف شد]"
        await update.message.reply_text(final)
    except Exception as e:
        logging.exception("browse failed: %s", e)
        await update.message.reply_text("خطا در خواندن صفحه: " + str(e))

# ------------- download -------------
async def download_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("مثال: /download https://example.com/file.mp3")
        return
    url = context.args[0]
    await update.message.reply_text("در حال دانلود فایل... لطفا صبور باش.")
    try:
        headers = {"User-Agent": "TelegramBot/1.0"}
        r = requests.get(url, headers=headers, stream=True, timeout=30)
        r.raise_for_status()
        content_type = r.headers.get("Content-Type", "")
        # simple safety: do not auto-download huge files; limit ~50MB for telegram
        size = int(r.headers.get("Content-Length") or 0)
        MAX = 50 * 1024 * 1024  # 50 MB
        if size and size > MAX:
            await update.message.reply_text("فایل خیلی بزرگ است (>50MB).")
            return
        with tempfile.NamedTemporaryFile(delete=False) as tf:
            for chunk in r.iter_content(1024 * 64):
                tf.write(chunk)
            path = tf.name
        # send based on content-type
        if "audio" in content_type or url.endswith((".mp3", ".m4a", ".wav")):
            await update.message.reply_audio(audio=open(path, "rb"))
        elif "image" in content_type or url.endswith((".jpg", ".jpeg", ".png", ".webp")):
            await update.message.reply_photo(photo=open(path, "rb"))
        else:
            await update.message.reply_document(document=open(path, "rb"))
        try:
            os.remove(path)
        except Exception:
            pass
    except Exception as e:
        logging.exception("download failed: %s", e)
        await update.message.reply_text("خطا در دانلود: " + str(e))

# ------------- fallback text chat (Gemini) -------------
async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_text = update.message.text
    await update.message.chat.send_action("typing")
    try:
        prompt = f"این پیامِ کاربرِ فارسی است. به فارسی مودبانه و مختصر پاسخ بده:\n\n{user_text}"
        resp = gemini_generate_text(prompt)
        # send text reply
        if resp:
            # trim if too long
            if len(resp) > 4000:
                resp = resp[:3900] + "\n\n[متن طولانی‌تر حذف شد]"
            await update.message.reply_text(resp)
        else:
            await update.message.reply_text("پاسخی دریافت نشد.")
    except Exception as e:
        logging.exception("text chat failed: %s", e)
        await update.message.reply_text("خطا در پاسخ‌دهی: " + str(e))

# ---------------- Main ----------------

def main():
    # start flask thread to open a port (so Render's port scan sees an open port)
    Thread(target=run_flask, daemon=True).start()

    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("image", image_cmd))
    app.add_handler(CommandHandler("browse", browse_cmd))
    app.add_handler(CommandHandler("download", download_cmd))
    app.add_handler(MessageHandler(filters.PHOTO, photo_handler))
    # fallback: text messages
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))

    logging.info("Bot starting...")
    app.run_polling()

if __name__ == "__main__":

    main()


