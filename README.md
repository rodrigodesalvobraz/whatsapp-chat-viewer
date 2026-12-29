# WhatsApp Chat Viewer

WhatsApp's built-in chat export produces a plain text file and a folder of loose media files, which is hard to read and navigate. This tool generates a clean, browsable dark-mode WhatsApp-style HTML page from that export, with embedded images, videos, PDFs, waveform voice note players, call cards, deleted-message bubbles, and optional audio transcriptions and media descriptions. These latter elements are particularly useful for search and automatic processing of long conversations.

![Screenshot](sample/screenshot.png)

## Setup

```
pip install -r requirements.txt
```

Audio transcription runs locally with Whisper by default. The multilingual `large-v3` model is downloaded on first use; no API key or paid service is needed. For OpenAI-powered correction or media descriptions, set an API key:

```
# Linux/macOS
export OPENAI_API_KEY="sk-..."

# Windows
setx OPENAI_API_KEY "sk-..."
```

## Usage

### Basic

```
python whatsapp_viewer.py --dir "path/to/chat/folder"
```

This expects a `chat.txt` file and media files inside the folder, and generates `output/output.html` (the `output/` folder is created automatically and ignored by Git).

### Custom file names and chat title

```
python whatsapp_viewer.py "my_chat.txt" --dir "path/to/folder" --me "YourName" --chat-title "Group Name"
```

The `--me` flag aligns your messages to the right with double blue checkmarks, and `--chat-title` sets the title in the header.

### Features

- **Dark-mode WhatsApp UI:** Header action icons, tiled doodle wallpaper, sent/received bubbles with tails, read checkmarks, date dividers, and a bottom `Message` bar with sticker, paperclip, camera, and microphone icons.
- **Voice notes:** Extracts real audio durations and 38-bar waveform amplitudes (via PyAV) with interactive play/pause, scrubbing, and sender avatar microphone badges.
- **Call logs & deleted messages:** Renders `Call failed`, `Voice call`, and `Video call` log lines as call cards, and `You deleted this message` / `This message was deleted` with the ban icon and italic text.
- **Multilingual text:** Includes Malayalam font fallbacks (`Noto Sans Malayalam`, `Nirmala UI`, `Kartika`) alongside standard sans-serif fonts.

### Message permalinks

Each rendered message gets a stable anchor id based on a hash of its date, time, sender, and text content. This lets you link directly to a specific message with a URL such as:

```
output.html#msg-1a2b3c4d5e6f
```

If two messages have identical content, the viewer appends a numeric suffix to keep the ids unique.

### Audio transcription

Transcribe all audio files locally with Whisper:

```
python whatsapp_viewer.py "chat.txt" --dir "path/to/folder" --transcribe
```

Transcribe only the first N audios (useful for testing):

```
python whatsapp_viewer.py "chat.txt" --dir "path/to/folder" --transcribe --transcribe-only-x-audios 5
```

The local multilingual model detects the spoken language from each recording. Transcriptions are cached as `.original.txt` files next to each audio file. Re-running the command skips already-transcribed audios. The exported HTML labels these as automated transcripts and keeps the original audio file linked beside each transcript.

If automatic model download is blocked, download the public model once and point the viewer to it:

```
hf download Systran/faster-whisper-large-v3 --local-dir models/large-v3
python whatsapp_viewer.py "chat.txt" --dir "path/to/chat/folder" --transcribe --local-stt-model "models/large-v3"
```

To use the optional OpenAI API instead, pass `--transcription-backend openai` and set `OPENAI_API_KEY`.

### Transcription correction

Correct transcriptions using an LLM with conversation context:

```
python whatsapp_viewer.py "chat.txt" --dir "path/to/folder" --correct
```

Interactive mode lets you review each correction (accept, reject, or edit):

```
python whatsapp_viewer.py "chat.txt" --dir "path/to/folder" --correct-interactive --transcribe-only-x-audios 10
```

Corrected transcriptions are saved as `.txt` files. The original `.original.txt` files are preserved. The HTML output uses corrected versions when available.

### PDF descriptions

Generate a one-paragraph description for each PDF in the chat:

```
python whatsapp_viewer.py "chat.txt" --dir "path/to/folder" --describe-pdfs
```

Descriptions are displayed inline below the PDF link in the HTML output. The model uses the surrounding conversation context to focus on the most relevant information. Both text-based and scanned (image-only) PDFs are supported — scanned PDFs are rendered as images and processed with vision.

Descriptions are cached as `.pdf.txt` files next to each PDF. Re-running skips already-described files.

### Image descriptions

Generate a one-paragraph description for each image in the chat:

```
python whatsapp_viewer.py "chat.txt" --dir "path/to/folder" --describe-images
```

Descriptions are displayed inline below each image. Useful when images are photos of documents, receipts, or other important materials. The model uses the surrounding conversation context to highlight the most relevant information.

Descriptions are cached as `.img.txt` files next to each image. Re-running skips already-described files.

### Printing

The generated HTML has an A4 multi-page print stylesheet with `print-color-adjust: exact`. Use your browser's **Print** command, choose **Save as PDF**, set paper size to **A4**, and enable **Background graphics**. Message cards stay intact across page breaks, and the bottom input bar renders cleanly at the end of the conversation.

### All options

| Argument | Description |
|---|---|
| `chat_txt` | Chat text file (default: `chat.txt`) |
| `media_dir` | Media directory (default: `.`) |
| `output_html` | Output HTML file (default: `output/output.html`) |
| `--dir DIR` | Base directory for input files |
| `--me NAME` | Your name in the chat (right-aligns your messages) |
| `--chat-title TITLE` | Title shown in the generated chat header |
| `--transcribe` | Transcribe audio locally with Whisper |
| `--transcription-backend BACKEND` | `local` (default) or `openai` |
| `--local-stt-model MODEL` | Local Whisper model (default: `large-v3`) |
| `--transcription-language CODE` | Spoken language code for local transcription, e.g. `ml` for Malayalam (default: auto-detect) |
| `--transcribe-only-x-audios N` | Limit to first N audios/PDFs |
| `--stt-model MODEL` | Speech-to-text model (default: `gpt-4o-mini-transcribe`) |
| `--correct` | Correct transcriptions using LLM with conversation context |
| `--correct-interactive` | Interactively review each correction |
| `--llm-model MODEL` | LLM model for correction (default: `gpt-4o-mini`) |
| `--describe-pdfs` | Generate one-paragraph descriptions for PDF files |
| `--pdf-model MODEL` | Model for PDF description (default: `gpt-4o`) |
| `--describe-images` | Generate one-paragraph descriptions for image files |
| `--image-model MODEL` | Model for image description (default: `gpt-4o`) |

## Demo

A [`sample/`](sample/) directory is included with a short conversation between two fictional users, AI-generated images, audio files, and pre-generated transcriptions.

To generate the HTML yourself:

```
python whatsapp_viewer.py --dir sample --me Bob
```

Or browse the pre-generated output directly (live rendered):

- [With transcriptions](https://rodrigodesalvobraz.github.io/whatsapp-chat-viewer/sample/output.html)
- [Without transcriptions](https://rodrigodesalvobraz.github.io/whatsapp-chat-viewer/sample/output-without-transcription.html)
