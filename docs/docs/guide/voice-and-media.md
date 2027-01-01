---
id: voice-and-media
title: Voice & Media
sidebar_label: Voice & Media
description: Send voice notes, photos, and documents to Kazma on any platform — STT/TTS and multimodal attachments.
---

> This page is published at [kazma.ai/docs/voice-and-media/](https://kazma.ai/docs/voice-and-media/) ([Arabic](https://kazma.ai/ar/docs/voice-and-media/)).

Kazma can **hear** (speech-to-text), **speak** (text-to-speech), and **see**
(images/PDFs/docs) across every chat platform — Telegram, Discord, Slack,
WhatsApp, and the Web UI. On WhatsApp it answers a voice note in text. This page covers how to enable and use voice and media.

---

## Voice (STT + TTS)

**One key store, two pickers.**

| Surface | What it is |
|---|---|
| **Settings → Providers** | Who holds the API key (OpenAI, Groq, Cohere, …). Provider **Test** sends a short chat message, so it refuses a speech model such as Whisper on purpose. |
| **Settings → Voice** | How Kazma hears and speaks: STT provider *name*, Whisper model, language, TTS voice. A speech-to-text key typed here is used first, then the environment's (`.env`), then the matching provider card's. |

Whisper is not a chat model. It is hidden from chat pickers and from Discover
as a tickable chat model. Do not set it as the active chat model.

Kazma voice is **turn-based by default** (STT → LangGraph → TTS) on every
platform but WhatsApp, which gets the reply in text. On the **Web UI**, the Live button opens `/ws/voice`: the same
checkpointed supervisor graph and the **same chat thread/journal** as typed
messages — live voice is a mouth, not a second brain. Speak; you can
interrupt while it speaks.

Energy VAD is the implementation. `KAZMA_SILERO_VAD=1` selects a better
frame classifier when one is actually available: WebRTC VAD if
`pip install webrtcvad` (8/16/32/48 kHz). Silero requires a vendored model
Kazma does not ship yet — until it does, the flag does nothing beyond that
and Energy VAD runs (logged once). No runtime model downloads.

### Live voice on the web (`/ws/voice`)

- **One brain, one thread.** Your utterance is transcribed, submitted to
  the same graph `/api/chat/stream` uses, and journaled in the same
  conversation. The voice socket authors the user line (like Send does for
  typed text); the journal authors the assistant — the chat UI paints the
  turn from it.
- **TTS speaks the final reply only**, sentence by sentence (each clip is a
  complete MP3 or WAV file, so playback starts with the first sentence). Supervisor
  planning, tool chatter, and failed turns (⚠️ notices) are never spoken.
- **Danger tools pause for approval** like typed chat: you get the normal
  approval card in the chat UI (`POST /api/approve/{thread_id}` resumes);
  the page says "Approval needed — answer the card in chat to continue" and
  keeps listening. If the socket is still open when the approved turn finishes,
  and you did not speak meanwhile, the reply is spoken.
- **Barge-in**: speaking again stops playback and starts a new turn (a new
  utterance is a new user message — it supersedes the in-flight one, same
  rule as typed chat).
- **Hold the mic** (the round button) to dictate into the composer; a
  click is ignored. Live mode stays listening through silence — a
  mic-open pop is not "Transcription failed".
- The socket authenticates like every other WS and resolves your chat
  session server-side; an unknown session or a platform (`gw-*`) thread is
  refused.

### LiveKit duplex (web only, optional transport upgrade)

You need a LiveKit server (self-host or [LiveKit Cloud](https://livekit.io)).
Kazma does not start one.

```bash
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=APIxxxx
LIVEKIT_API_SECRET=...
# Kill-switch: KAZMA_VOICE_DUPLEX=0
```

Or ConfigStore `voice.livekit.url` / `api_key` / `api_secret`. Then the Live
button on `/` joins a room (`POST /api/voice/livekit/token`) and barge-in
cancels TTS when you speak. When duplex is on, the browser also **publishes
TTS into the room** (`publishTrack`) so the media loop is honest (`tts_in_room`
on `/api/voice/livekit/status`). LiveKit is WebRTC transport + browser echo
cancellation — **not** a server media plane and not a second brain; the
LangGraph `/ws/voice` loop still owns the conversation. Telegram / Discord /
Slack are still voice notes.

Each room is yours alone: its name is made from the space, your account and
the chat, so nobody else -- in another space or in a space you share -- can
ask for it. The participant is your account (the page cannot choose another
name), and a room token can be used to join for five minutes.

The LiveKit browser client ships with Kazma (`livekit-client` 2.23.0, Apache-2.0,
in `kazma-ui/kazma_ui/static/vendor/livekit/`, its version, source and SHA-256 in
`vendored.json`; rebuilt with `scripts/vendor_livekit.py`): nothing is loaded
from a CDN. The pages' Content-Security-Policy lets them connect to this server
and to the LiveKit server you configured (its `wss`/`https` origin, and
`*.livekit.cloud` for LiveKit Cloud) and nowhere else. A page uses the policy
it was opened with, so after you save a new LiveKit address in Settings,
reload the pages you have open.

OpenAI Realtime and Gemini Live are **not used at all**: they cannot stay
codec-only without owning the tool loop, which would bypass HITL. Voice always
runs on the speech providers below, and there is no setting that changes
that.

Voice is a **single config block that controls all platforms**. When enabled,
inbound audio is transcribed to text before reaching the agent. Optional
**auto voice-note replies** (`tts_reply`) synthesize the agent's reply back to
audio **only when that inbound turn was voice** (not for plain text chats).

Typed Web chat does **not** auto-play TTS. Click **🔊** on a message to hear
it. Live voice (`/ws/voice`) still speaks the reply while that mode is on.
Settings → Voice no longer re-arms browser speech on refresh.

### Enable voice

In `kazma.yaml` under `voice`, or at runtime via the **Web UI → Settings →
Voice** tab (writes to ConfigStore, takes effect immediately and wins over the
file):

```yaml
voice:
  enabled: true
  tts_reply: true           # platform auto voice-note replies (toggle in UI)
  stt_provider: openai      # speech-to-text provider (not the chat model)
  stt_language: auto        # auto, ar, en, … (Settings is a dropdown)
  tts_provider: edgetts     # text-to-speech provider
  tts_voice: default
  tts_output_format: mp3
```

| Setting | Effect |
|---|---|
| **Voice Subsystem** (`enabled`) | Master on/off for voice notes in the chat apps: writing them down and answering aloud. In the web chat the microphone, **🔊** and Live work with it off too |
| **Auto voice-note replies** (`tts_reply`) | Telegram/Discord/Slack: speak the reply after a voice inbound. Off = text-only replies; STT still works |
| **STT Language** (`stt_language`) | `auto` lets the provider detect. `ar` selects Cohere's Arabic STT path when Cohere is the STT provider |
| **Voice Model / Voice ID** (`tts_voice`) | `default` or `auto`: with Edge TTS, each reply is read by a voice of its own language (Arabic or English), on every platform; the other providers read with their own default voice. A named voice reads everything |
| **STT Provider** / **TTS Provider** | Name only. The key for listening (STT) is the row below, else the environment's, else the same card as Settings → Providers. The key for speaking (TTS) is the environment's, else the same card |
| **STT API key** | A key for speech alone, kept for the STT provider chosen when you type it and not sent to another. The NVIDIA key is for the address typed beside it: after you change that, type the key again |

The adapters read the settings live, so changing them in the UI affects Telegram, Discord, Slack, WhatsApp and Web at once.

NVIDIA **chat** (`integrate.api.nvidia.com`) is not ASR. The STT provider
`nvidia` needs the address of a Speech NIM in `voice.stt_base_url` (else
`NVIDIA_ASR_URL` or `NVIDIA_STT_URL` in the environment).

**To keep recordings local**, choose `faster-whisper` or a Speech NIM on this
computer or your own network. Leave **Use the cloud when the local service
isn't available** off in **Settings → Voice** (the default). If the service
fails or its name is unknown, Kazma tells you and sends the recording nowhere else.
If you set a LiveKit server, live voice also sends your microphone to it.

With that switch on, or when you choose a cloud service, the web chat,
Discord, Slack and WhatsApp can try OpenAI and then Groq with their own keys.
They skip NVIDIA if it has no speech address. Telegram uses the chosen
service alone. Silence never goes to another service.

### STT (speech-to-text) providers

| Provider | Key | Needs | Notes |
|---|---|---|---|
| OpenAI | `openai` | Provider card / `OPENAI_API_KEY` | Default; `gpt-transcribe` (`whisper-1` stops on 2027-02-26). A chosen model OpenAI no longer serves is not sent. |
| Groq Whisper | `groq` | Provider card / `GROQ_API_KEY` | Fastest; great for real-time. |
| Cohere | `cohere` | Provider card / `COHERE_API_KEY` | Arabic model when language is `ar`; with `auto`, the model that finds the language itself. |
| NVIDIA Speech NIM | `nvidia` | `voice.stt_base_url`, and a key if that server asks for one | Not the LLM integrate URL. |
| faster-whisper (local) | `faster-whisper` | `pip install faster-whisper` | On-device; no API key. |

### TTS (text-to-speech) providers

| Provider | Key | Needs | Notes |
|---|---|---|---|
| Edge TTS | `edgetts` | nothing | **Free, no key** — the default. |
| OpenAI | `openai` | `OPENAI_API_KEY` or provider card | `tts-1`. OpenAI stops its speech models on 2027-01-06: from that day it is not offered, and a saved OpenAI voice is read by the first of Edge TTS, Kokoro, Coqui or NVIDIA the install has. Settings → Voice and the web chat say so. |
| NVIDIA NIM | `nvidia` | `NVIDIA_API_KEY`, `NGC_API_KEY` or provider card | |
| Kokoro (local) | `kokoro` | local install | On-device. No API key. |
| Coqui (local) | `coqui` | local install | On-device. No API key. |

With OpenAI or NVIDIA chosen and no key for it, nothing is read aloud: the reply
stays in text.

### Per-platform behavior

| Platform | Inbound (you → agent) | Outbound (agent → you) |
|---|---|---|
| Telegram | Voice/audio note transcribed → text | TTS voice reply **only if** `tts_reply` and this turn was voice |
| Discord | Audio attachment transcribed → text | Same gate; audio file upload |
| Slack | Audio file transcribed → text | Same gate; file upload |
| WhatsApp | Voice note or audio file transcribed → text | Text reply, no automatic voice note |
| Web UI | `POST /api/voice/stt` | Explicit `POST /api/voice/tts` / live `/ws/voice` (not gated by platform `tts_reply`) |

> If local transcription fails with cloud use off, every chat app tells you
> and keeps the note out of the agent. Kazma continues with any text or other
> files you sent in the same message and replies in text. If you sent only the
> recording, the message stops there. For other failures Telegram tells you,
> while Discord, Slack and WhatsApp hand the note to the agent as a file and
> do the same while **Voice Subsystem** is off. Telegram then skips a voice note
> sent without a caption.

Once [Spaces](spaces.md) is on, a voice note belongs to its sender's **Images and
voice** switch (Settings → People), on every chat app: with it off the note is
not transcribed, the sender is told once in their language, and
no reply of theirs is spoken.

---

## Media & attachments

Kazma's message contract carries an `attachments` list (`Attachment`
dataclass in `gateway.py`) alongside text. Each attachment has a `kind`
(`image` / `file` / `audio` / `video`), `mime`, `filename`, and either
in-memory `data` bytes or a fetchable `url`.

### How the agent receives media

When you send an image or document, the attachment builder
(`agent_handler/attachments.py`) decides how to present it to the LLM:

| Attachment type | Behavior |
|---|---|
| **Image** (PNG/JPEG/WEBP/GIF, ≤ 8 MB, vision-capable model) | Inlined as a base64 `image_url` vision block — the LLM sees it directly. Text-only models get a persist-and-stub path instead of `image_url` (avoids provider 400s). |
| **Text upload** (including Markdown, CSV, JSON, Python and logs) | The original file is saved. The model gets the fenced text: up to 8,000 characters per file and 16,000 across all files in one message (beyond that, a file gets only its path). A file that fits in full is marked as the whole file with its saved path and no read-tool hint; a longer one gives its character count and full path. Generating a document (PDF, Word, Excel, PowerPoint or Markdown) asks no approval when every file received in the turn is a plain text or table file. This works for UTF-8 and UTF-16 with a byte-order mark. |
| **Document** (PDF/DOCX/XLSX/PPTX/HTML/… when a document parser capability is available) | Saved under `kazma-data/attachments/` (with Spaces on, every space but the owner's has its own `attachments/` folder). The platform **auto-parses a bounded excerpt** via `DocumentService.text_layer_sync` (the first 2,000 characters, without OCR, in the same isolated document worker as an upload, under the same PDF policy; an excerpt is never sent to a remote parser), wraps it in an untrusted fence (`source="document_attachment"`), and adds a pointer for full content (prefer durable `document_read` / platform tools when the file is also ingested). |
| **Other / unparsable media, images over 8 MB** | Persisted and represented as a text stub (`file_read` or path hint) so prompt size stays bounded. |

**Limits (chat gateway attachment path):** 20 MiB per file, 10 files, 50 MiB
aggregate. A file past the tenth, or one that would pass the total, is left out, and the agent is told. The durable [Document Intelligence](./document-intelligence.md)
platform uses its own intake limits (50 MiB default per file).

The multimodal content follows the OpenAI vision format
(`content: [{type:image_url,...}, {type:text,...}]`) and passes through
`llm_provider.py` verbatim — any vision-capable model works for inlined images.

### Per-platform support

| Platform | Inbound media | Outbound media |
|---|---|---|
| Telegram | Photo / document / video / animation captured (was silently dropped) | `sendPhoto` / `sendDocument` / `sendVideo` / `sendAudio` |
| Discord | Attachments + image embeds | Multipart file upload |
| Slack | `files` (Socket Mode primary path) | `getUploadURLExternal` → upload → `completeUploadExternal` |
| WhatsApp | Image, document or audio | Image, document or audio upload |
| Web UI | `POST /api/chat/upload` (multipart, 20 MB cap) | Shown in the chat, each with a Download button |

### Sending media on the Web UI

1. Pick files with the attachment (📎) button, drop them on the chat box or
   paste them there. Each file gets its own chip. Remove a chip to leave
   that file out. If an upload fails, remove it before sending.
2. If the first file is text and fits in 8,000 characters and 1 MiB,
   the browser sends its text with the message. A file of keys (`.env`) is
   uploaded and its text stays out of the message. An empty file is refused. Chat history shows the filenames.
3. Longer texts and all other files go through `POST /api/chat/upload`
   in full (up to 10 uploads, 20 MiB each and 50 MiB total).

The agent can also **produce** media to send back — e.g. `generate_image`
(multi-backend) writes to `kazma-data/images/` (with Spaces on, every space but the owner's
has its own `images/` folder) and the path flows out as an
attachment on supported platforms. The tool reports the format and size read
from the picture it received, and saves it with the matching file ending.

In a web chat, a file Kazma shares (`send_file`, `generate_image`) shows in
the reply: a picture inline, which opens full size in a new tab, and a
document, video or sound as a card with its name, type and size. Each has a
**Download** button that saves the file under its own name, on a phone too
(`GET /api/chat/files/{id}?download=1`). Only someone who may read the chat
can open its files.

---

## Disabling

Voice in the chat apps is opt-in: it defaults to `enabled: false`. Media capture
is always on where the adapter supports it (it's just data on the message
contract); if you want to suppress outbound media, that's controlled per-tool
(the agent only sends files it makes, or ones it picks with `send_file`).
