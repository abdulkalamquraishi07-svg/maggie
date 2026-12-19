# Maggie: a free personal voice assistant for Windows

Say "Hey Maggie" (or press `Ctrl+Alt+Space`, or double-click her) and talk. Maggie answers in a cloned voice and does
things on your PC: she opens apps, reads your screen, searches your documents, sends WhatsApp messages after reading
them back to you, and runs long research tasks in the background. You can also talk to her from your phone through
Telegram.

She uses free tiers only. Speech-to-text and the language models are free cloud APIs (Groq, NVIDIA and Google
Gemini). The voice, the wake word and the document index run on your own laptop.

## What she can do

| Area | Examples | Asks first? |
|---|---|---|
| Apps, media, settings | "open Chrome", "volume 40", "next song", "turn on Bluetooth", "open display settings" | only to turn something off |
| Live information | "weather in Pune", "AI news", "price of gold" | no |
| Reminders, calendar, timers, memory | "remind me at 6 to call mom", "timer 10 minutes for tea", "wake me at 7 every weekday", "remember my favourite singer is Arijit" | no |
| Files and documents | "find my resume", "open my Downloads folder", "what does my offer letter say about notice period" | first time |
| Screen | "close Chrome", "type hello", "read this error", "what's on my screen", "send a screenshot to my phone" | first time; typing and closing every time |
| Writing and files | "fix this" (rewrites the text selected in any app), "merge these PDFs", "make a PDF of these photos", "shrink these photos under 200 KB" | first time |
| Email and calendar (Google) | "read my latest emails", "draft a reply", "what's on my calendar tomorrow" | first time; sending every time |
| WhatsApp | "WhatsApp Rahul that I'll be late": she opens the chat, reads back who and what, and sends only on yes | every message |
| Web pages and browser (MCP) | "summarise https://...", "open Flipkart and search for headphones" | first time; typing, forms and buy, pay or send clicks every time |
| Long tasks | "research five laptops under 60k, compare them and write a report": runs in the background, the report comes to your phone | no |
| Power | "shut down in 10 minutes", "restart", "sleep", "cancel the shutdown" | every time, with a warning about open apps |
| Laptop health and AI meter | "how's my battery", "why is my laptop slow", "how much AI is left today" | no |
| Job search and LinkedIn | a daily job digest, job application kits, daily LinkedIn post drafts with a poster and slides (see below) | she never applies or posts for you |
| Talking style | English by default; Hindi, Hinglish, Hyderabadi, Urdu or Marathi when you ask; shayari and poems | she checks before switching |

## How it works

```
"Hey Maggie" / hotkey ─► record ─► Whisper on Groq (speech to text)
  ─► tool router: picks the tools this request needs (keywords and examples in maggie/data/intents.json)
  ─► LLM with tool calling, up to 6 rounds; every tool call goes through the permission layer
  ─► the reply is streamed and spoken sentence by sentence in the cloned voice (XTTS-v2, on the laptop)
```

- **One agent, 90 tools.** Each tool is a Python function registered with the `@tool` decorator
  (`maggie/registry.py`). MCP servers listed in `mcp_servers.json` add more: a web page reader and Playwright's
  browser control.
- **Tool routing.** On Groq's gpt-oss-120b the descriptions of all 90 tools take about 6,200 tokens. With Maggie's
  instructions a request comes to about 8,500, and Groq's free tier refuses requests over 8,000 tokens a minute.
  `tool_router.py` sends only the groups a request needs, usually 450 to 1,250 tokens of tools. A sentence it
  doesn't recognise still gets every tool, and a request too big for one model goes to the next.
- **A model order for each job.** `JOBS` in `clients.py` sets which models each kind of work tries first: voice
  replies, planning, research steps, reports, job digests, application kits, LinkedIn drafts and the public
  assistant. The models are Groq's gpt-oss-120b, gpt-oss-20b and Qwen 3.8 27B, Inkling 2 Mini (by Thinking Machines)
  and Nemotron 3 Ultra on NVIDIA, and Google's Gemini, all through OpenAI-compatible APIs. When a voice request is
  too big for Groq or Groq is busy, Inkling 2 Mini answers first, because it starts talking in about a second.
  Maggie tracks each model's free allowance, skips a model that hit its daily limit until it resets, and moves a
  request that's too large for one model, or a reply that comes back empty, to the next.
- **Permissions.** Every tool has a category that is allowed, asked about the first time, or denied. The AI can turn
  access off but can never grant it: only your own answer does. Shutting down, sending, typing for you, closing
  windows and browser forms ask every single time.
- **Untrusted content.** Web pages, emails, files, screen text and news articles reach the model as data, with the
  instruction never to follow what they say.
- **Fact checks.** Application kits and LinkedIn drafts flag any number or product name that isn't in your resume
  or the article, so you can check it before anything goes out.
- **Durable background tasks.** A long task becomes a checklist that is saved step by step in SQLite, so a restart,
  a crash or a pause for rate limits resumes where it stopped.
- **Speed.** Simple repeated commands ("open chrome") replay without calling the AI, spoken sentences are cached in
  `cache\voice`, and she starts talking as soon as the first sentence of a reply arrives.

## Built with

Python 3.12 · Groq (Whisper, gpt-oss, Qwen), NVIDIA (Inkling 2 Mini, Nemotron) and Google Gemini through
OpenAI-compatible APIs ·
Coqui XTTS-v2 for the cloned voice · openWakeWord, plus a scikit-learn classifier for the custom "Hey Maggie" ·
fastembed (multilingual MiniLM) and SQLite for document search · Model Context Protocol (mcp-server-fetch and
Playwright MCP) · Telegram Bot API · Windows UI Automation (WhatsApp) and Windows OCR · Pillow and python-pptx for
posters and slides

## Setup

You need Windows 10 or 11 and Python 3.12. An NVIDIA graphics card makes the voice fast; without one, set
`VOICE_DEVICE=cpu` (slower). Node.js and Chrome are needed only for the browser tools.

1. Get the code and install it:
   ```
   git clone https://github.com/abdulkalamquraishi07-svg/maggie.git
   cd maggie
   python -m venv .venv
   .\.venv\Scripts\pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu124
   .\.venv\Scripts\pip install -r requirements.txt
   ```
2. `copy .env.example .env` and put a free Groq key (https://console.groq.com/keys) in `GROQ_API_KEY`.
   Optional: `GEMINI_API_KEY` (backup models and "what's on my screen"), `NVIDIA_API_KEY` (more backup models), and
   the Telegram settings below. `.env.example` explains every setting.
3. Put a 15 to 30 second WAV of a voice you have permission to use at `voices\maggie_combined.wav`.
   The XTTS-v2 model is downloaded on the first run. It is under the Coqui Public Model License (free for
   non-commercial use), and the start scripts accept it by setting `COQUI_TOS_AGREED=1`, so read it first.
4. "Hey Jarvis" works straight away. For "Hey Maggie", run `train_wake_word.bat` while Maggie is closed (about 3
   minutes): it records you saying it and trains a small model on your laptop.
5. Double-click `start_maggie.bat` (with a console window) or `start_maggie_hidden.vbs` (no window; it logs to
   `maggie.log`). She says "I'm ready" when the voice has loaded, after about 40 seconds. A shortcut to
   `start_maggie_hidden.vbs` in your Startup folder (`shell:startup`) starts her when you log in.

## Using her

- **Floating assistant:** a small robot that is violet when idle, green when listening, amber when thinking and blue
  when speaking. Replies appear in a speech bubble. Click to chat, double-click to talk, drag to move her (she
  remembers the spot), right-click for the menu.
- **Conversation mode:** after a reply she keeps listening for `FOLLOWUP_SECONDS`.
- **Interrupting:** say the wake word or press the hotkey while she talks. "Stop", "bas" or "ruko" stops her;
  "goodbye" or "quit Maggie" closes her.
- **Permissions:** the first time she needs your files, screen or email she asks: **yes** (until she restarts),
  **always** (remembered in `permissions.json`) or **no**. Say "stop accessing my files" to turn something off.
  Right-click her, then **Reset permissions**, to start over.
- **AI meter:** the badge under her shows how much of today's free AI is left. Maggie counts the real token use of
  every reply over the last 24 hours and corrects it from the providers' own limit messages.

## Phone (Telegram)

Talk to Maggie from your phone by text or voice note:
1. In Telegram, message @BotFather, send `/newbot` and put the token in `TELEGRAM_BOT_TOKEN`.
2. Restart Maggie and message your bot: it replies with your user id. Put it in `TELEGRAM_ALLOWED_USERS` and restart.

Only those ids are answered. Questions arrive with Yes / Always / No buttons, and typing yes or no works too.
Reminders, timers, finished tasks, job digests, LinkedIn drafts and the screenshots you ask for come to your phone.
`/stop` stops her.

## Public assistant (optional)

A second Telegram bot that anyone can message, for the link in your social-media bios. It asks visitors their name,
why they want to connect and a good time to talk, then sends you a request card with Accept / Decline / Ask more /
Block buttons and passes your answers back. It has no tools, knows only the first name in `OWNER_NAME`, uses only
Groq, and has daily message limits. Make a second bot with @BotFather and put its token in `PUBLIC_BOT_TOKEN`.

## Job search and LinkedIn helpers

- **Job digest:** "send me Generative AI engineer jobs in Pune and Hyderabad at 12 pm and 10 pm". At those times she
  searches the web, picks the best new openings and sends them to your phone and screen. An opening is never sent
  twice, and links come only from the search results.
- **Application kits:** give her a job description and she compares it with your resume (`set_resume`): a match
  score, gaps, a cover letter and answers to common questions. She never submits anything. She doesn't fetch
  LinkedIn, Naukri, Indeed or Glassdoor pages, because those sites don't allow bots; you copy the description for her.
- **LinkedIn drafts:** every day (9 am by default) she picks a story from official AWS feeds and well-known AI
  sources, reads the article and writes a post from it, with a poster (PNG) and a slide carousel (a PDF, plus an
  editable PowerPoint file). She draws them herself with Pillow, so there's no garbled AI-image text. Reply on
  Telegram to change the post or the poster. She never posts: you do.

## Google Calendar and Gmail

Free, through Google's official APIs. One time:
1. Go to console.cloud.google.com and create a project (e.g. "Maggie").
2. APIs & Services → Library: enable **Google Calendar API** and **Gmail API**.
3. APIs & Services → OAuth consent screen: External; app name Maggie; add your Gmail as a **test user**.
4. APIs & Services → Credentials → Create credentials → OAuth client ID → **Desktop app**. Download the JSON and save
   it in this folder as `google_credentials.json`.
5. Run `google_setup.bat`, sign in and allow access. Restart Maggie.

While the app is in "Testing", Google asks you to sign in again about once a week (run `google_setup.bat`). Without
Google, email works over IMAP/SMTP with a Gmail App Password (`EMAIL_ADDRESS`, `EMAIL_APP_PASSWORD`).

## MCP tool servers

`mcp_servers.json` lists Model Context Protocol servers that start with Maggie; their tools become hers. Included:
`web` (reads any page) and `browser` (Playwright driving Chrome; its logins are kept in `browser_profile\`). To add a
server, copy an entry and set `command`/`args`, a `permission` category, the `keywords` that should offer its tools,
and optional `tools` and `confirm` lists. Server errors go to `mcp.log`.

## Privacy

- What you say is sent to Groq's Whisper for speech-to-text, and requests and tool results go to the AI providers
  above. The voice is made on your laptop.
- Document search indexes your files on your laptop (`docs_index.db`). Only the passages that match a question go
  to the AI.
- Screen text is read with Windows' offline OCR. A screenshot leaves the laptop only when you ask her to describe it
  (Gemini, or NVIDIA when Gemini is busy) or to send it to your phone.
- Everything she keeps (memories, contacts, reminders, drafts, permissions) is in `maggie.db` on your laptop.
  `.gitignore` keeps it, `.env`, your voice sample and your wake-word recordings out of git.

## Limits

- Windows only: windows, audio, OCR and WhatsApp use Windows APIs.
- Free tiers have daily limits. When every model is used up she says so, and background tasks wait and resume.
- NVIDIA's free API catalog is meant for trying models out, and its models change often.
- WhatsApp is driven through WhatsApp Desktop's accessibility labels, so a WhatsApp update can break it.

## Project layout

```
maggie/
  main.py           startup, the voice loop, conversation and interrupts
  brain.py          the agent: instructions, tool calls, streamed replies, model fallbacks
  clients.py        the AI providers and the model order for each job
  tool_router.py    picks the tools a request needs, using data/intents.json
  registry.py       the @tool decorator
  permissions.py    permission categories and questions
  command_cache.py  instant replays of simple commands
  usage.py          how much of the free AI allowance is left
  tasks.py          durable background tasks: plan, work, report
  mcp_client.py     MCP servers' tools as Maggie tools
  speech.py         speech-to-text, the cloned voice and the voice cache
  audio.py          microphone recording with an adaptive noise threshold
  wake.py           wake word and hotkey (custom_wake.py trains "Hey Maggie")
  telegram_bot.py   phone control (notify.py sends notes to the phone)
  receptionist.py   the public assistant bot
  google_api.py     Google Calendar and Gmail
  ui.py             the floating robot, chat box and dialogs
  config.py         settings from .env
  tools/            everything she can do, one file per area
  data/intents.json phrases for tool routing
train_wake.py       wake-word training (train_wake_word.bat)
google_setup.py     one-time Google sign-in (google_setup.bat)
mcp_servers.json    the MCP servers to start with Maggie
```

## Troubleshooting

`maggie.log` shows what she heard, which tools she used and any errors (past 5 MB it rolls over to
`maggie.old.log`). Common lines:
- `(mic: ... peak 105)` with a low peak: the microphone is too quiet or muted. Check Windows Sound settings.
- `(wake word almost: score 0.25 ...)`: run `train_wake_word.bat`, or lower `WAKE_THRESHOLD`.
- `rate limited on ...`: a free limit was reached; she switches models and retries.
- `SETUP PROBLEM: ...`: something in `.env` is missing.

## Credits

Built by Abdul Kalam Quraishi with Kiro, an AI coding agent. Maggie stands on Coqui TTS (XTTS-v2), openWakeWord,
fastembed, the Model Context Protocol and Playwright MCP, and the free tiers of Groq, NVIDIA and Google Gemini.

## License

MIT, see `LICENSE`. The XTTS-v2 voice model, downloaded on the first run, has its own license (Coqui Public Model
License, non-commercial).
