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
    ("ai_tools", "AI tools and digital technology"),
    ("cybersecurity", "Digital awareness and cybersecurity"),
    ("productivity", "Amazing facts, personal growth and productivity"),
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


def post_gemini_with_retry(api_key, request_body):
    """Retry temporary Gemini overloads and transient network failures."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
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


def generate_script(api_key, category, label):
    prompt = f"""
Create a practical Instagram Reel script about: {label}.
- "script" must be Modern Standard Arabic, never dialect, and FULLY VOCALIZED with correct tashkeel on every Arabic word (fatha, damma, kasra, sukoon, shadda, tanween and grammatical endings). Review each word in context for accurate TTS pronunciation.
- Use a compelling truthful hook, useful explanation and practical example. 45-70 Arabic words before the fixed CTA.
- "caption" is Arabic fusha with concise explanation and 3-5 relevant Arabic hashtags; it need not be vowelled.
- "topic", scene headings and scene body text must be ENGLISH ONLY.
- Do not invent statistics, current news, testimonials, or guaranteed outcomes.
- Return exactly one valid JSON object with keys topic, script, caption, scenes. scenes must contain exactly five objects with heading and body. No Markdown.
Shape: {{"topic":"English title","script":"نَصٌّ عَرَبِيٌّ مُشَكَّلٌ","caption":"Arabic caption","scenes":[{{"heading":"English heading","body":"English sentence"}}]}}
"""
    schema = {"type":"OBJECT","properties":{
        "topic":{"type":"STRING"},"script":{"type":"STRING"},"caption":{"type":"STRING"},
        "scenes":{"type":"ARRAY","items":{"type":"OBJECT","properties":{
            "heading":{"type":"STRING"},"body":{"type":"STRING"}},
            "required":["heading","body"]}}},
        "required":["topic","script","caption","scenes"]}
    data = None
    for attempt in range(2):
        task = prompt if not attempt else prompt + "\nRegenerate the entire JSON from scratch; the previous response was malformed or incomplete. Close every string."
        response = post_gemini_with_retry(
            api_key,
            {"contents":[{"role":"user","parts":[{"text":task}]}],
             "generationConfig":{"responseMimeType":"application/json","responseSchema":schema,
               "temperature":0.55,"maxOutputTokens":2600,"candidateCount":1}},
        )
        payload=response.json()
        candidates=payload.get("candidates") or []
        if not candidates:
            raise RuntimeError("Gemini returned no candidate: "+json.dumps(payload.get("promptFeedback",{}),ensure_ascii=False)[:700])
        candidate=candidates[0]
        raw="".join(p.get("text","") for p in ((candidate.get("content") or {}).get("parts") or []) if isinstance(p,dict))
        if not raw.strip():
            raise RuntimeError(f"Gemini returned empty content; finishReason={candidate.get('finishReason')}")
        try:
            data=_parse_json_object(raw)
            break
        except json.JSONDecodeError as exc:
            log.warning("Gemini JSON invalid attempt %s/2; finishReason=%s; chars=%s; error=%s",
                        attempt+1,candidate.get("finishReason"),len(raw),exc.msg)
            if attempt:
                raise RuntimeError(
                    f"Gemini returned invalid/truncated JSON twice; finishReason={candidate.get('finishReason')}; "
                    f"response_chars={len(raw)}; tail={raw[-350:]!r}") from exc

    if not all(isinstance(data.get(k),str) and data[k].strip() for k in ("topic","script","caption")):
        raise RuntimeError("Generated script is missing required text fields.")
    scenes=data.get("scenes")
    if not isinstance(scenes,list) or len(scenes)!=5:
        raise RuntimeError("Generated script must contain exactly five scenes.")
    data["scenes"]=[{"heading":str(s.get("heading",""))[:80],"body":str(s.get("body",""))[:180]}
                    for s in scenes if isinstance(s,dict)]
    if len(data["scenes"])!=5 or any(not x["heading"].strip() or not x["body"].strip() for x in data["scenes"]):
        raise RuntimeError("Each scene must have a non-empty heading and body.")
    if any("\u0600"<=ch<="\u06FF" for ch in data["topic"]):
        raise RuntimeError("Arabic characters are not allowed in the English topic.")
    for field in ("script","caption"):
        if not any("\u0600"<=ch<="\u06FF" for ch in data[field]):
            raise RuntimeError(f"Missing Arabic text in {field}.")
    for scene in data["scenes"]:
        if any("\u0600"<=ch<="\u06FF" for field in ("heading","body") for ch in scene[field]):
            raise RuntimeError("Arabic characters are not allowed in on-screen text.")
    letters=sum(1 for ch in data["script"] if "\u0621"<=ch<="\u064A" or ch=="\u0671")
    marks=sum(1 for ch in data["script"] if "\u064B"<=ch<="\u065F" or ch=="\u0670")
    if letters<20 or marks<letters*0.30:
        raise RuntimeError(f"Arabic narration lacks full tashkeel (letters={letters}, marks={marks}).")
    cta=("تَابِعِ الْحِسَابَ لِلْمَزِيدِ مِنَ الْمُحْتَوَى الْمُفِيدِ، "
         "وَإِذَا أَرَدْتَ فِيدْيُو احْتِرَافِيًّا لِفِكْرَتِكَ أَوْ مَشْرُوعِكَ، "
         "أَسْتَطِيعُ تَنْفِيذَهُ لَكَ. رَاسِلْنِي عَبْرَ الرَّسَائِلِ الْخَاصَّةِ عَلَى هَذَا الْحِسَابِ.")
    data["script"]=f"{data['script'].rstrip()} {cta}"
    data["caption"]=f"{data['caption'].rstrip()}\n\nهل تريد فيديو احترافياً لفكرتك أو مشروعك؟ أستطيع تنفيذه لك. راسلني عبر الرسائل الخاصة على هذا الحساب."
    data["scenes"].append({"heading":"NEED A VIDEO LIKE THIS?","body":"I CREATE VIDEOS FOR YOU. DM ME ON THIS ACCOUNT."})
    if not 65<=len(data["script"].split())<=115:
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
    communicate = edge_tts.Communicate(text=text, voice=VOICE, rate="+3%")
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



def build_video(workdir, scenes, audio_path, music_path, output_path):
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise RuntimeError("FFmpeg and ffprobe are required.")

    font_candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    font = next((p for p in font_candidates if Path(p).is_file()), None)
    if not font:
        raise RuntimeError("DejaVu Arabic-compatible font not found.")
    if len(scenes) < 2:
        raise RuntimeError("A dynamic Reel requires at least two scenes.")

    scene_files = []
    for i, scene in enumerate(scenes, 1):
        path = workdir / f"scene_{i:02d}.png"
        render_scene(path, scene["heading"], scene["body"], i, font)
        scene_files.append(path)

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
    clip_duration = (audio_duration + transition * (len(scene_files) - 1)) / len(scene_files)
    accents = ["0x23D5C5", "0xB58CFF", "0x71E0B5", "0xFFB36B", "0x72A7FF", "0xFF8DB8"]
    transitions = ["smoothleft", "fade", "wipeup", "circleopen", "smoothright", "fade"]
    inputs = []
    filters = []

    for i, path in enumerate(scene_files):
        inputs += [
            "-loop", "1", "-framerate", "30",
            "-t", f"{clip_duration:.3f}", "-i", str(path),
        ]
        accent = accents[i % len(accents)]
        direction = 1 if i % 2 == 0 else -1
        x_expr = (
            f"(iw-iw/zoom)*(0.5+{direction * 0.22:.2f}*sin(on/105))"
        )
        y_expr = (
            f"(ih-ih/zoom)*(0.5+{(-direction) * 0.18:.2f}*cos(on/135))"
        )
        filters.append(
            f"[{i}:v]"
            f"zoompan=z='min(zoom+0.00065,1.075)':"
            f"x='{x_expr}':y='{y_expr}':"
            f"d=1:s={W}x{H}:fps=30,"
            f"trim=duration={clip_duration:.3f},"
            "settb=AVTB,setpts=PTS-STARTPTS,setsar=1,"
            f"drawbox=x='(iw-260)*(0.5+0.5*sin(t*1.35+{i}))':"
            f"y=210:w=260:h=7:color={accent}@0.90:t=fill,"
            f"drawbox=x='(iw-118)*(0.5+0.42*cos(t*1.1+{i}))':"
            f"y='420+90*sin(t*1.7+{i})':w=118:h=118:"
            f"color={accent}@0.16:t=fill,"
            f"drawbox=x=80:y=1680:w='min(920,920*t/{clip_duration:.3f})':"
            f"h=7:color={accent}@0.95:t=fill,"
            f"format=yuv420p[v{i}]"
        )

    previous = "v0"
    elapsed = clip_duration - transition
    for i in range(1, len(scene_files)):
        output_label = f"mix{i}"
        transition_name = transitions[(i - 1) % len(transitions)]
        filters.append(
            f"[{previous}][v{i}]"
            f"xfade=transition={transition_name}:"
            f"duration={transition}:offset={elapsed:.3f}[{output_label}]"
        )
        previous = output_label
        elapsed += clip_duration - transition

    voice_index = len(scene_files)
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
    video = next((s for s in meta.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in meta.get("streams", []) if s.get("codec_type") == "audio"), None)
    duration = float(meta.get("format", {}).get("duration", 0))
    if not video or video.get("codec_name") != "h264" or video.get("width") != W or video.get("height") != H:
        raise RuntimeError("Rendered video failed H.264 portrait validation.")
    if not audio or audio.get("codec_name") != "aac" or abs(duration - audio_duration) > 1.0:
        raise RuntimeError(
            f"Rendered audio/duration validation failed: {duration:.1f}s vs {audio_duration:.1f}s"
        )
    if output_path.stat().st_size < 150_000:
        raise RuntimeError("Rendered video is unexpectedly small.")
    log.info(
        "Dynamic Reel rendered: %sx%s, %.2fs, %s animated scenes, varied transitions, "
        "camera movement, animated accents and ducked original music.",
        W, H, duration, len(scene_files),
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
        record = {
            "job_id": job_id, "category": category, "topic": data["topic"],
            "angle": "Modern Standard Arabic spoken educational Reel", "script_text": data["script"],
            "script_hash": script_hash, "ig_caption": data["caption"],
            "yt_title": data["topic"], "yt_description": data["caption"],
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


def main():
    import asyncio
    api_key = env("GEMINI_API_KEY")
    # Daily rotation across the three approved pillars.
    import datetime
    rotation = [CATEGORIES[0]] * 5 + [CATEGORIES[1]] * 3 + [CATEGORIES[2]] * 2
    category, label = rotation[datetime.datetime.now(datetime.timezone.utc).timetuple().tm_yday % len(rotation)]
    data = generate_script(api_key, category, label)
    workdir = Path("ai_reel_work")
    workdir.mkdir(exist_ok=True)
    audio = workdir / "narration.mp3"
    music = workdir / "original_ambient_music.wav"
    video = workdir / "final_reel.mp4"
    asyncio.run(make_voice(data["script"], audio))
    create_original_music(music, duration=65)
    build_video(workdir, data["scenes"], audio, music, video)
    register_upload(video, data, category)


if __name__ == "__main__":
    main()
