import hashlib
import json
import logging
import math
import os
import struct
import time
import wave
import shutil
import subprocess
import uuid
from pathlib import Path

import edge_tts
import requests
from PIL import Image, ImageDraw, ImageFont
from supabase import create_client

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("ai_content_generator")

W, H = 1080, 1920
BUCKET = "reels"
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
VOICE = os.getenv("ARABIC_TTS_VOICE", "ar-SA-HamedNeural")
CATEGORIES = [
    ("technical", "Practical technology education, digital safety, and useful technical knowledge"),
    ("services_ad", "A direct promotional video introducing custom app development and smart digital services"),
    ("ai_tools", "Artificial intelligence concepts, tools, and practical everyday applications"),
]


def env(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def run(command):
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        stderr = (result.stderr or "").strip()
        command_name = Path(command[0]).name if command else "command"
        raise RuntimeError(
            f"{command_name} failed with exit code {result.returncode}. "
            f"Details: {stderr[-6000:] or 'No stderr output was provided.'}"
        )
    return result


def _parse_json_object(raw):
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3].strip()
    start = text.find("{")
    if start < 0:
        raise json.JSONDecodeError("No JSON object found", text, 0)
    value, end = json.JSONDecoder().raw_decode(text[start:])
    if text[start + end:].strip() or not isinstance(value, dict):
        raise json.JSONDecodeError("Invalid JSON object or trailing text", text, start + end)
    return value


def post_gemini_with_retry(api_key, request_body, model=None):
    """Retry temporary Gemini overloads and transient network failures."""
    model = model or MODEL
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    retryable_statuses = {408, 429, 500, 502, 503, 504}
    max_attempts = 5

    for attempt in range(max_attempts):
        try:
            response = requests.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=request_body,
                timeout=150,
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt == max_attempts - 1:
                raise RuntimeError(
                    f"Gemini request failed after {max_attempts} attempts due to a network error: {exc}"
                ) from exc
            delay = min(8 * (2 ** attempt), 60)
            log.warning(
                "Gemini network error on attempt %s/%s; retrying in %ss: %s",
                attempt + 1, max_attempts, delay, exc,
            )
            time.sleep(delay)
            continue

        if response.ok:
            return response

        if response.status_code not in retryable_statuses or attempt == max_attempts - 1:
            detail = response.text[:1000].replace(api_key, "[REDACTED]")
            raise RuntimeError(f"Gemini failed: HTTP {response.status_code}: {detail}")

        retry_after = response.headers.get("Retry-After", "").strip()
        delay = int(retry_after) if retry_after.isdigit() else min(8 * (2 ** attempt), 60)
        delay = min(max(delay, 1), 90)
        log.warning(
            "Gemini temporary HTTP %s on attempt %s/%s; retrying in %ss.",
            response.status_code, attempt + 1, max_attempts, delay,
        )
        time.sleep(delay)

    raise RuntimeError("Gemini request exhausted retry attempts.")



def gemini_model_candidates():
    """Return the configured primary model followed by free-tier fallback candidates."""
    configured = os.getenv(
        "GEMINI_FALLBACK_MODELS",
        "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
    )
    candidates = [MODEL]
    candidates.extend(item.strip() for item in configured.split(",") if item.strip())
    return list(dict.fromkeys(candidates))


def post_gemini_with_fallback(api_key, request_body, excluded_models=None):
    """Try available models in order, skipping models that already truncated a response."""
    excluded = set(excluded_models or ())
    models = [model for model in gemini_model_candidates() if model not in excluded]
    if not models:
        raise RuntimeError("No untried Gemini models remain after invalid/truncated responses.")

    last_error = None
    for index, model in enumerate(models):
        try:
            response = post_gemini_with_retry(api_key, request_body, model=model)
            response.gemini_model = model
            if index:
                log.warning("Gemini fallback model succeeded: %s", model)
            else:
                log.info("Gemini model succeeded: %s", model)
            return response
        except RuntimeError as exc:
            message = str(exc).lower()
            transient = any(
                marker in message for marker in (
                    "http 408", "http 429", "http 500", "http 502",
                    "http 503", "http 504", "network error",
                )
            )
            if not transient or index == len(models) - 1:
                raise
            last_error = exc
            log.warning(
                "Gemini model %s remains unavailable after retries; switching to %s.",
                model, models[index + 1],
            )
    raise RuntimeError("All configured Gemini models failed.") from last_error


def validate_arabic_tashkeel(text):
    """Reject narration that is too sparsely vowelled for reliable Arabic TTS."""
    letters = sum(1 for char in text if "\u0621" <= char <= "\u064A" or char == "\u0671")
    marks = sum(1 for char in text if "\u064B" <= char <= "\u065F" or char == "\u0670")
    if letters < 20 or marks < letters * 0.55:
        raise RuntimeError(
            f"Arabic narration lacks sufficient tashkeel (letters={letters}, marks={marks})."
        )


def generate_script(api_key, category, label):
    prompt = f"""
Create one concise, practical Instagram Reel script about: {label}.
Requirements:
- Spoken script: Modern Standard Arabic only, fully and accurately vowelled (tashkeel) on every spoken word, including grammatical endings, shadda and sukun; 45-60 Arabic words before the fixed CTA. Never leave an Arabic word partially vowelled.
- Use a truthful hook, one useful explanation, and one practical action. No invented statistics or claims.
- Caption: concise Arabic fusha with 3-5 relevant hashtags. Do not mention numeric prices; use only the phrase «بِأَسْعَارٍ رَمْزِيَّةٍ».
- Topic and all scene text: English only.
- Exactly five scenes; each heading is 2-5 words and each body is one short sentence.
- Return only one JSON object with topic, script, caption, scenes. No Markdown.
"""
    compact_prompt = f"""
Write a SHORT Instagram Reel about {label}.
Return only JSON: topic (English), script (45-55 fully and accurately vowelled Modern Standard Arabic words, with correct grammatical endings, shadda and sukun; no partially vowelled words), caption (Arabic + 3-5 hashtags), scenes (exactly 5 objects, each with short English heading and one short English body sentence).
Use a truthful hook, one useful tip and no invented facts. No Markdown or extra text.
"""
    schema = {
        "type": "OBJECT",
        "properties": {
            "topic": {"type": "STRING"},
            "script": {"type": "STRING"},
            "caption": {"type": "STRING"},
            "scenes": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "heading": {"type": "STRING"},
                        "body": {"type": "STRING"},
                    },
                    "required": ["heading", "body"],
                },
            },
        },
        "required": ["topic", "script", "caption", "scenes"],
    }

    data = None
    excluded_models = set()
    profiles = [
        (prompt, 8192),
        (compact_prompt, 8192),
        (compact_prompt, 8192),
    ]
    last_problem = "unknown generation error"

    for attempt, (task, output_limit) in enumerate(profiles, start=1):
        request_body = {
            "contents": [{"role": "user", "parts": [{"text": task}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": schema,
                "thinkingConfig": {"thinkingLevel": "LOW"},
                "maxOutputTokens": output_limit,
                "candidateCount": 1,
            },
        }
        try:
            response = post_gemini_with_fallback(
                api_key, request_body, excluded_models=excluded_models
            )
        except RuntimeError as exc:
            last_problem = str(exc)
            if attempt == len(profiles):
                raise RuntimeError(
                    f"Gemini generation failed after {attempt} adaptive attempts: {last_problem}"
                ) from exc
            log.warning("Gemini request attempt %s/%s failed; adapting request: %s",
                        attempt, len(profiles), exc)
            continue

        payload = response.json()
        candidates = payload.get("candidates") or []
        if not candidates:
            last_problem = "Gemini returned no candidate"
            log.warning("%s; promptFeedback=%s", last_problem,
                        json.dumps(payload.get("promptFeedback", {}), ensure_ascii=False)[:500])
            continue

        candidate = candidates[0]
        finish_reason = candidate.get("finishReason", "UNKNOWN")
        raw = "".join(
            part.get("text", "")
            for part in ((candidate.get("content") or {}).get("parts") or [])
            if isinstance(part, dict) and not part.get("thought")
        )
        if finish_reason == "MAX_TOKENS":
            model = getattr(response, "gemini_model", MODEL)
            excluded_models.add(model)
            last_problem = f"{model} exhausted output tokens"
            log.warning(
                "Gemini attempt %s/%s hit MAX_TOKENS (model=%s, chars=%s); "
                "lower thinking is already enabled; retrying with a compact prompt on another model.",
                attempt, len(profiles), model, len(raw),
            )
            continue
        if not raw.strip():
            last_problem = f"Gemini returned empty content; finishReason={finish_reason}"
            log.warning("%s", last_problem)
            continue

        try:
            data = _parse_json_object(raw)
            break
        except json.JSONDecodeError as exc:
            last_problem = f"invalid JSON ({exc.msg}); finishReason={finish_reason}; chars={len(raw)}"
            log.warning("Gemini attempt %s/%s returned invalid JSON: %s",
                        attempt, len(profiles), last_problem)

    if data is None:
        raise RuntimeError(
            f"Gemini could not produce a complete JSON script after {len(profiles)} "
            f"adaptive attempts. Last issue: {last_problem}"
        )

    if not all(isinstance(data.get(k), str) and data[k].strip()
               for k in ("topic", "script", "caption")):
        raise RuntimeError("Generated script is missing required text fields.")
    scenes = data.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != 5:
        raise RuntimeError("Generated script must contain exactly five scenes.")
    data["scenes"] = [
        {"heading": str(scene.get("heading", ""))[:80],
         "body": str(scene.get("body", ""))[:180]}
        for scene in scenes if isinstance(scene, dict)
    ]
    if len(data["scenes"]) != 5 or any(
        not scene["heading"].strip() or not scene["body"].strip()
        for scene in data["scenes"]
    ):
        raise RuntimeError("Each scene must have a non-empty heading and body.")
    if any("\u0600" <= char <= "\u06FF" for char in data["topic"]):
        raise RuntimeError("Arabic characters are not allowed in the English topic.")
    for field in ("script", "caption"):
        if not any("\u0600" <= char <= "\u06FF" for char in data[field]):
            raise RuntimeError(f"Missing Arabic text in {field}.")
    for scene in data["scenes"]:
        if any("\u0600" <= char <= "\u06FF"
               for field in ("heading", "body") for char in scene[field]):
            raise RuntimeError("Arabic characters are not allowed in on-screen text.")

    letters = sum(1 for char in data["script"]
                  if "\u0621" <= char <= "\u064A" or char == "\u0671")
    marks = sum(1 for char in data["script"]
                if "\u064B" <= char <= "\u065F" or char == "\u0670")
    if letters < 20 or marks < letters * 0.55:
        raise RuntimeError(
            f"Arabic narration lacks full tashkeel (letters={letters}, marks={marks})."
        )

    cta = (
        "تَابِعِ الْحِسَابَ لِلْمَزِيدِ مِنَ الْمَحْتَوَى الْمُفِيدِ، "
        "وَإِذَا أَرَدْتَ تَطْبِيقًا أَوْ حَلًّا ذَكِيًّا لِفِكْرَتِكَ، فَأُقَدِّمُهُ لَكَ بِأَسْعَارٍ رَمْزِيَّةٍ تُنَاسِبُ احْتِيَاجَكَ. رَاسِلْنِي لِنَبْدَأَ."
    )
    data["script"] = f"{data['script'].rstrip()} {cta}"
    data["caption"] = (
        f"{data['caption'].rstrip()}\n\n"
        "هل تريد فيديو احترافياً لفكرتك أو مشروعك؟ أستطيع تنفيذه لك. "
        "راسلني عبر الرسائل الخاصة على هذا الحساب."
    )
    data["scenes"].append({
        "heading": "YOUR IDEA, A REAL APP",
        "body": "Custom apps and practical AI solutions at symbolic prices. Message me.",
    })
    if not 65 <= len(data["script"].split()) <= 115:
        raise RuntimeError("Final narration length is outside the supported range.")
    return data

def wrap_text(draw, text, font, max_width):
    words = str(text).split()
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def render_scene(path, heading, body, index, font_path):
    """Create a distinct Arabic-audience-friendly tech visual using original vector artwork only."""
    image = Image.new("RGB", (W, H), "#071321")
    draw = ImageDraw.Draw(image)
    # Layered midnight-blue backdrop with teal/amber glow and a restrained grid.
    for x in range(0, W, 90):
        draw.line((x, 0, x, H), fill="#10283A", width=1)
    for y in range(0, H, 90):
        draw.line((0, y, W, y), fill="#10283A", width=1)
    draw.ellipse((720, 180, 1320, 780), fill="#103747")
    draw.ellipse((-260, 1180, 360, 1800), fill="#142B4B")
    title_font = ImageFont.truetype(font_path, 76)
    body_font = ImageFont.truetype(font_path, 54)
    small_font = ImageFont.truetype(font_path, 34)
    accent = ["#42D6C4", "#F0B66C", "#8C9EFF", "#63D9A6", "#E49BD0", "#6EC4F2"][((index - 1) % 6)]
    key = (heading + " " + body).lower()

    # Every scene gets a recognizable object composition; no people, faces or silhouettes.
    cx, cy = W // 2, 650
    if any(k in key for k in ("security", "cyber", "protect", "privacy", "password", "safe")):
        # Shield + lock + orbiting data nodes.
        points = [(cx, 300), (cx + 245, 395), (cx + 205, 700), (cx, 865),
                  (cx - 205, 700), (cx - 245, 395), (cx, 300)]
        draw.line(points, fill=accent, width=18, joint="curve")
        draw.rounded_rectangle((cx - 92, 485, cx + 92, 675), radius=28, outline="#F4F7FA", width=14)
        draw.arc((cx - 60, 415, cx + 60, 570), 180, 360, fill="#F4F7FA", width=14)
        draw.ellipse((cx - 18, 545, cx + 18, 581), fill=accent)
        draw.line((cx, 580, cx, 625), fill=accent, width=12)
    elif any(k in key for k in ("autom", "workflow", "process", "system", "task", "connect")):
        # Connected automation nodes with a moving-signal motif.
        nodes = [(170, 500), (540, 350), (900, 500), (540, 820)]
        for a, b in ((0,1),(1,2),(2,3),(3,0)):
            draw.line((*nodes[a], *nodes[b]), fill="#347E89", width=14)
        for n, (nx, ny) in enumerate(nodes):
            draw.ellipse((nx-105, ny-105, nx+105, ny+105), outline=accent, width=12)
            draw.ellipse((nx-60, ny-60, nx+60, ny+60), fill="#17384E", outline="#E9F1F5", width=5)
            draw.text((nx, ny), ["IDEA", "AI", "ACTION", "RESULT"][n], font=small_font, fill="#F5F8FA", anchor="mm")
    elif any(k in key for k in ("growth", "analytics", "data", "metric", "reach", "engage")):
        # Analytics dashboard with bars, chart and KPI tiles.
        draw.rounded_rectangle((125, 300, 955, 900), radius=42, fill="#102A42", outline=accent, width=8)
        for j, h in enumerate((170, 260, 340, 430, 520)):
            x = 230 + j * 125
            draw.rounded_rectangle((x, 820-h, x+72, 820), radius=18, fill=accent if j == 4 else "#347E89")
        draw.line((190, 700, 340, 610, 475, 650, 625, 470, 790, 390), fill="#F0B66C", width=12)
        for x, y in ((190,700),(340,610),(475,650),(625,470),(790,390)):
            draw.ellipse((x-15,y-15,x+15,y+15), fill="#F0B66C")
    else:
        # Product/app showcase: phone with layered app cards and interface details.
        draw.ellipse((cx-330, 820, cx+330, 900), fill="#030A12")
        draw.rounded_rectangle((cx-205, 260, cx+205, 930), radius=62, fill="#0D1D2D", outline=accent, width=12)
        draw.rounded_rectangle((cx-175, 295, cx+175, 895), radius=38, fill="#132F49")
        draw.rounded_rectangle((cx-60, 315, cx+60, 328), radius=8, fill="#6D8798")
        for j, color in enumerate((accent, "#F0B66C", "#819BFF")):
            yy = 405 + j*145
            draw.rounded_rectangle((cx-135, yy, cx+135, yy+112), radius=22, fill="#1C4560", outline=color, width=5)
            draw.ellipse((cx-105, yy+30, cx-55, yy+80), fill=color)
            draw.rounded_rectangle((cx-30, yy+30, cx+95, yy+42), radius=6, fill="#EAF2F6")
            draw.rounded_rectangle((cx-30, yy+55, cx+65, yy+66), radius=6, fill="#83A5B7")

    # Scene label and clear, readable English screen text; narration remains Arabic.
    draw.text((W - 90, 170), f"CONCEPT  {index:02d}", font=small_font, fill=accent, anchor="ra")
    draw.rounded_rectangle((55, 1110, 1025, 1695), radius=42, fill="#091A2B", outline="#24516A", width=4)
    y = 1220
    for line in wrap_text(draw, heading, title_font, 820)[:2]:
        draw.text((W // 2, y), line, font=title_font, fill="#FFFFFF", anchor="mm")
        y += 105
    y += 30
    for line in wrap_text(draw, body, body_font, 820)[:3]:
        draw.text((W // 2, y), line, font=body_font, fill="#C8D9E7", anchor="mm")
        y += 82
    draw.rounded_rectangle((170, 1780, 910, 1790), radius=5, fill="#24445A")
    draw.rounded_rectangle((170, 1780, 170 + int(740 * min(1, index / 6)), 1790), radius=5, fill=accent)
    image.save(path, quality=96)


async def make_voice(text, output):
    communicate = edge_tts.Communicate(text=text, voice=VOICE, rate="-5%")
    await communicate.save(str(output))



def create_original_music(output_path, duration=65, sample_rate=22050):
    """Synthesize an original ambient electronic music bed without external tracks."""
    chords=[(220.0,261.63,329.63),(196.0,246.94,293.66),(174.61,220.0,261.63),(196.0,246.94,293.66)]
    total=int(duration*sample_rate)
    with wave.open(str(output_path),"wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(sample_rate)
        for start in range(0,total,8192):
            block=bytearray()
            for i in range(start,min(start+8192,total)):
                t=i/sample_rate; chord=chords[int(t//8)%len(chords)]
                fade=min(1.0,t/2.0)*min(1.0,max(0.0,(duration-t)/3.0))
                pad=(0.52*math.sin(2*math.pi*chord[0]*t)+0.30*math.sin(2*math.pi*chord[1]*t)+0.18*math.sin(2*math.pi*chord[2]*t))
                block.extend(struct.pack("<h",int(max(-1.0,min(1.0,pad*fade*0.20))*32767)))
            wav.writeframesraw(block)



def render_scene_overlay(path, heading, body, index, font_path):
    """Render a transparent title panel over real footage; no static full-screen cards."""
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    title_font = ImageFont.truetype(font_path, 68)
    body_font = ImageFont.truetype(font_path, 42)
    small_font = ImageFont.truetype(font_path, 28)
    accent = [(66, 214, 196, 255), (181, 140, 255, 255),
              (113, 224, 181, 255), (255, 179, 107, 255),
              (114, 167, 255, 255), (255, 141, 184, 255)][(index - 1) % 6]
    draw.rounded_rectangle((52, 1270, 1028, 1810), radius=42,
                           fill=(5, 15, 29, 205), outline=(255, 255, 255, 70), width=3)
    draw.rounded_rectangle((52, 1270, 70, 1810), radius=9, fill=accent)
    draw.text((112, 1330), f"FIELD NOTE / {index:02d}", font=small_font, fill=accent)
    y = 1410
    for line in wrap_text(draw, heading, title_font, 820)[:2]:
        draw.text((112, y), line, font=title_font, fill=(255, 255, 255, 255))
        y += 88
    y += 14
    for line in wrap_text(draw, body, body_font, 820)[:3]:
        draw.text((112, y), line, font=body_font, fill=(225, 235, 245, 255))
        y += 58
    overlay.save(path)


def build_video(workdir, scenes, clip_paths, audio_path, music_path, output_path):
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("FFmpeg and ffprobe are required.")
    if len(scenes) < 2 or len(clip_paths) != len(scenes):
        raise RuntimeError("Every scene must have one distinct validated video clip.")

    font_candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    font = next((p for p in font_candidates if Path(p).is_file()), None)
    if not font:
        raise RuntimeError("DejaVu Arabic-compatible font not found.")

    audio_probe = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(audio_path)],
        check=True, capture_output=True, text=True,
    )
    audio_duration = float(json.loads(audio_probe.stdout).get("format", {}).get("duration", 0))
    if not 25 <= audio_duration <= 60:
        raise RuntimeError(
            f"Narration duration is outside the supported 25-60s range: {audio_duration:.2f}s"
        )

    transition = 0.42
    clip_duration = (audio_duration + transition * (len(clip_paths) - 1)) / len(clip_paths)
    accents = ["0x23D5C5", "0xB58CFF", "0x71E0B5", "0xFFB36B", "0x72A7FF", "0xFF8DB8"]
    transitions = ["smoothleft", "fade", "wipeup", "circleopen", "smoothright", "fade"]
    inputs, filters = [], []

    for i, (scene, clip_path) in enumerate(zip(scenes, clip_paths)):
        overlay_path = workdir / f"overlay_{i + 1:02d}.png"
        render_scene_overlay(overlay_path, scene["heading"], scene["body"], i + 1, font)
        inputs += ["-stream_loop", "-1", "-i", str(clip_path),
                   "-loop", "1", "-framerate", "30", "-t",
                   f"{clip_duration:.3f}", "-i", str(overlay_path)]
        accent = accents[i % len(accents)]
        filters.append(
            f"[{2*i}:v]scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H},fps=30,trim=duration={clip_duration:.3f},"
            f"settb=AVTB,setpts=PTS-STARTPTS,setsar=1[base{i}]"
        )
        filters.append(
            f"[{2*i+1}:v]format=rgba[overlay{i}]"
        )
        filters.append(
            f"[base{i}][overlay{i}]overlay=shortest=1:format=auto,"
            f"drawbox=x='(iw-260)*(0.5+0.5*sin(t*1.35+{i}))':"
            f"y=190:w=260:h=6:color={accent}@0.85:t=fill,"
            f"format=yuv420p[v{i}]"
        )

    previous = "v0"
    elapsed = clip_duration - transition
    for i in range(1, len(clip_paths)):
        output_label = f"mix{i}"
        filters.append(
            f"[{previous}][v{i}]xfade=transition={transitions[(i - 1) % len(transitions)]}:"
            f"duration={transition}:offset={elapsed:.3f}[{output_label}]"
        )
        previous = output_label
        elapsed += clip_duration - transition

    voice_index = len(clip_paths) * 2
    music_index = voice_index + 1
    filters.extend([
        f"[{voice_index}:a]aresample=48000,asetpts=PTS-STARTPTS[voice]",
        f"[{music_index}:a]atrim=duration={audio_duration:.3f},"
        "volume=0.16,aresample=48000,asetpts=PTS-STARTPTS[music]",
        "[voice]asplit=2[voice_sc][voice_mix]",
        "[music][voice_sc]sidechaincompress="
        "threshold=0.025:ratio=8:attack=20:release=450[ducked]",
        "[voice_mix][ducked]amix=inputs=2:duration=first:"
        "dropout_transition=2,alimiter=limit=0.95[aout]",
    ])

    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        *inputs, "-i", str(audio_path), "-i", str(music_path),
        "-filter_complex", ";".join(filters),
        "-map", f"[{previous}]", "-map", "[aout]",
        "-t", f"{audio_duration:.3f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "19",
        "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", str(output_path),
    ]
    run(command)

    probe = subprocess.run(
        [ffprobe, "-v", "error",
         "-show_entries", "stream=codec_type,codec_name,width,height",
         "-show_entries", "format=duration", "-of", "json", str(output_path)],
        check=True, capture_output=True, text=True,
    )
    meta = json.loads(probe.stdout)
    video = next((item for item in meta.get("streams", [])
                  if item.get("codec_type") == "video"), None)
    audio = next((item for item in meta.get("streams", [])
                  if item.get("codec_type") == "audio"), None)
    duration = float(meta.get("format", {}).get("duration", 0))
    if not video or video.get("codec_name") != "h264" or video.get("width") != W or video.get("height") != H:
        raise RuntimeError("Rendered video failed H.264 portrait validation.")
    if not audio or audio.get("codec_name") != "aac" or abs(duration - audio_duration) > 1.0:
        raise RuntimeError(
            f"Rendered audio/duration validation failed: {duration:.1f}s vs {audio_duration:.1f}s"
        )
    if output_path.stat().st_size < 300_000:
        raise RuntimeError("Rendered video is unexpectedly small.")
    log.info(
        "Footage-based Reel rendered: %sx%s, %.2fs, %s real video scenes, "
        "transitions and ducked original music.",
        W, H, duration, len(clip_paths),
    )

def register_upload(video_path, data, category):
    supabase = create_client(env("SUPABASE_URL"), env("SUPABASE_SERVICE_KEY"))
    job_id = f"ai-reel-{uuid.uuid4().hex}"
    object_path = f"generated/{job_id}.mp4"
    try:
        with video_path.open("rb") as handle:
            supabase.storage.from_(BUCKET).upload(
                object_path, handle.read(),
                file_options={"content-type": "video/mp4", "cache-control": "3600", "upsert": "false"},
            )
        signed = supabase.storage.from_(BUCKET).create_signed_url(object_path, 7 * 24 * 3600)
        url = signed.get("signedURL") or signed.get("signedUrl") or signed.get("signed_url")
        if not url:
            raise RuntimeError("Supabase did not return a signed URL.")
        script_hash = hashlib.sha256(data["script"].strip().encode("utf-8")).hexdigest()
        providers = sorted({item.get("provider", "unknown") for item in data.get("footage_manifest", [])})
        provider_label = "+".join(providers) if providers else "unknown"
        record = {
            "job_id": job_id, "category": category, "topic": data["topic"],
            "angle": f"Modern Standard Arabic spoken educational Reel; footage_source={provider_label}; version=5", "script_text": data["script"],
            "script_hash": script_hash, "ig_caption": data["caption"],
            "yt_title": data["caption"].splitlines()[0][:95], "yt_description": data["caption"],
            "final_video_url": url,
        }
        supabase.table("content_history").insert(record).execute()
    except Exception:
        try:
            supabase.storage.from_(BUCKET).remove([object_path])
        except Exception:
            log.exception("Storage cleanup failed after registration error.")
        raise
    output_file = os.getenv("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a", encoding="utf-8") as handle:
            handle.write(f"job_id={job_id}\n")
    log.info("AI_REEL_READY job_id=%s category=%s", job_id, category)
    return job_id



def generate_offline_script(category, label):
    """Create a distinct, fully vowelled script for each scheduled content pillar."""
    log.warning("Using the built-in offline script; no paid or metered content API is called.")
    scripts = {
        "technical": {
            "topic": "Three Simple Habits For Safer Digital Work",
            "script": (
                "لِحِمَايَةِ مَعْلُومَاتِكَ الرَّقْمِيَّةِ، اِبْدَأْ بِخُطُوَاتٍ بَسِيطَةٍ وَمُهِمَّةٍ. "
                "اِسْتَخْدِمْ كَلِمَاتِ مُرُورٍ قَوِيَّةً وَمُخْتَلِفَةً لِكُلِّ حِسَابٍ. "
                "وَفَعِّلِ الْمُصَادَقَةَ الثُّنَائِيَّةَ كُلَّمَا تَوَفَّرَتْ. "
                "وَلَا تَفْتَحِ الرَّوَابِطَ الْمَجْهُولَةَ، حَتَّى لَوْ بَدَتِ الرِّسَالَةُ مُقْنِعَةً. "
                "وَاحْرِصْ عَلَى تَحْدِيثِ أَجْهِزَتِكَ وَنُسْخِ مَلَفَّاتِكَ الْمُهِمَّةِ. "
                "عَادَاتٌ صَغِيرَةٌ تَصْنَعُ فَرْقًا كَبِيرًا فِي أَمَانِكَ الرَّقْمِيِّ."
            ),
            "caption": "خُطُوَاتٌ بَسِيطَةٌ تُعَزِّزُ أَمَانَكَ الرَّقْمِيَّ. #تقنية #أمن_رقمي #توعية",
            "scenes": [
                {"heading": "PROTECT YOUR ACCOUNTS", "body": "Use a unique strong password for every account."},
                {"heading": "ADD AN EXTRA LAYER", "body": "Enable two-factor authentication wherever possible."},
                {"heading": "CHECK BEFORE YOU CLICK", "body": "Avoid unexpected links and suspicious messages."},
                {"heading": "KEEP DEVICES UPDATED", "body": "Install trusted security and software updates."},
                {"heading": "BACK UP IMPORTANT FILES", "body": "Keep a separate copy of essential information."},
            ],
        },
        "services_ad": {
            "topic": "Your Idea Can Become A Practical Digital Solution",
            "script": (
                "هَلْ لَدَيْكَ فِكْرَةٌ تُرِيدُ تَحْوِيلَهَا إِلَى تَطْبِيقٍ أَوْ خِدْمَةٍ رَقْمِيَّةٍ؟ "
                "أُسَاعِدُكَ عَلَى تَطْوِيرِ تَطْبِيقَاتٍ تُنَظِّمُ الْعَمَلَ، وَتُسَهِّلُ خِدْمَةَ الْعُمَلَاءِ، "
                "وَتَجْمَعُ احْتِيَاجَاتِ مَشْرُوعِكَ فِي تَجْرِبَةٍ وَاضِحَةٍ وَسَهْلَةٍ. "
                "نَبْدَأُ بِفَهْمِ فِكْرَتِكَ، ثُمَّ نُحَوِّلُهَا إِلَى حَلٍّ عَمَلِيٍّ يُنَاسِبُ أَهْدَافَكَ. "
                "خَدَمَاتٌ رَقْمِيَّةٌ وَحُلُولٌ ذَكِيَّةٌ بِأَسْعَارٍ رَمْزِيَّةٍ. "
                "رَاسِلْنِي الْيَوْمَ، وَلْنَبْدَأْ بِتَحْوِيلِ فِكْرَتِكَ إِلَى وَاقِعٍ."
            ),
            "caption": "أُطَوِّرُ تَطْبِيقَاتٍ وَحُلُولًا ذَكِيَّةً بِأَسْعَارٍ رَمْزِيَّةٍ. رَاسِلْنِي لِنَبْدَأَ بِفِكْرَتِكَ. #تطبيقات #حلول_رقمية #ذكاء_اصطناعي",
            "scenes": [
                {"heading": "HAVE AN IDEA?", "body": "Turn a clear business need into a useful digital product."},
                {"heading": "CUSTOM APPLICATIONS", "body": "Build apps around your workflow and customer needs."},
                {"heading": "SMART DIGITAL SOLUTIONS", "body": "Bring services and requests together in one place."},
                {"heading": "BUILT AROUND YOUR GOALS", "body": "Start with your idea and shape a practical solution."},
                {"heading": "LET'S BUILD IT", "body": "Message us to discuss your next digital project."},
            ],
        },
        "ai_tools": {
            "topic": "How Artificial Intelligence Helps With Everyday Tasks",
            "script": (
                "لَمْ يَعُدِ الذَّكَاءُ الِاصْطِنَاعِيُّ مُجَرَّدَ فِكْرَةٍ بَعِيدَةٍ؛ بَلْ أَصْبَحَ أَدَاةً يَوْمِيَّةً. "
                "يُمْكِنُهُ تَلْخِيصُ الْمَعْلُومَاتِ، وَتَرْتِيبُ الْأَفْكَارِ، وَالْمُسَاعَدَةُ فِي إِنْجَازِ الْمَهَامِّ. "
                "وَلَكِنَّ النَّتَائِجَ تَحْتَاجُ دَائِمًا إِلَى مُرَاجَعَةٍ وَتَحَقُّقٍ مِنْ صِحَّتِهَا. "
                "اِبْدَأْ بِمُهِمَّةٍ وَاحِدَةٍ مُتَكَرِّرَةٍ، وَجَرِّبْ أَدَاةً مُنَاسِبَةً لِتَوْفِيرِ وَقْتِكَ. "
                "وَتَذَكَّرْ أَنَّ الْحُكْمَ الْبَشَرِيَّ يَبْقَى أَسَاسِيًّا فِي اتِّخَاذِ الْقَرَارِ."
            ),
            "caption": "اِسْتَخْدِمِ الذَّكَاءَ الِاصْطِنَاعِيَّ بِوَعْيٍ لِتَنْجِزَ مَهَامَّكَ بِكَفَاءَةٍ. #ذكاء_اصطناعي #تقنية #إنتاجية",
            "scenes": [
                {"heading": "AI IN DAILY LIFE", "body": "Artificial intelligence can support routine tasks."},
                {"heading": "SUMMARIZE INFORMATION", "body": "Turn long material into a clear starting summary."},
                {"heading": "ORGANIZE YOUR IDEAS", "body": "Use AI to structure notes and brainstorm options."},
                {"heading": "VERIFY THE OUTPUT", "body": "Review important details before relying on results."},
                {"heading": "KEEP HUMAN JUDGMENT", "body": "Use AI as an assistant, not a replacement for decisions."},
            ],
        },
    }
    if category not in scripts:
        raise RuntimeError(f"Unsupported content category: {category}")
    data = dict(scripts[category])
    if category == "services_ad":
        data["scenes"].append({
            "heading": "SYMBOLIC PRICES",
            "body": "Custom apps and smart digital solutions at symbolic prices. Message us.",
        })
    validate_arabic_tashkeel(data["script"])
    return data


def main():
    import asyncio
    # Scheduled slots assign a distinct content pillar to each daily Reel.
    # The fallback rotation remains available for manual runs.
    import datetime
    requested_pillar = os.getenv("CONTENT_PILLAR", "").strip()
    category_map = {name: (name, label) for name, label in CATEGORIES}
    if requested_pillar:
        if requested_pillar not in category_map:
            raise RuntimeError(f"Unsupported CONTENT_PILLAR: {requested_pillar}")
        category, label = category_map[requested_pillar]
    else:
        rotation = [CATEGORIES[0]] * 5 + [CATEGORIES[1]] * 3 + [CATEGORIES[2]] * 2
        category, label = rotation[datetime.datetime.now(datetime.timezone.utc).timetuple().tm_yday % len(rotation)]
    video_engine = os.getenv("VIDEO_ENGINE", "agnes").strip().lower()
    if video_engine == "agnes":
        from video_generation_manager import validate_video_provider_config
        validate_video_provider_config(video_engine)
    elif video_engine != "pixabay":
        raise RuntimeError(f"Unsupported VIDEO_ENGINE={video_engine!r}.")
    data = generate_offline_script(category, label)
    workdir = Path("ai_reel_work")
    workdir.mkdir(exist_ok=True)
    audio = workdir / "narration.mp3"
    music = workdir / "original_ambient_music.wav"
    video = workdir / "final_reel.mp4"
    asyncio.run(make_voice(data["script"], audio))
    create_original_music(music, duration=65)
    if video_engine == "agnes":
        from video_generation_manager import generate_ai_scene_videos
        clip_paths, footage_manifest = generate_ai_scene_videos(
            data["scenes"], data["topic"], workdir / "ai_generated_scenes"
        )
    elif video_engine == "pixabay":
        # Explicitly selected backup path only; scheduled production uses real AI video.
        from video_source_manager import download_scene_videos
        clip_paths, footage_manifest = download_scene_videos(
            data["scenes"], workdir / "footage"
        )
    else:
        raise RuntimeError(
            f"Unsupported VIDEO_ENGINE={video_engine!r}. "
            "Use 'agnes' for AI-generated video or explicitly select 'pixabay' "
            "for the separate licensed-stock backup."
        )
    data["footage_manifest"] = footage_manifest
    credits = []
    has_pexels = any(item.get("provider") == "Pexels" for item in footage_manifest)
    for item in footage_manifest:
        if item.get("provider") == "Agnes AI":
            continue
        if item.get("license") in {"CC0", "Public domain"}:
            continue
        creator = item.get("artist") or item.get("credit") or "Unknown creator"
        credits.append(
            f'{creator} — {item.get("title", "Video")}: '
            f'{item.get("source_page", "")} ({item.get("license", "")})'
        )
    if has_pexels:
        credits.insert(0, "Videos provided by Pexels: https://www.pexels.com/")
    if credits:
        data["caption"] += "\n\nFootage credits:\n" + "\n".join(credits)
    build_video(workdir, data["scenes"], clip_paths, audio, music, video)
    register_upload(video, data, category)


if __name__ == "__main__":
    main()
