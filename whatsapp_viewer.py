#!/usr/bin/env python3
import argparse
import hashlib
import math
import os
import re
from html import escape
from datetime import datetime

AUDIO_EXTS = ("opus", "ogg", "mp3", "wav", "m4a")
IMAGE_EXTS = ("jpg", "jpeg", "png", "gif", "webp")

_LANG_NAMES = {
    "pt": "Portuguese", "en": "English", "es": "Spanish",
    "fr": "French", "de": "German", "it": "Italian",
    "ml": "Malayalam",
}

SUPPORTED_LANGS = set(_LANG_NAMES.keys())

# E.g.: "20/06/2025, 23:29 - John: Message"
MESSAGE_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{2,4}),?\s+(\d{1,2}:\d{2}(?:\s?[APMapm]{2})?)\s+-\s+(.*?):\s+(.*)"
)

# Bracketed WhatsApp exports (for example, iOS): [date, time] Sender: Message
BRACKET_MESSAGE_RE = re.compile(
    r"^\[([^,\]]+),\s*(\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APMapm]{2})?)\]\s+(.*?):\s+(.*)"
)

# E.g.: "20/06/2025, 23:29 - Messages and calls are end-to-end encrypted."
SYSTEM_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{2,4}),?\s+(\d{1,2}:\d{2}(?:\s?[APMapm]{2})?)\s+-\s+(.*)"
)

# Media/file extensions we handle
MEDIA_EXTS = (
    "jpg", "jpeg", "png", "gif",
    "mp4", "mov", "mkv", "webm",
    "opus", "ogg", "mp3", "wav", "m4a",
    "webp",
    "pdf",
    "was",
)


def parse_chat(chat_path):
    messages = []
    current = None

    with open(chat_path, "r", encoding="utf-8", errors="ignore") as f:
        for raw_line in f:
            line = raw_line.rstrip("\r\n")
            # WhatsApp exports may prefix records with invisible direction marks.
            match_line = line.lstrip("\u200e\u200f")

            m = BRACKET_MESSAGE_RE.match(match_line) or MESSAGE_RE.match(match_line)
            if m:
                date_str, time_str, sender, text = m.groups()
                current = {
                    "date": date_str.strip(),
                    "time": time_str.strip(),
                    "sender": sender.strip(),
                    "text": text,
                }
                messages.append(current)
            else:
                s = SYSTEM_RE.match(match_line)
                if s:
                    date_str, time_str, text = s.groups()
                    current = {
                        "date": date_str.strip(),
                        "time": time_str.strip(),
                        "sender": "",
                        "text": text,
                    }
                    messages.append(current)
                elif current is not None:
                    current["text"] += "\n" + line
                else:
                    current = {
                        "date": "",
                        "time": "",
                        "sender": "",
                        "text": line,
                    }
                    messages.append(current)

    return messages


def classify_media(filename):
    ext = filename.lower().rsplit(".", 1)[-1]
    if ext in ("jpg", "jpeg", "png", "gif", "webp"):
        return "image"
    if ext in ("mp4", "mov", "mkv", "webm"):
        return "video"
    if ext in ("opus", "ogg", "mp3", "wav", "m4a"):
        return "audio"
    if ext == "pdf":
        return "pdf"
    return "file"


def build_media_index(media_dir, output_html_path):
    """
    Build a map: lowercase_filename -> path_relative_to_output_HTML
    """
    index = {}
    output_dir = os.path.dirname(os.path.abspath(output_html_path)) or "."

    for root, _, files in os.walk(media_dir):
        for name in files:
            if "." not in name:
                continue
            ext = name.rsplit(".", 1)[-1].lower()
            if ext not in MEDIA_EXTS:
                continue
            key = name.lower()
            full_path = os.path.join(root, name)
            rel_path = os.path.relpath(full_path, output_dir).replace("\\", "/")
            index[key] = rel_path

    return index


def build_sender_classes(messages, me_name=None):
    """
    Assign 'sent' (right) or 'received' (left) to each sender.
    """
    sender_classes = {}

    if me_name:
        for msg in messages:
            s = msg["sender"]
            if not s:
                continue
            if s == me_name:
                sender_classes[s] = "sent"
            elif s not in sender_classes:
                sender_classes[s] = "received"
        return sender_classes

    first = None
    second = None
    for msg in messages:
        s = msg["sender"]
        if not s:
            continue
        if first is None:
            first = s
            sender_classes[s] = "received"
        elif second is None and s != first:
            second = s
            sender_classes[s] = "sent"
        elif s not in sender_classes:
            sender_classes[s] = "received"

    return sender_classes


def detect_language_from_text(text, fallback="pt"):
    from langdetect import detect

    if not text:
        return fallback

    sample = " ".join(
        chunk.strip()
        for chunk in re.split(r"\s+", text)
        if chunk.strip()
    )
    if len(sample) < 20:
        return fallback

    try:
        detected = detect(sample)
    except Exception:
        return fallback

    return detected if detected in SUPPORTED_LANGS else fallback


def detect_language(messages):
    texts = []
    for msg in messages:
        t = (msg["text"] or "").strip()
        if len(t) >= 20:
            texts.append(t)
        if len(" ".join(texts)) >= 4000:
            break

    if not texts:
        return "pt"

    return detect_language_from_text("\n".join(texts), fallback="pt")


def transcribe(audio_path, model, language, client):
    # WhatsApp .opus files are OGG-wrapped; send with .ogg extension for API compatibility
    filename = os.path.basename(audio_path)
    if filename.lower().endswith(".opus"):
        filename = filename[:-5] + ".ogg"
    with open(audio_path, "rb") as f:
        result = client.audio.transcriptions.create(
            model=model,
            file=(filename, f),
            language=language,
        )
    return result.text


def transcribe_audios(messages, media_dir, media_index, stt_model, language, limit,
                      backend="local", local_model_size="large-v3",
                      local_language=None):
    client = None
    local_model = None
    if backend == "local":
        from faster_whisper import WhisperModel
        print(f"Loading local Whisper model: {local_model_size} (CPU int8)...")
        try:
            local_model = WhisperModel(local_model_size, device="cpu", compute_type="int8")
        except Exception as e:
            print(f"ERROR loading local Whisper model: {e}")
            print("The model downloads on first use. If that download is blocked, fetch it with:")
            print("  hf download Systran/faster-whisper-large-v3 --local-dir .run/models/large-v3")
            print("Then rerun with --local-stt-model .run/models/large-v3")
            return
    else:
        from openai import OpenAI
        client = OpenAI()
    output_dir = os.path.dirname(os.path.abspath(
        os.path.join(media_dir, "output.html")
    )) or "."
    count = 0
    transcribed = 0
    for msg in messages:
        if limit is not None and count >= limit:
            break
        text = (msg["text"] or "").lower()
        for fname_lower, rel_path in media_index.items():
            if fname_lower not in text:
                continue
            ext = fname_lower.rsplit(".", 1)[-1]
            if ext not in AUDIO_EXTS:
                continue
            full_path = os.path.normpath(os.path.join(output_dir, rel_path))
            if not os.path.isfile(full_path):
                continue
            count += 1
            if limit is not None and count > limit:
                break
            txt_path = full_path + ".original.txt"
            if os.path.exists(txt_path):
                continue
            print(f"  Transcribing ({count}): {os.path.basename(full_path)}...")
            try:
                if backend == "local":
                    segments, _ = local_model.transcribe(
                        full_path, task="transcribe", beam_size=5,
                        language=local_language,
                    )
                    raw = "".join(segment.text for segment in segments).strip()
                else:
                    raw = transcribe(full_path, stt_model, language, client)
                with open(txt_path, "w", encoding="utf-8") as f:
                    f.write(raw)
                transcribed += 1
            except Exception as e:
                print(f"    ERROR transcribing {os.path.basename(full_path)}: {e}")
    print(f"{transcribed} audios transcribed ({count} considered).")


def correct_transcription(raw_text, context, model, client):
    response = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are a transcription corrector. You receive an automatic "
                    "speech-to-text transcription and the surrounding conversation "
                    "context. Your ONLY job is to fix words that the speech-to-text "
                    "model clearly misheard — for example, a word that sounds similar "
                    "but makes no sense in the conversation context. "
                    "NEVER change grammar, number agreement, verb conjugation, word "
                    "order, punctuation, slang, or informal language. NEVER remove "
                    "or add words. NEVER improve text quality. The speaker may speak "
                    "with grammatical errors — preserve them exactly. "
                    "If the transcription seems correct, return it unchanged. "
                    "Output ONLY the transcription, nothing else."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Conversation context (recent messages before this audio):\n"
                    f"---\n{context}\n---\n\n"
                    f"Transcription to correct:\n{raw_text}"
                ),
            },
        ],
    )
    return response.choices[0].message.content.strip()


def _highlight_diffs(original, corrected):
    import difflib
    orig_words = original.split()
    corr_words = corrected.split()
    sm = difflib.SequenceMatcher(None, orig_words, corr_words)
    orig_parts = []
    corr_parts = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            orig_parts.append(" ".join(orig_words[i1:i2]))
            corr_parts.append(" ".join(corr_words[j1:j2]))
        else:
            old = " ".join(orig_words[i1:i2])
            new = " ".join(corr_words[j1:j2])
            if old:
                orig_parts.append(f"\033[1m{old}\033[0m")
            if new:
                corr_parts.append(f"\033[1m{new}\033[0m")
    return " ".join(orig_parts), " ".join(corr_parts)


def correct_transcriptions(messages, media_dir, media_index, llm_model, limit,
                           interactive=False):
    from openai import OpenAI
    client = OpenAI()
    output_dir = os.path.dirname(os.path.abspath(
        os.path.join(media_dir, "output.html")
    )) or "."
    context_lines = []
    count = 0
    corrected = 0
    for msg in messages:
        if limit is not None and count >= limit:
            break
        text = (msg["text"] or "").lower()
        sender = msg["sender"] or ""
        found_audio = False
        for fname_lower, rel_path in media_index.items():
            if fname_lower not in text:
                continue
            ext = fname_lower.rsplit(".", 1)[-1]
            if ext not in AUDIO_EXTS:
                continue
            full_path = os.path.normpath(os.path.join(output_dir, rel_path))
            if not os.path.isfile(full_path):
                continue
            count += 1
            if limit is not None and count > limit:
                break
            found_audio = True
            corrected_path = full_path + ".txt"
            if os.path.isfile(corrected_path):
                continue
            original_path = full_path + ".original.txt"
            if not os.path.isfile(original_path):
                continue
            with open(original_path, "r", encoding="utf-8") as f:
                raw_text = f.read().strip()
            if not raw_text:
                continue
            context = "\n".join(context_lines[-20:])
            print(f"  Correcting ({count}): {os.path.basename(full_path)}...")
            try:
                fixed = correct_transcription(raw_text, context, llm_model, client)
                if interactive and fixed != raw_text:
                    orig_hl, corr_hl = _highlight_diffs(raw_text, fixed)
                    print(f"    Original:  {orig_hl}")
                    print(f"    Corrected: {corr_hl}")
                    choice = input("    Accept? [y]es / [N]o / [e]dit: ").strip().lower()
                    if choice == "y":
                        pass
                    elif choice == "e":
                        try:
                            from prompt_toolkit import prompt as pt_prompt
                            fixed = pt_prompt("    Edit: ", default=fixed).strip()
                        except ImportError:
                            fixed = input("    Edit: ").strip() or fixed
                    else:
                        print("    Skipped.")
                        context_lines.append(f"{sender}: [audio] {raw_text}")
                        continue
                with open(corrected_path, "w", encoding="utf-8") as f:
                    f.write(fixed)
                corrected += 1
            except Exception as e:
                print(f"    ERROR correcting {os.path.basename(full_path)}: {e}")
            # Add the transcription to context so subsequent audios benefit
            context_lines.append(f"{sender}: [audio] {raw_text}")
        if not found_audio:
            # Regular text message — add to context
            msg_text = msg["text"] or ""
            if msg_text.strip():
                context_lines.append(f"{sender}: {msg_text}")
    print(f"{corrected} transcriptions corrected ({count} considered).")


def describe_pdf(pdf_path, context, pdf_model, client, language="en"):
    """Generate a one-paragraph description of a PDF using LLM.

    Tries text extraction first (fast, cheap). Falls back to vision (page
    images) for scanned or image-only PDFs.
    """
    import fitz  # pymupdf
    import base64

    doc = fitz.open(pdf_path)

    full_text = ""
    for page in doc:
        full_text += page.get_text()

    if len(full_text.strip()) > 100:
        detected_language = detect_language_from_text(full_text, fallback=language)
        lang_name = _LANG_NAMES.get(detected_language, detected_language)
        system_prompt = (
            "You are a document analyst. You receive a document and recent conversation "
            "context. Write a single paragraph (3-5 sentences) summarizing the document's "
            "key information, focusing on what is most relevant given the conversation "
            f"context. Be factual and concise. Always write in {lang_name}. "
            "Output only the paragraph, nothing else."
        )
        # Text-based PDF: send extracted text
        response = client.chat.completions.create(
            model=pdf_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": (
                        f"Recent conversation context:\n---\n{context}\n---\n\n"
                        f"Document content:\n{full_text[:4000]}"
                    ),
                },
            ],
        )
    else:
        fallback_lang_name = _LANG_NAMES.get(language, language)
        system_prompt = (
            "You are a document analyst. You receive a document and recent conversation "
            "context. First infer the predominant language of the document from any visible "
            "text. If the document language is unclear, fall back to the conversation language. "
            "Write a single paragraph (3-5 sentences) summarizing the document's key "
            "information, focusing on what is most relevant given the conversation context. "
            f"If fallback is needed, use {fallback_lang_name}. Be factual and concise. "
            "Output only the paragraph, nothing else."
        )
        # Scanned/image PDF: render pages and use vision
        content = []
        for page_num in range(min(len(doc), 4)):
            page = doc[page_num]
            # Scale so the longest dimension is at most 1500px to stay within API limits
            rect = page.rect
            max_dim = max(rect.width, rect.height)
            scale = min(2.0, 1500 / max_dim) if max_dim > 0 else 1.0
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale))
            img_b64 = base64.b64encode(pix.tobytes("png")).decode()
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{img_b64}"},
            })
        content.append({
            "type": "text",
            "text": (
                f"Recent conversation context:\n---\n{context}\n---\n\n"
                "Describe this document in one paragraph."
            ),
        })
        response = client.chat.completions.create(
            model=pdf_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
        )

    doc.close()
    return response.choices[0].message.content.strip()


def describe_pdfs(messages, media_dir, media_index, pdf_model, limit, language="en"):
    """Generate and cache one-paragraph descriptions for all PDF files in the chat."""
    from openai import OpenAI
    client = OpenAI()
    output_dir = os.path.dirname(os.path.abspath(
        os.path.join(media_dir, "output.html")
    )) or "."
    context_lines = []
    count = 0
    described = 0
    for msg in messages:
        if limit is not None and count >= limit:
            break
        text = (msg["text"] or "").lower()
        sender = msg["sender"] or ""
        found_pdf = False
        for fname_lower, rel_path in media_index.items():
            if fname_lower not in text:
                continue
            if fname_lower.rsplit(".", 1)[-1] != "pdf":
                continue
            full_path = os.path.normpath(os.path.join(output_dir, rel_path))
            if not os.path.isfile(full_path):
                continue
            count += 1
            if limit is not None and count > limit:
                break
            found_pdf = True
            desc_path = full_path + ".txt"
            if os.path.isfile(desc_path):
                continue
            context = "\n".join(context_lines[-20:])
            print(f"  Describing ({count}): {os.path.basename(full_path)}...")
            try:
                desc = describe_pdf(full_path, context, pdf_model, client, language)
                with open(desc_path, "w", encoding="utf-8") as f:
                    f.write(desc)
                described += 1
            except Exception as e:
                print(f"    ERROR describing {os.path.basename(full_path)}: {e}")
        if not found_pdf:
            msg_text = msg["text"] or ""
            if msg_text.strip():
                context_lines.append(f"{sender}: {msg_text}")
    print(f"{described} PDFs described ({count} considered).")


def describe_image(image_path, context, image_model, client, language="en"):
    """Generate a one-paragraph description of an image using vision LLM."""
    import base64

    ext = image_path.lower().rsplit(".", 1)[-1]
    mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"

    with open(image_path, "rb") as f:
        img_b64 = base64.b64encode(f.read()).decode()

    lang_name = _LANG_NAMES.get(language, language)
    response = client.chat.completions.create(
        model=image_model,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an image analyst. You receive an image and recent conversation "
                    "context. Write a single paragraph (3-5 sentences) describing the image's "
                    "key content, focusing on what is most relevant given the conversation "
                    "context. If the image contains a document, form, or text, first infer the "
                    "predominant language from the visible text and write in that language. If "
                    "the image language is unclear or there is no visible text, fall back to the "
                    f"conversation language, which is {lang_name}. Extract the most important "
                    "information from the image when relevant. Be factual and concise. "
                    "Output only the paragraph, nothing else."
                ),
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{img_b64}"},
                    },
                    {
                        "type": "text",
                        "text": (
                            f"Recent conversation context:\n---\n{context}\n---\n\n"
                            "Describe this image in one paragraph."
                        ),
                    },
                ],
            },
        ],
    )
    return response.choices[0].message.content.strip()


def describe_images(messages, media_dir, media_index, image_model, limit, language="en"):
    """Generate and cache one-paragraph descriptions for all images in the chat."""
    from openai import OpenAI
    client = OpenAI()
    output_dir = os.path.dirname(os.path.abspath(
        os.path.join(media_dir, "output.html")
    )) or "."
    context_lines = []
    count = 0
    described = 0
    for msg in messages:
        if limit is not None and count >= limit:
            break
        text = (msg["text"] or "").lower()
        sender = msg["sender"] or ""
        found_image = False
        for fname_lower, rel_path in media_index.items():
            if fname_lower not in text:
                continue
            if fname_lower.rsplit(".", 1)[-1] not in IMAGE_EXTS:
                continue
            full_path = os.path.normpath(os.path.join(output_dir, rel_path))
            if not os.path.isfile(full_path):
                continue
            count += 1
            if limit is not None and count > limit:
                break
            found_image = True
            desc_path = full_path + ".txt"
            if os.path.isfile(desc_path):
                continue
            context = "\n".join(context_lines[-20:])
            print(f"  Describing ({count}): {os.path.basename(full_path)}...")
            try:
                desc = describe_image(full_path, context, image_model, client, language)
                with open(desc_path, "w", encoding="utf-8") as f:
                    f.write(desc)
                described += 1
            except Exception as e:
                print(f"    ERROR describing {os.path.basename(full_path)}: {e}")
        if not found_image:
            msg_text = msg["text"] or ""
            if msg_text.strip():
                context_lines.append(f"{sender}: {msg_text}")
    print(f"{described} images described ({count} considered).")


def load_transcriptions(media_dir, media_index, output_html_path):
    output_dir = os.path.dirname(os.path.abspath(output_html_path)) or "."
    transcriptions = {}

    for fname_lower, rel_path in media_index.items():
        ext = fname_lower.rsplit(".", 1)[-1]

        if ext in AUDIO_EXTS:
            full_path = os.path.normpath(os.path.join(output_dir, rel_path))
            # Prefer corrected (.txt) over original (.original.txt)
            corrected = full_path + ".txt"
            original = full_path + ".original.txt"
            txt_path = corrected if os.path.isfile(corrected) else original
            if os.path.isfile(txt_path):
                with open(txt_path, "r", encoding="utf-8") as f:
                    transcriptions[fname_lower] = f.read().strip()

        elif ext == "pdf" or ext in IMAGE_EXTS:
            full_path = os.path.normpath(os.path.join(output_dir, rel_path))
            desc_path = full_path + ".txt"
            if os.path.isfile(desc_path):
                with open(desc_path, "r", encoding="utf-8") as f:
                    transcriptions[fname_lower] = f.read().strip()

    return transcriptions


def build_message_ids(messages):
    """
    Build stable DOM ids for each message based on a content hash.

    Duplicate messages with the exact same canonical content get a numeric suffix
    to keep ids unique within the document.
    """
    ids = []
    seen = {}

    for msg in messages:
        canonical = "\n".join([
            msg.get("date", ""),
            msg.get("time", ""),
            msg.get("sender", ""),
            msg.get("text", ""),
        ])
        digest = hashlib.sha1(canonical.encode("utf-8")).hexdigest()[:12]
        seen[digest] = seen.get(digest, 0) + 1

        message_id = f"msg-{digest}"
        if seen[digest] > 1:
            message_id = f"{message_id}-{seen[digest]}"

        ids.append(message_id)

    return ids


def format_export_date(date_text):
    """Convert Gregorian and Japanese Reiwa year labels to a readable date."""
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/R(\d+)", date_text, re.IGNORECASE)
    if match:
        month, day, reiwa_year = map(int, match.groups())
        return f"{month}/{day}/{2018 + reiwa_year}"
    return date_text


def format_duration(seconds):
    if not seconds or seconds <= 0 or not math.isfinite(seconds):
        return "0:00"
    total = max(0, int(round(seconds)))
    m, s = divmod(total, 60)
    return f"{m}:{s:02d}"


def extract_audio_metadata(audio_path, bar_count=38):
    """Return (duration_seconds, waveform_heights_pct) for an audio file."""
    fallback_bars = [
        24, 42, 68, 52, 84, 60, 38, 76, 92, 56,
        34, 62, 80, 48, 28, 54, 74, 90, 64, 40,
        58, 86, 66, 36, 50, 78, 94, 62, 44, 70,
        56, 32, 64, 82, 48, 30, 52, 26,
    ]
    if bar_count != len(fallback_bars):
        fallback_bars = [
            fallback_bars[int(i * len(fallback_bars) / bar_count)]
            for i in range(bar_count)
        ]
    try:
        import av
    except ImportError:
        return 0.0, fallback_bars

    try:
        container = av.open(audio_path)
        try:
            duration = float(container.duration) / av.time_base if container.duration else 0.0
            stream = next((s for s in container.streams if s.type == "audio"), None)
            if stream is None:
                return duration, fallback_bars

            samples = []
            for frame in container.decode(stream):
                arr = frame.to_ndarray()
                # Average across channels if multi-channel
                if arr.ndim > 1:
                    if arr.shape[0] <= 8:
                        mono = arr.astype("float32").mean(axis=0)
                    else:
                        mono = arr.astype("float32").mean(axis=1)
                else:
                    mono = arr.astype("float32")
                if mono.size:
                    samples.append(mono)

            if not samples:
                return duration, fallback_bars

            import numpy as np
            signal = np.concatenate(samples)
            if signal.size == 0:
                return duration, fallback_bars

            # Normalize dtype range if integer PCM
            max_abs = float(np.max(np.abs(signal)))
            if max_abs > 0:
                signal = signal / max_abs

            if duration <= 0 and stream.rate:
                duration = signal.size / float(stream.rate)

            chunks = np.array_split(signal, bar_count)
            rms = [float(np.sqrt(np.mean(c * c))) if c.size else 0.0 for c in chunks]
            peak = max(rms) if rms else 0.0
            if peak <= 0:
                return duration, fallback_bars

            # Scale to 16%..100% with gentle compression so quiet speech stays visible
            bars = []
            for val in rms:
                norm = (val / peak) ** 0.72
                bars.append(max(16, min(100, int(round(16 + norm * 84)))))
            return duration, bars
        finally:
            container.close()
    except Exception:
        return 0.0, fallback_bars


def render_message_html(msg, message_id, media_index, sender_classes,
                        transcriptions=None, output_dir="."):
    sender = msg["sender"]
    sender_class = sender_classes.get(sender, "received")
    text = msg["text"] or ""

    lower_text = text.lower()
    attached_files = []

    # Keep the exported message text intact, while adding clickable media previews.
    for fname_lower in media_index.keys():
        if fname_lower in lower_text:
            attached_files.append(fname_lower)

    display_text = re.sub(r"\s*<attached:\s*[^>]+>", "", text, flags=re.IGNORECASE).strip()
    parts = []
    if display_text:
        parts.append(f'<div class="message-text">{escape(display_text)}</div>')
    for fname_lower in attached_files:
        rel_path = media_index[fname_lower]
        filename = os.path.basename(rel_path.replace("\\", "/"))
        media_type = classify_media(filename)
        src = escape(rel_path)
        attachment_classes = "attachment"
        if media_type == "image":
            preview = (
                f'<a href="{src}" target="_blank" rel="noopener">'
                f'<img src="{src}" loading="eager" alt="Attachment: {escape(filename)}" /></a>'
            )
        elif media_type == "video":
            preview = (
                f'<video controls preload="metadata"><source src="{src}">'
                'Your browser does not support video.</video>'
            )
        elif media_type == "audio":
            attachment_classes = "attachment attachment-audio"
            audio_id = f"voice-{message_id}-{len(parts)}"
            audio_full_path = os.path.normpath(os.path.join(output_dir, rel_path))
            duration_s, bars = extract_audio_metadata(audio_full_path)
            duration_label = format_duration(duration_s)
            bars_html = "".join(
                f'<span class="wf-bar" style="height:{h}%"></span>' for h in bars
            )
            avatar_letter = escape((sender[:1] if sender else "U").upper())
            play_svg = (
                '<svg class="icon-play" viewBox="0 0 24 24" aria-hidden="true">'
                '<path d="M8 5.14v13.72c0 .79.87 1.27 1.54.84l10.8-6.86a1 1 0 0 0 0-1.68L9.54 4.3A1 1 0 0 0 8 5.14z"/>'
                '</svg>'
            )
            pause_svg = (
                '<svg class="icon-pause" viewBox="0 0 24 24" aria-hidden="true">'
                '<path d="M7 5h3.5v14H7V5zm6.5 0H17v14h-3.5V5z"/>'
                '</svg>'
            )
            mic_svg = (
                '<svg class="voice-mic-icon" viewBox="0 0 24 24" aria-hidden="true">'
                '<path d="M12 14a3 3 0 0 0 3-3V6a3 3 0 1 0-6 0v5a3 3 0 0 0 3 3zm5-3a1 1 0 1 0-2 0 3 3 0 0 1-6 0 1 1 0 1 0-2 0 5 5 0 0 0 4 4.9V19H9a1 1 0 1 0 0 2h6a1 1 0 1 0 0-2h-2v-3.1A5 5 0 0 0 17 11z"/>'
                '</svg>'
            )
            preview = (
                f'<div class="voice-note" data-duration="{duration_s:.3f}" data-duration-label="{duration_label}">'
                f'<button class="voice-play" type="button" data-audio="{audio_id}" aria-label="Play voice message">'
                f'{play_svg}{pause_svg}</button>'
                f'<div class="voice-main">'
                f'<div class="voice-waveform-wrap">'
                f'<div class="voice-waveform">{bars_html}</div>'
                f'<span class="voice-dot"></span>'
                f'<input class="voice-seek" type="range" min="0" max="1000" value="0" aria-label="Voice message position">'
                f'</div>'
                f'<div class="voice-submeta"><span class="voice-time">{duration_label}</span>'
                f'<span class="voice-time-static">{duration_label}</span></div>'
                f'</div>'
                f'<div class="voice-avatar-wrap">'
                f'<div class="voice-avatar">{avatar_letter}</div>'
                f'<span class="voice-mic-badge">{mic_svg}</span>'
                f'</div>'
                f'<audio id="{audio_id}" class="voice-audio" preload="metadata" src="{src}"></audio>'
                f'</div>'
            )
        elif media_type == "pdf":
            preview = (
                f'<a class="file-card" href="{src}" target="_blank" rel="noopener">'
                f'<span class="file-icon pdf-icon">PDF</span><span class="file-name">{escape(filename)}</span></a>'
            )
        else:
            preview = (
                f'<a class="file-card" href="{src}" download>'
                f'<span class="file-icon">FILE</span><span class="file-name">{escape(filename)}</span></a>'
            )
        parts.append(f'<div class="{attachment_classes}">{preview}')
        if transcriptions and fname_lower in transcriptions:
            parts.append(
                '<div class="transcription"><span class="transcript-label">'
                'Automated transcript · verify against original audio</span>'
                f'<div class="transcript-text">{escape(transcriptions[fname_lower])}</div></div>'
            )
        parts.append('</div>')
    content_html = "".join(parts)

    timestamp = f"{escape(format_export_date(msg['date']))} {escape(msg['time'])}".strip()
    clean_event_text = re.sub(r"[\u200e\u200f\u202a-\u202e]", "", display_text).strip()
    call_match = re.fullmatch(
        r"(Call failed|Voice call|Video call|Missed voice call|Missed video call)"
        r"(?:\s*,\s*(Try again|No answer|Declined|Answered|Busy|Cancelled|\d+\s*(?:sec|min|hr|s|m|h).*))?",
        clean_event_text,
        flags=re.IGNORECASE,
    )
    if call_match and not attached_files:
        call_title = call_match.group(1)
        call_sub = call_match.group(2) or ""
        is_video = "video" in call_title.lower()
        is_failed = any(k in (call_title + " " + call_sub).lower() for k in ("failed", "missed", "no answer", "declined", "busy"))
        icon_svg = (
            '<svg viewBox="0 0 24 24" aria-hidden="true">'
            '<path d="M17 10.5V7a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3.5l4 4v-11l-4 4z"/>'
            '</svg>'
            if is_video
            else '<svg viewBox="0 0 24 24" aria-hidden="true">'
                 '<path d="M6.62 10.79a15.05 15.05 0 0 0 6.59 6.59l2.2-2.2a1 1 0 0 1 1.01-.24c1.12.37 2.33.57 3.58.57a1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.58a1 1 0 0 1-.25 1.01l-2.2 2.2z"/>'
                 '</svg>'
        )
        icon_state_cls = "call-icon-failed" if is_failed else "call-icon-ok"
        sub_html = f'<span class="call-sub">{escape(call_sub)}</span>' if call_sub else ""
        return f"""
    <div class="message {sender_class} call-message" id="{message_id}">
        <div class="bubble call-bubble">
            <div class="call-card">
                <div class="call-icon {icon_state_cls}">{icon_svg}</div>
                <div class="call-info">
                    <span class="call-title">{escape(call_title)}</span>
                    {sub_html}
                </div>
                <div class="call-meta">
                    <span class="time">{timestamp}</span>
                    <a class="permalink" href="#{message_id}" title="Link to this call">#</a>
                </div>
            </div>
        </div>
    </div>
    """

    deleted_match = re.fullmatch(
        r"(You deleted this message|This message was deleted)\.?",
        clean_event_text,
        flags=re.IGNORECASE,
    )
    if deleted_match and not attached_files:
        deleted_label = deleted_match.group(1)
        ban_svg = (
            '<svg class="deleted-icon" viewBox="0 0 24 24" aria-hidden="true">'
            '<circle cx="12" cy="12" r="9.2" fill="none" stroke="currentColor" stroke-width="2"/>'
            '<line x1="5.6" y1="5.6" x2="18.4" y2="18.4" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>'
            '</svg>'
        )
        return f"""
    <div class="message {sender_class} deleted-message" id="{message_id}">
        <div class="bubble deleted-bubble">
            <div class="deleted-row">
                {ban_svg}
                <span class="deleted-text">{escape(deleted_label)}</span>
                <span class="deleted-time">{timestamp}</span>
                <a class="permalink" href="#{message_id}" title="Link to this message">#</a>
            </div>
        </div>
    </div>
    """

    ticks_html = (
        '<span class="read-ticks" aria-hidden="true">'
        '<svg viewBox="0 0 18 11"><path d="M11.6 1.2 5.4 7.4 2.7 4.7 1.6 5.8l3.8 3.8 7.3-7.3-1.1-1.1zm4.8 0-6.2 6.2-1.1-1.1-1.1 1.1 2.2 2.2 7.3-7.3-1.1-1.1z"/></svg>'
        '</span>'
        if sender_class == "sent"
        else ""
    )

    return f"""
    <div class="message {sender_class}" id="{message_id}">
        <div class="bubble">
            <div class="meta">
                    <span class="sender">{escape(sender) if sender else "System"}</span>
                <span class="meta-right">
                    <span class="time">{timestamp}</span>{ticks_html}
                    <a class="permalink" href="#{message_id}" title="Link to this message">#</a>
                </span>
            </div>
            <div class="text">
                {content_html}
            </div>
        </div>
    </div>
    """


def generate_html(messages, media_index, output_path, me_name=None, transcriptions=None,
                  chat_title="WhatsApp chat"):
    sender_classes = build_sender_classes(messages, me_name=me_name)
    message_ids = build_message_ids(messages)
    output_dir = os.path.dirname(os.path.abspath(output_path)) or "."

    doodle_svg = (
        "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='220' height='220' viewBox='0 0 220 220'%3E"
        "%3Cg fill='none' stroke='%23ffffff' stroke-opacity='0.045' stroke-width='1.4' stroke-linecap='round' stroke-linejoin='round'%3E"
        "%3Ccircle cx='34' cy='34' r='11'/%3E%3Ccircle cx='30' cy='31' r='1.2'/%3E%3Ccircle cx='38' cy='31' r='1.2'/%3E%3Cpath d='M29 38c2 2.5 8 2.5 10 0'/%3E"
        "%3Cpath d='M92 22h22v16H98l-6 5z'/%3E%3Cpath d='M156 26l4 8 9 1-6.5 6 1.5 9-8-4.5-8 4.5 1.5-9-6.5-6 9-1z'/%3E"
        "%3Crect x='24' y='88' width='18' height='26' rx='3'/%3E%3Ccircle cx='33' cy='108' r='1.2'/%3E"
        "%3Cpath d='M96 96c0-7 10-7 10 0 0 5-10 11-10 11s-10-6-10-11c0-7 10-7 10 0z'/%3E"
        "%3Cpath d='M156 88c7 0 12 5 12 12s-5 12-12 12-12-5-12-12 5-12 12-12zm0 5v7l5 3'/%3E"
        "%3Cpath d='M196 92v18m0-18l8-2v16m-8 4a3 3 0 1 1-6 0 3 3 0 0 1 6 0zm8-4a3 3 0 1 1-6 0 3 3 0 0 1 6 0z'/%3E"
        "%3Cpath d='M30 164c0-9 18-9 18 0v8c0 5-4 8-9 8s-9-3-9-8v-8z'/%3E%3Cpath d='M35 162v-4m8 4v-4'/%3E"
        "%3Cpath d='M92 158h24l-3 18H95z'/%3E%3Cpath d='M98 158v-4a6 6 0 0 1 12 0v4'/%3E"
        "%3Cpath d='M152 166l6-12 6 12m-10-4h8'/%3E%3Ccircle cx='192' cy='168' r='10'/%3E%3Cpath d='M187 168h10m-5-5v10'/%3E"
        "%3Cpath d='M58 64l6 6m0-6l-6 6M134 62l5-5 5 5M196 42h14m-7-7v14M66 134h12m-6-6v12M128 134l8-8 8 8-8 8zM66 196l4-8 4 8zM136 196c4-4 8-4 12 0'/%3E"
        "%3C/g%3E%3C/svg%3E"
    )

    css = f"""
    :root {{
        color-scheme: dark;
        font-family: "Segoe UI", "Helvetica Neue", Helvetica, Arial, "Noto Sans Malayalam", "Nirmala UI", "Kartika", sans-serif;
    }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; color: #e9edef; background: #0b0e11; font-size: 14.2px; }}
    .chat-container {{ max-width: 1120px; margin: 0 auto; min-height: 100vh; display: flex; flex-direction: column; background: #0b141a; box-shadow: 0 0 36px rgba(0, 0, 0, .55); }}
    .chat-header {{ position: sticky; top: 0; z-index: 10; min-height: 60px; display: flex; align-items: center; gap: 14px; padding: 8px 18px; color: #e9edef; background: #161717; border-bottom: 1px solid #262929; }}
    .avatar {{ width: 40px; height: 40px; flex: 0 0 40px; display: grid; place-items: center; border-radius: 50%; color: #e9edef; background: #2a3942; font-size: 15px; font-weight: 600; }}
    .chat-heading {{ min-width: 0; }}
    .chat-title {{ font-size: 16px; font-weight: 600; line-height: 1.25; color: #e9edef; overflow-wrap: anywhere; }}
    .chat-subtitle {{ margin-top: 1px; color: #8696a0; font-size: 11.5px; }}
    .header-spacer {{ flex: 1; }}
    .header-actions {{ display: flex; align-items: center; gap: 6px; color: #e9edef; }}
    .header-icon {{ width: 38px; height: 38px; display: grid; place-items: center; border-radius: 50%; color: #e9edef; opacity: .92; }}
    .header-icon svg {{ width: 22px; height: 22px; fill: currentColor; }}
    .evidence-note {{ margin: 10px auto 0; max-width: 820px; padding: 6px 12px; border: 1px solid rgba(255,255,255,.07); border-radius: 8px; background: rgba(24, 34, 41, .86); color: #8696a0; font-size: 11px; line-height: 1.35; text-align: center; }}
    .chat-body {{ flex: 1; padding: 14px clamp(14px, 4vw, 52px) 22px; background-color: #0b141a; background-image: url("{doodle_svg}"); background-repeat: repeat; background-size: 220px 220px; }}
    .day-divider {{ display: flex; justify-content: center; margin: 14px 0 10px; scroll-margin-top: 76px; }}
    .day-divider span {{ padding: 5px 12px; border-radius: 999px; color: #e9edef; background: #1d2428; box-shadow: 0 1px .5px rgba(0,0,0,.35); font-size: 11.5px; font-weight: 500; }}
    .message {{ display: flex; margin: 0 0 4px; scroll-margin-top: 76px; }}
    .message.sent {{ justify-content: flex-end; }}
    .message.received {{ justify-content: flex-start; }}
    .bubble {{ position: relative; max-width: min(72%, 640px); min-width: 120px; padding: 6px 9px 7px; border-radius: 8px; background: #202c33; color: #e9edef; box-shadow: 0 1px .5px rgba(0,0,0,.35); }}
    .message.received .bubble {{ border-top-left-radius: 2px; }}
    .message.received .bubble::before {{ content: ""; position: absolute; top: 0; left: -7px; width: 0; height: 0; border-top: 0 solid transparent; border-right: 8px solid #202c33; border-bottom: 9px solid transparent; }}
    .message.sent .bubble {{ background: #005c4b; border-top-right-radius: 2px; }}
    .message.sent .bubble::before {{ content: ""; position: absolute; top: 0; right: -7px; width: 0; height: 0; border-top: 0 solid transparent; border-left: 8px solid #005c4b; border-bottom: 9px solid transparent; }}
    .meta {{ display: flex; align-items: center; justify-content: space-between; gap: 14px; margin-bottom: 2px; color: #8696a0; font-size: 11px; }}
    .sender {{ color: #53bdeb; font-weight: 600; overflow-wrap: anywhere; font-size: 12px; }}
    .message.sent .sender {{ color: #a7e3d4; font-weight: 600; font-size: 11.5px; }}
    .meta-right {{ display: flex; align-items: center; flex: 0 0 auto; gap: 4px; }}
    .time {{ white-space: nowrap; font-size: 10.5px; color: rgba(233, 237, 239, .62); }}
    .read-ticks {{ display: inline-flex; align-items: center; margin-left: 1px; color: #53bdeb; }}
    .read-ticks svg {{ width: 15px; height: 10px; fill: currentColor; }}
    .permalink {{ color: rgba(233, 237, 239, .35); opacity: 0; text-decoration: none; font-weight: 700; margin-left: 2px; }}
    .message:hover .permalink, .message:target .permalink {{ opacity: 1; }}
    .message-text {{ white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.38; color: #e9edef; }}
    .message:target .bubble {{ outline: 2px solid rgba(83, 189, 235, .55); box-shadow: 0 0 0 4px rgba(83, 189, 235, .14); }}
    .attachment {{ margin-top: 5px; padding-top: 5px; border-top: 1px solid rgba(255, 255, 255, .08); }}
    .attachment.attachment-audio {{ margin-top: 2px; padding-top: 2px; border-top: 0; }}
    .attachment img {{ display: block; max-width: min(360px, 100%); max-height: 480px; border-radius: 6px; object-fit: contain; }}
    .attachment video {{ display: block; width: min(400px, 100%); max-width: 100%; border-radius: 6px; }}

    /* Authentic WhatsApp dark-mode voice note player */
    .voice-note {{ display: flex; align-items: center; gap: 10px; width: min(336px, 100%); min-width: 268px; padding: 6px 4px 2px 0; background: transparent; }}
    .voice-play {{ width: 34px; height: 34px; flex: 0 0 34px; display: grid; place-items: center; padding: 0; border: 0; border-radius: 50%; background: transparent; color: #aebac1; cursor: pointer; transition: color .15s ease, background .15s ease; }}
    .voice-play:hover {{ color: #e9edef; background: rgba(255, 255, 255, .08); }}
    .voice-play svg {{ width: 26px; height: 26px; fill: currentColor; }}
    .voice-play .icon-pause {{ display: none; }}
    .voice-note.is-playing .voice-play .icon-play {{ display: none; }}
    .voice-note.is-playing .voice-play .icon-pause {{ display: block; }}
    .voice-main {{ flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; padding-top: 6px; }}
    .voice-waveform-wrap {{ position: relative; height: 28px; display: flex; align-items: center; }}
    .voice-waveform {{ width: 100%; height: 26px; display: flex; align-items: center; justify-content: space-between; gap: 2px; }}
    .wf-bar {{ flex: 1 1 2px; max-width: 3px; min-height: 3px; border-radius: 2px; background: #4f6069; transition: background-color .08s linear; }}
    .message.sent .wf-bar {{ background: #3b8073; }}
    .wf-bar.is-played {{ background: #53bdeb; }}
    .message.sent .wf-bar.is-played {{ background: #53bdeb; }}
    .voice-dot {{ position: absolute; left: 0%; top: 50%; width: 11px; height: 11px; transform: translate(-50%, -50%); border-radius: 50%; background: #53bdeb; box-shadow: 0 1px 2px rgba(0,0,0,.35); pointer-events: none; }}
    .voice-seek {{ position: absolute; inset: -6px 0; width: 100%; margin: 0; opacity: 0; cursor: pointer; }}
    .voice-submeta {{ display: flex; align-items: center; justify-content: space-between; color: rgba(233, 237, 239, .62); font-size: 11px; font-variant-numeric: tabular-nums; line-height: 1.1; }}
    .voice-time-static {{ display: none; }}
    .voice-avatar-wrap {{ position: relative; width: 46px; height: 46px; flex: 0 0 46px; margin-left: 2px; }}
    .voice-avatar {{ width: 46px; height: 46px; display: grid; place-items: center; border-radius: 50%; color: #e9edef; background: #37474f; font-size: 18px; font-weight: 500; }}
    .message.sent .voice-avatar {{ background: #1c7c68; }}
    .voice-mic-badge {{ position: absolute; left: -4px; bottom: -1px; width: 20px; height: 20px; display: grid; place-items: center; border-radius: 50%; background: #202c33; }}
    .message.sent .voice-mic-badge {{ background: #005c4b; }}
    .voice-mic-icon {{ width: 15px; height: 15px; fill: #53bdeb; }}
    .voice-audio {{ display: none; }}

    .file-card {{ display: flex; align-items: center; gap: 11px; min-width: min(300px, 100%); padding: 9px 11px; border: 1px solid rgba(255, 255, 255, .07); border-radius: 7.5px; color: #e9edef; background: rgba(0, 0, 0, .2); text-decoration: none; }}
    .call-bubble {{ padding: 6px 8px; min-width: 245px; }}
    .call-card {{ display: flex; align-items: center; gap: 11px; padding: 7px 10px; border-radius: 7px; background: rgba(0, 0, 0, .2); }}
    .call-icon {{ width: 38px; height: 38px; flex: 0 0 38px; display: grid; place-items: center; border-radius: 50%; background: rgba(255, 255, 255, .08); color: #e9edef; }}
    .call-icon svg {{ width: 19px; height: 19px; fill: currentColor; }}
    .call-icon-failed {{ color: #f15c6d; background: rgba(241, 92, 109, .14); }}
    .call-icon-ok {{ color: #00a884; background: rgba(0, 168, 132, .16); }}
    .call-info {{ flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }}
    .call-title {{ font-size: 13.5px; font-weight: 600; color: #e9edef; line-height: 1.25; }}
    .call-sub {{ font-size: 11.5px; color: #aebac1; line-height: 1.2; }}
    .call-meta {{ align-self: flex-end; display: flex; align-items: center; gap: 3px; margin-left: 6px; }}
    .deleted-bubble {{ padding: 7px 10px 6px 11px; min-width: 0; }}
    .deleted-row {{ display: flex; align-items: center; gap: 7px; color: rgba(233, 237, 239, .62); }}
    .deleted-icon {{ width: 17px; height: 17px; flex: 0 0 17px; opacity: .78; }}
    .deleted-text {{ font-style: italic; font-size: 13.8px; line-height: 1.3; color: rgba(233, 237, 239, .7); }}
    .deleted-time {{ align-self: flex-end; margin-left: 8px; margin-bottom: -2px; font-size: 10.5px; color: rgba(233, 237, 239, .58); white-space: nowrap; }}
    .message.sent .file-card {{ background: rgba(0, 0, 0, .22); }}
    .file-icon {{ display: grid; place-items: center; width: 38px; height: 42px; flex: 0 0 38px; border-radius: 6px; color: #e9edef; background: #2a3942; font-size: 10px; font-weight: 800; }}
    .pdf-icon {{ color: #ffb4ab; background: #602521; }}
    .file-name {{ overflow-wrap: anywhere; font-size: 13px; font-weight: 600; color: #e9edef; }}
    .transcription {{ margin-top: 7px; padding: 7px 10px; border-left: 3px solid #00a884; border-radius: 4px; background: rgba(0, 0, 0, .2); white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.5; font-size: 13.5px; color: #e9edef; }}
    .message.received .transcription {{ border-left-color: #53bdeb; background: rgba(0, 0, 0, .22); }}
    .transcript-label {{ display: block; margin-bottom: 3px; color: #8696a0; font-size: 9.5px; font-style: normal; font-weight: 700; letter-spacing: .05em; text-transform: uppercase; }}
    .transcript-text {{ font-family: "Noto Sans Malayalam", "Nirmala UI", "Kartika", "Segoe UI", sans-serif; color: #e9edef; }}

    /* Dead-duplicate WhatsApp dark mode message input bar */
    .chat-composer {{ position: sticky; bottom: 0; z-index: 10; display: flex; align-items: center; gap: 8px; padding: 8px 10px 10px; background: transparent; }}
    .composer-pill {{ flex: 1; min-width: 0; display: flex; align-items: center; gap: 12px; height: 48px; padding: 0 14px 0 13px; border-radius: 24px; background: #1f272a; box-shadow: 0 1px 3px rgba(0, 0, 0, .35); }}
    .composer-icon {{ width: 26px; height: 26px; flex: 0 0 26px; display: grid; place-items: center; color: #8b989f; }}
    .composer-icon svg {{ width: 24px; height: 24px; display: block; }}
    .composer-placeholder {{ flex: 1; min-width: 0; color: #8b989f; font-size: 16.5px; font-weight: 400; letter-spacing: .01em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .composer-right-icons {{ display: flex; align-items: center; gap: 16px; flex: 0 0 auto; }}
    .composer-mic-btn {{ width: 48px; height: 48px; flex: 0 0 48px; display: grid; place-items: center; border-radius: 50%; background: #21c063; color: #0b141a; box-shadow: 0 1px 3px rgba(0, 0, 0, .4); }}
    .composer-mic-btn svg {{ width: 24px; height: 24px; fill: currentColor; }}
    @media (max-width: 640px) {{ .chat-container {{ width: 100%; }} .chat-header {{ min-height: 56px; padding: 8px 12px; }} .header-icon {{ width: 32px; height: 32px; }} .header-icon svg {{ width: 20px; height: 20px; }} .chat-body {{ padding: 12px 10px 14px; }} .bubble {{ max-width: 88%; min-width: 100px; }} .chat-composer {{ padding: 6px 8px 8px; gap: 6px; }} .composer-pill {{ height: 46px; gap: 10px; padding: 0 13px 0 11px; }} .composer-right-icons {{ gap: 13px; }} .composer-mic-btn {{ width: 46px; height: 46px; flex: 0 0 46px; }} }}
    @media print {{
        @page {{ size: A4; margin: 8mm; }}
        * {{ print-color-adjust: exact !important; -webkit-print-color-adjust: exact !important; }}
        body {{ background: #0b141a !important; }}
        .chat-container {{ max-width: none; box-shadow: none; }}
        .chat-header {{ position: static; padding: 8px 14px; }}
        .chat-body {{ padding: 10px 16px 14px; }}
        .evidence-note {{ margin: 8px 14px 0; max-width: none; }}
        .message {{ break-inside: avoid; page-break-inside: avoid; }}
        .day-divider {{ break-after: avoid; page-break-after: avoid; }}
        .chat-composer {{ position: static; background: #0b141a !important; background-image: none; break-inside: avoid; page-break-inside: avoid; }}
        .permalink {{ display: none; }}
        .voice-note {{ width: 320px; max-width: 100%; }}
        .voice-seek {{ display: none; }}
        .voice-time {{ display: none; }}
        .voice-time-static {{ display: inline; }}
        audio, video {{ max-width: 100%; }}
    }}
    """

    messages_html = []
    previous_date = None
    for msg, message_id in zip(messages, message_ids):
        current_date = format_export_date(msg.get("date", ""))
        if current_date and current_date != previous_date:
            messages_html.append(
                f'<div class="day-divider"><span>{escape(current_date)}</span></div>'
            )
        previous_date = current_date
        messages_html.append(
            render_message_html(
                msg, message_id, media_index, sender_classes,
                transcriptions=transcriptions, output_dir=output_dir,
            )
        )
    body_html = "\n".join(messages_html)

    title = f"{chat_title} - WhatsApp export"
    evidence_note = (
        f"Local rendering of the provided WhatsApp export · {len(messages)} messages · "
        f"{len(media_index)} indexed media files. Exported message text and timestamps "
        "are shown as provided; media links open the extracted original files. "
        "Automated transcripts are labeled separately."
    )

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8" />
    <title>{escape(title)}</title>
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <style>
    {css}
    </style>
</head>
<body>
    <div class="chat-container">
        <div class="chat-header">
            <div class="avatar">{escape((chat_title[:1] or "W").upper())}</div>
            <div class="chat-heading">
                <div class="chat-title">{escape(chat_title)}</div>
                <div class="chat-subtitle">WhatsApp conversation export</div>
            </div>
            <div class="header-spacer"></div>
            <div class="header-actions" aria-hidden="true">
                <span class="header-icon">
                    <svg viewBox="0 0 24 24"><path d="M17 10.5V7a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3.5l4 4v-11l-4 4zM15 17H5V7h10v10z"/></svg>
                </span>
                <span class="header-icon">
                    <svg viewBox="0 0 24 24"><path d="M6.62 10.79a15.05 15.05 0 0 0 6.59 6.59l2.2-2.2a1 1 0 0 1 1.01-.24c1.12.37 2.33.57 3.58.57a1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.58a1 1 0 0 1-.25 1.01l-2.2 2.2z"/></svg>
                </span>
                <span class="header-icon">
                    <svg viewBox="0 0 24 24"><path d="M15.5 14h-.79l-.28-.27A6.47 6.47 0 0 0 16 9.5 6.5 6.5 0 1 0 9.5 16c1.61 0 3.09-.59 4.23-1.57l.27.28v.79l5 4.99L20.49 19l-4.99-5zm-6 0C7.01 14 5 11.99 5 9.5S7.01 5 9.5 5 14 7.01 14 9.5 11.99 14 9.5 14z"/></svg>
                </span>
                <span class="header-icon">
                    <svg viewBox="0 0 24 24"><path d="M12 8a2 2 0 1 0 0-4 2 2 0 0 0 0 4zm0 2a2 2 0 1 0 0 4 2 2 0 0 0 0-4zm0 6a2 2 0 1 0 0 4 2 2 0 0 0 0-4z"/></svg>
                </span>
            </div>
        </div>
        <div class="evidence-note">{escape(evidence_note)}</div>
        <div class="chat-body">
            {body_html}
        </div>
        <div class="chat-composer" aria-label="Message input bar (read-only export)">
            <div class="composer-pill">
                <span class="composer-icon" aria-hidden="true">
                    <svg viewBox="0 0 24 24" fill="none">
                        <path d="M8.5 3.5h7a5 5 0 0 1 5 5v4.3a2.4 2.4 0 0 1-.7 1.7l-5.3 5.3a2.4 2.4 0 0 1-1.7.7H8.5a5 5 0 0 1-5-5v-7a5 5 0 0 1 5-5Z" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/>
                        <path d="M13.5 20.3v-3.8a3 3 0 0 1 3-3h3.8" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/>
                        <circle cx="9.2" cy="9.7" r="1.35" fill="currentColor"/>
                        <circle cx="14.8" cy="9.7" r="1.35" fill="currentColor"/>
                        <path d="M8.2 13.5c.85 1.85 2.55 2.85 4.45 2.75" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>
                    </svg>
                </span>
                <span class="composer-placeholder">Message</span>
                <div class="composer-right-icons">
                    <span class="composer-icon" aria-hidden="true">
                        <svg viewBox="0 0 24 24" fill="none">
                            <path d="M15.5 7.5v8.2a3.5 3.5 0 0 1-7 0V6.8a2.2 2.2 0 1 1 4.4 0v8.4a.9.9 0 0 1-1.8 0V8.2" stroke="currentColor" stroke-width="1.95" stroke-linecap="round" stroke-linejoin="round"/>
                        </svg>
                    </span>
                    <span class="composer-icon" aria-hidden="true">
                        <svg viewBox="0 0 24 24" fill="none">
                            <path d="M4.5 8.5a2 2 0 0 1 2-2h1.6a1.5 1.5 0 0 0 1.2-.6l.7-.9A1.5 1.5 0 0 1 11.2 4.4h1.6a1.5 1.5 0 0 1 1.2.6l.7.9a1.5 1.5 0 0 0 1.2.6h1.6a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-11a2 2 0 0 1-2-2v-8Z" stroke="currentColor" stroke-width="1.95" stroke-linejoin="round"/>
                            <circle cx="12" cy="12.5" r="3.2" stroke="currentColor" stroke-width="1.95"/>
                        </svg>
                    </span>
                </div>
            </div>
            <span class="composer-mic-btn" aria-hidden="true">
                <svg viewBox="0 0 24 24">
                    <rect x="9" y="3.5" width="6" height="10.5" rx="3"/>
                    <path d="M6.5 11.5a1 1 0 1 1 2 0 3.5 3.5 0 1 0 7 0 1 1 0 1 1 2 0 5.5 5.5 0 0 1-4.5 5.4V19a1 1 0 1 1-2 0v-2.1a5.5 5.5 0 0 1-4.5-5.4Z"/>
                </svg>
            </span>
        </div>
    </div>
    <script>
    function scrollToHashTarget() {{
        if (!window.location.hash) {{
            return;
        }}
        var id = decodeURIComponent(window.location.hash.slice(1));
        if (!id) {{
            return;
        }}
        var target = document.getElementById(id);
        if (target) {{
            target.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
        }}
    }}

    window.addEventListener('DOMContentLoaded', function() {{
        setTimeout(scrollToHashTarget, 0);
    }});

    window.addEventListener('hashchange', scrollToHashTarget);

    document.addEventListener('play', function(e) {{
        var audios = document.querySelectorAll('audio, video');
        for (var i = 0; i < audios.length; i++) {{
            if (audios[i] !== e.target) {{
                audios[i].pause();
            }}
        }}
    }}, true);
    document.querySelectorAll('.voice-note').forEach(function(player) {{
        var audio = player.querySelector('audio');
        var button = player.querySelector('.voice-play');
        var seek = player.querySelector('.voice-seek');
        var dot = player.querySelector('.voice-dot');
        var bars = Array.prototype.slice.call(player.querySelectorAll('.wf-bar'));
        var time = player.querySelector('.voice-time');
        var fallbackDur = parseFloat(player.getAttribute('data-duration')) || 0;
        var fallbackLabel = player.getAttribute('data-duration-label') || '0:00';
        function stamp(value) {{
            if (!isFinite(value) || value < 0) return fallbackLabel;
            var total = Math.round(value);
            var m = Math.floor(total / 60), s = total % 60;
            return m + ':' + String(s).padStart(2, '0');
        }}
        function getDuration() {{
            return (isFinite(audio.duration) && audio.duration > 0) ? audio.duration : fallbackDur;
        }}
        function updateVisual(ratio) {{
            var clamped = Math.max(0, Math.min(1, ratio || 0));
            var playedCount = Math.round(clamped * bars.length);
            for (var i = 0; i < bars.length; i++) {{
                bars[i].classList.toggle('is-played', i < playedCount);
            }}
            dot.style.left = (clamped * 100) + '%';
            seek.value = Math.round(clamped * 1000);
        }}
        audio.addEventListener('loadedmetadata', function() {{
            var d = getDuration();
            if (d > 0) time.textContent = stamp(d);
        }});
        audio.addEventListener('timeupdate', function() {{
            var d = getDuration();
            var p = d > 0 ? audio.currentTime / d : 0;
            updateVisual(p);
            if (!audio.paused) time.textContent = stamp(audio.currentTime);
        }});
        audio.addEventListener('play', function() {{
            player.classList.add('is-playing');
        }});
        audio.addEventListener('pause', function() {{
            player.classList.remove('is-playing');
        }});
        audio.addEventListener('ended', function() {{
            player.classList.remove('is-playing');
            updateVisual(0);
            time.textContent = stamp(getDuration());
        }});
        button.addEventListener('click', function() {{
            if (audio.paused) {{
                audio.play();
            }} else {{
                audio.pause();
            }}
        }});
        seek.addEventListener('input', function() {{
            var d = getDuration();
            var ratio = Number(seek.value) / 1000;
            updateVisual(ratio);
            if (d > 0) {{
                audio.currentTime = ratio * d;
                time.textContent = stamp(ratio * d);
            }}
        }});
    }});
    </script>
</body>
</html>
"""
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html)


def main():
    parser = argparse.ArgumentParser(
        description="Generate a WhatsApp-style HTML page from an exported chat.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Use defaults (chat.txt, ., output.html) in the current directory
  %(prog)s

  # Specify a base directory
  %(prog)s --dir "path/to/chat/folder"

  # Custom chat file
  %(prog)s mychat.txt

  # Base directory with custom file
  %(prog)s mychat.txt --dir "path/to/folder" --me "YourName"
        """
    )
    parser.add_argument(
        "chat_txt",
        nargs="?",
        default="chat.txt",
        help="Exported WhatsApp chat text file (default: chat.txt)"
    )
    parser.add_argument(
        "media_dir",
        nargs="?",
        default=".",
        help="Media directory (default: current directory '.')"
    )
    parser.add_argument(
        "output_html",
        nargs="?",
        default=os.path.join("output", "output.html"),
        help="Output HTML file (default: output/output.html)"
    )
    parser.add_argument(
        "--dir",
        dest="base_dir",
        default=None,
        help="Base directory for all files (prefix for chat_txt, media_dir, and output_html)"
    )
    parser.add_argument(
        "--me",
        dest="me_name",
        default=None,
        help="Your name in the chat (right-aligns your messages)",
    )
    parser.add_argument(
        "--chat-title",
        default="WhatsApp chat",
        help="Title shown in the generated chat header",
    )
    parser.add_argument(
        "--transcribe",
        action="store_true",
        default=False,
        help="Transcribe audio files locally with Whisper (free; downloads the model on first use)",
    )
    parser.add_argument(
        "--transcription-backend",
        choices=("local", "openai"),
        default="local",
        help="Audio transcription backend (default: local; OpenAI requires an API key)",
    )
    parser.add_argument(
        "--local-stt-model",
        default="large-v3",
        help="Local multilingual Whisper model (default: large-v3)",
    )
    parser.add_argument(
        "--transcription-language",
        default=None,
        help="Spoken language code for local transcription, e.g. ml for Malayalam (default: auto-detect)",
    )
    parser.add_argument(
        "--transcribe-only-x-audios",
        dest="transcribe_limit",
        type=int,
        default=None,
        help="Limit transcription/description to first N matching media files (default: all)",
    )
    parser.add_argument(
        "--stt-model",
        dest="stt_model",
        default="gpt-4o-mini-transcribe",
        help="Speech-to-text model (default: gpt-4o-mini-transcribe)",
    )
    parser.add_argument(
        "--correct",
        action="store_true",
        default=False,
        help="Correct existing transcriptions using LLM with conversation context",
    )
    parser.add_argument(
        "--correct-interactive",
        action="store_true",
        default=False,
        dest="correct_interactive",
        help="Interactively review each correction (accept/reject/edit)",
    )
    parser.add_argument(
        "--llm-model",
        dest="llm_model",
        default="gpt-4o-mini",
        help="LLM model for transcription correction (default: gpt-4o-mini)",
    )
    parser.add_argument(
        "--describe-pdfs",
        action="store_true",
        default=False,
        dest="describe_pdfs",
        help="Generate one-paragraph descriptions for PDF files using OpenAI API (requires OPENAI_API_KEY)",
    )
    parser.add_argument(
        "--pdf-model",
        dest="pdf_model",
        default="gpt-4o",
        help="Model for PDF description (default: gpt-4o; supports vision for scanned PDFs)",
    )
    parser.add_argument(
        "--describe-images",
        action="store_true",
        default=False,
        dest="describe_images",
        help="Generate one-paragraph descriptions for image files using OpenAI vision API (requires OPENAI_API_KEY)",
    )
    parser.add_argument(
        "--image-model",
        dest="image_model",
        default="gpt-4o",
        help="Model for image description (default: gpt-4o)",
    )
    args = parser.parse_args()

    # Apply base directory if specified
    if args.base_dir:
        args.chat_txt = os.path.join(args.base_dir, args.chat_txt)
        # If media_dir is ".", use base_dir directly
        if args.media_dir == ".":
            args.media_dir = args.base_dir
        else:
            args.media_dir = os.path.join(args.base_dir, args.media_dir)
        default_out = os.path.join("output", "output.html")
        if args.output_html != default_out and not os.path.isabs(args.output_html):
            args.output_html = os.path.join(args.base_dir, args.output_html)

    out_dir = os.path.dirname(os.path.abspath(args.output_html))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    if not os.path.isfile(args.chat_txt):
        print(f"ERROR: Chat file not found: {args.chat_txt}")
        return

    print("Reading chat...")
    messages = parse_chat(args.chat_txt)
    print(f"{len(messages)} messages read.")

    # Build media index early so transcription can use it
    if os.path.isdir(args.media_dir):
        media_index = build_media_index(args.media_dir, args.output_html)
        print(f"{len(media_index)} media files indexed.")
    else:
        media_index = {}
        print("WARNING: media directory not found; generating text only.")

    if args.transcribe or args.describe_pdfs or args.describe_images:
        print("Detecting language...")
        language = detect_language(messages)
        print(f"Detected language: {language}")
    else:
        language = "en"

    if args.transcribe:
        print(
            f"Transcribing audios locally (model: {args.local_stt_model})..."
            if args.transcription_backend == "local"
            else f"Transcribing audios with OpenAI (model: {args.stt_model})..."
        )
        transcribe_audios(
            messages, args.media_dir, media_index,
            args.stt_model, language, args.transcribe_limit,
            backend=args.transcription_backend,
            local_model_size=args.local_stt_model,
            local_language=args.transcription_language,
        )

    if args.correct or args.correct_interactive:
        print(f"Correcting transcriptions (model: {args.llm_model})...")
        correct_transcriptions(
            messages, args.media_dir, media_index,
            args.llm_model, args.transcribe_limit,
            interactive=args.correct_interactive,
        )

    if args.describe_pdfs:
        print(f"Describing PDFs (model: {args.pdf_model})...")
        describe_pdfs(
            messages, args.media_dir, media_index,
            args.pdf_model, args.transcribe_limit, language,
        )

    if args.describe_images:
        print(f"Describing images (model: {args.image_model})...")
        describe_images(
            messages, args.media_dir, media_index,
            args.image_model, args.transcribe_limit, language,
        )

    transcriptions = load_transcriptions(args.media_dir, media_index, args.output_html)
    if transcriptions:
        print(f"{len(transcriptions)} transcriptions/descriptions loaded.")

    print("Generating HTML...")
    generate_html(messages, media_index, args.output_html,
                  me_name=args.me_name, transcriptions=transcriptions,
                  chat_title=args.chat_title)
    print(f"HTML file generated: {args.output_html}")


if __name__ == "__main__":
    main()
