import json
import os
import subprocess
import sys
import time
from pathlib import Path

import torch

MODEL_ID = "Wan-AI/Wan2.1-T2V-1.3B-Diffusers"
OUTPUT = Path("/kaggle/working/ai_video_generation_test.mp4")
MANIFEST = Path("/kaggle/working/video_manifest.json")
PROMPT = (
    "Vertical cinematic photorealistic technology commercial, a modern smartphone on a "
    "minimal dark glass desk in a premium creative studio, a human hand naturally interacts "
    "with a luminous holographic interface showing abstract flowing software code and "
    "elegant data visualizations, subtle blue and violet light, realistic reflections, "
    "smooth slow camera push-in with gentle parallax, sophisticated professional lighting, "
    "high detail, physically realistic motion, no readable text, no logos, no watermark."
)

def main():
    if not torch.cuda.is_available():
        raise RuntimeError("Kaggle did not provide a CUDA GPU; refusing CPU video generation.")

    gpu_info = []
    for index in range(torch.cuda.device_count()):
        props = torch.cuda.get_device_properties(index)
        gpu_info.append({
            "name": props.name,
            "total_memory_gb": round(props.total_memory / (1024 ** 3), 2),
        })
    print("GPU devices:", json.dumps(gpu_info))

    print("Installing the open-source video-generation runtime (leaving Kaggle's Torch build intact).")
    subprocess.run([
        sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
        "diffusers==0.36.0", "transformers>=4.46.3,<5", "accelerate>=1.1.1",
        "ftfy", "imageio", "imageio-ffmpeg",
    ], check=True)

    from diffusers import AutoencoderKLWan, WanPipeline
    from diffusers.schedulers.scheduling_unipc_multistep import UniPCMultistepScheduler
    from diffusers.utils import export_to_video

    print("Loading Wan 2.1 T2V 1.3B open model:", MODEL_ID)
    started = time.time()
    vae = AutoencoderKLWan.from_pretrained(
        MODEL_ID, subfolder="vae", torch_dtype=torch.float32
    )
    pipe = WanPipeline.from_pretrained(
        MODEL_ID, vae=vae, torch_dtype=torch.float16
    )
    pipe.scheduler = UniPCMultistepScheduler.from_config(
        pipe.scheduler.config, flow_shift=5.0
    )
    pipe.enable_model_cpu_offload()

    print("Generating exactly one short portrait video. No audio, publishing, or retries.")
    generator = torch.Generator(device="cuda").manual_seed(20261214)
    result = pipe(
        prompt=PROMPT,
        negative_prompt=(
            "static image, frozen frame, slideshow, blurry, low quality, distorted hands, "
            "extra fingers, unreadable text, subtitles, logos, watermark, flicker"
        ),
        height=832,
        width=480,
        num_frames=49,
        num_inference_steps=12,
        guidance_scale=5.0,
        generator=generator,
    )
    frames = result.frames[0]
    export_to_video(frames, str(OUTPUT), fps=16)

    if not OUTPUT.exists() or OUTPUT.stat().st_size < 100_000:
        raise RuntimeError("Generated MP4 is missing or unexpectedly small.")

    manifest = {
        "status": "generated",
        "model": MODEL_ID,
        "license": "Apache-2.0",
        "prompt": PROMPT,
        "resolution": "480x832 portrait",
        "frames": len(frames),
        "fps": 16,
        "duration_seconds": round(len(frames) / 16, 2),
        "inference_steps": 12,
        "gpu": gpu_info,
        "elapsed_seconds": round(time.time() - started, 1),
        "file": OUTPUT.name,
        "file_size_bytes": OUTPUT.stat().st_size,
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("VIDEO_GENERATION_RESULT=" + json.dumps(manifest, ensure_ascii=False))
    print("Saved:", OUTPUT)

if __name__ == "__main__":
    main()
