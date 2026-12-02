"""
ComfyUI API Client & Workflow Builder for 繪師 BackendGateway (Ticket #3)
ADR-03:
- 切換或執行生圖任務前強制呼叫 ComfyUI /free 釋放顯存避免 OOM
- 依 VRAM 模式 (>=24GB high_vram vs <24GB low_vram) 自動組裝對應 Workflow
"""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

from PIL import Image

COMFYUI_URL = os.getenv("COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
OUTPUT_DIR = Path(
    os.getenv("HUISHI_OUTPUT_DIR", "/content/drive/MyDrive/麻糬紅豆湯/繪師/AI_Studio/outputs")
)

ANIME_CKPT = os.getenv("HUISHI_CKPT_ANIME", "animagine-xl-3.1.safetensors")
REALISTIC_CKPT = os.getenv("HUISHI_CKPT_REALISTIC", "RealVisXL_V5.0_fp16.safetensors")
FLUX_CKPT = os.getenv("HUISHI_CKPT_FLUX", "flux1-dev-fp8.safetensors")
HIGH_VRAM_CKPT = os.getenv("HUISHI_CKPT_HIGH", ANIME_CKPT)
LOW_VRAM_CKPT = os.getenv("HUISHI_CKPT_LOW", ANIME_CKPT)

ASPECT_RATIO_BUCKETS: dict[str, tuple[int, int]] = {
    "1:1": (1024, 1024),
    "3:4": (896, 1152),
    "2:3": (832, 1216),
    "9:16": (768, 1344),
}


def resolve_dimensions(
    aspect_ratio: str = "1:1",
    orientation: str = "portrait",
) -> tuple[int, int]:
    """Resolve SDXL/FLUX-native width and height from aspect ratio and portrait/landscape orientation."""
    base_w, base_h = ASPECT_RATIO_BUCKETS.get(aspect_ratio, (1024, 1024))
    if orientation == "landscape" and base_w < base_h:
        return base_h, base_w
    return base_w, base_h


def resolve_checkpoint_name(style_preset: dict[str, Any], vram_mode: str = "low_vram") -> str:
    """Resolve checkpoint from StylePreset.checkpointName or fallback to default flagship model."""
    explicit = str(style_preset.get("checkpointName") or "").strip()
    if explicit:
        return explicit
    return HIGH_VRAM_CKPT if vram_mode == "high_vram" else LOW_VRAM_CKPT


def adapt_sampler_params_for_checkpoint(
    ckpt_name: str,
    sampler: str,
    steps: int,
    cfg: float,
) -> tuple[str, str, int, float]:
    """
    Auto-adapt sampling parameters (sampler, scheduler, steps, cfg):
    - FLUX.1-dev FP8: euler + simple scheduler + CFG 1.0 + steps <= 24
    - SDXL Turbo: euler_ancestral + normal + steps <= 8 + CFG <= 1.8
    - SDXL (Animagine / RealVisXL): preserve full user parameters
    """
    lower = ckpt_name.lower()
    if "flux" in lower:
        safe_steps = max(16, min(steps, 24))
        return "euler", "simple", safe_steps, 1.0
    if "turbo" in lower:
        safe_steps = max(4, min(steps, 8)) if steps > 10 else max(1, steps)
        safe_cfg = min(cfg, 1.8) if cfg > 2.5 else max(1.0, cfg)
        safe_sampler = "euler_ancestral" if sampler in ("dpmpp_2m", "dpmpp_2m_sde") else sampler
        return safe_sampler, "normal", safe_steps, safe_cfg
    return sampler, "normal", steps, cfg


def _attach_reference_nodes(
    workflow: dict[str, Any],
    uploaded_ref_names: list[str],
    reference_mode: str,
    reference_weight: float,
    is_flux: bool,
    model_ref: list[Any],
    positive_ref: list[Any],
) -> None:
    """
    Attach multi-image reference consistency nodes (1-4 images):
    - SDXL face:    IPAdapterUnifiedLoaderFaceID (FACEID PLUS V2) + IPAdapterFaceID + ImageBatch
    - SDXL subject: IPAdapterUnifiedLoader (PLUS high strength) + IPAdapter + ImageBatch
    - FLUX face:    PulidFluxModelLoader + PulidFluxInsightFaceLoader + PulidFluxEvaClipLoader + ApplyPulidFlux
    - FLUX subject: StyleModelLoader (flux1-redux-dev) + CLIPVisionLoader (sigclip) + StyleModelApply chain
    """
    refs = [r for r in uploaded_ref_names if r][:4]
    if not refs:
        return

    safe_weight = max(0.2, min(float(reference_weight), 1.0))
    mode = "subject" if str(reference_mode).lower() == "subject" else "face"

    img_node_ids: list[str] = []
    for idx, fname in enumerate(refs):
        nid = str(20 + idx)
        workflow[nid] = {
            "class_type": "LoadImage",
            "inputs": {"image": fname},
        }
        img_node_ids.append(nid)

    batched_img_ref: list[Any] = [img_node_ids[0], 0]
    for idx in range(1, len(img_node_ids)):
        batch_nid = str(23 + idx)
        workflow[batch_nid] = {
            "class_type": "ImageBatch",
            "inputs": {
                "image1": batched_img_ref,
                "image2": [img_node_ids[idx], 0],
            },
        }
        batched_img_ref = [batch_nid, 0]

    if not is_flux:
        if mode == "face":
            workflow["30"] = {
                "class_type": "IPAdapterUnifiedLoaderFaceID",
                "inputs": {
                    "model": model_ref,
                    "preset": "FACEID PLUS V2",
                    "lora_strength": 0.6,
                    "provider": "CUDA",
                },
            }
            workflow["31"] = {
                "class_type": "IPAdapterFaceID",
                "inputs": {
                    "model": ["30", 0],
                    "ipadapter": ["30", 1],
                    "image": batched_img_ref,
                    "weight": safe_weight,
                    "weight_faceidv2": safe_weight,
                    "weight_type": "linear",
                    "combine_embeds": "average",
                    "start_at": 0.0,
                    "end_at": 1.0,
                    "embeds_scaling": "V only",
                },
            }
            workflow["5"]["inputs"]["model"] = ["31", 0]
        else:
            workflow["30"] = {
                "class_type": "IPAdapterUnifiedLoader",
                "inputs": {
                    "model": model_ref,
                    "preset": "PLUS (high strength)",
                },
            }
            workflow["31"] = {
                "class_type": "IPAdapterAdvanced",
                "inputs": {
                    "model": ["30", 0],
                    "ipadapter": ["30", 1],
                    "image": batched_img_ref,
                    "weight": safe_weight,
                    "weight_type": "linear",
                    "combine_embeds": "average",
                    "start_at": 0.0,
                    "end_at": 1.0,
                    "embeds_scaling": "V only",
                },
            }
            workflow["5"]["inputs"]["model"] = ["31", 0]
        return

    # FLUX.1-dev FP8
    if mode == "face":
        workflow["30"] = {
            "class_type": "PulidFluxModelLoader",
            "inputs": {"pulid_file": "pulid_flux_v0.9.1.safetensors"},
        }
        workflow["31"] = {
            "class_type": "PulidFluxInsightFaceLoader",
            "inputs": {"provider": "CUDA"},
        }
        workflow["32"] = {
            "class_type": "PulidFluxEvaClipLoader",
            "inputs": {},
        }
        workflow["33"] = {
            "class_type": "ApplyPulidFlux",
            "inputs": {
                "model": model_ref,
                "pulid_flux": ["30", 0],
                "eva_clip": ["32", 0],
                "face_analysis": ["31", 0],
                "image": batched_img_ref,
                "weight": safe_weight,
                "start_at": 0.0,
                "end_at": 1.0,
            },
        }
        workflow["5"]["inputs"]["model"] = ["33", 0]
    else:
        workflow["30"] = {
            "class_type": "StyleModelLoader",
            "inputs": {"style_model_name": "flux1-redux-dev.safetensors"},
        }
        workflow["31"] = {
            "class_type": "CLIPVisionLoader",
            "inputs": {"clip_name": "sigclip_vision_patch14_384.safetensors"},
        }
        cur_pos = positive_ref
        per_ref_strength = round(safe_weight / max(1, len(img_node_ids)), 3)
        for idx, img_nid in enumerate(img_node_ids):
            enc_nid = str(32 + idx * 2)
            apply_nid = str(33 + idx * 2)
            workflow[enc_nid] = {
                "class_type": "CLIPVisionEncode",
                "inputs": {
                    "clip_vision": ["31", 0],
                    "image": [img_nid, 0],
                    "crop": "center",
                },
            }
            workflow[apply_nid] = {
                "class_type": "StyleModelApply",
                "inputs": {
                    "conditioning": cur_pos,
                    "style_model": ["30", 0],
                    "clip_vision_output": [enc_nid, 0],
                    "strength": per_ref_strength,
                    "strength_type": "multiply",
                },
            }
            cur_pos = [apply_nid, 0]
        workflow["5"]["inputs"]["positive"] = cur_pos


def build_txt2img_workflow(
    prompt_text: str,
    style_preset: dict[str, Any],
    vram_mode: str = "low_vram",
    seed: Optional[int] = None,
    aspect_ratio: str = "1:1",
    orientation: str = "portrait",
    uploaded_ref_names: Optional[list[str]] = None,
    reference_mode: str = "face",
    reference_weight: float = 0.75,
) -> dict[str, Any]:
    """Build ComfyUI API workflow JSON with FLUX / RealVisXL / Animagine + multi-image reference support."""
    pos_tpl = style_preset.get("positivePromptTemplate") or "{prompt}"
    positive = pos_tpl.replace("{prompt}", prompt_text) if "{prompt}" in pos_tpl else f"{prompt_text}, {pos_tpl}"
    negative = style_preset.get("negativePromptTemplate") or ""
    raw_sampler = style_preset.get("sampler") or "euler_ancestral"
    raw_steps = int(style_preset.get("steps") or 26)
    raw_cfg = float(style_preset.get("cfgScale") or 6.5)
    lora_name = (style_preset.get("loraName") or "").strip()

    ckpt_name = resolve_checkpoint_name(style_preset, vram_mode=vram_mode)
    is_flux = "flux" in ckpt_name.lower()
    sampler, scheduler, steps, cfg = adapt_sampler_params_for_checkpoint(
        ckpt_name, raw_sampler, raw_steps, raw_cfg
    )
    width, height = resolve_dimensions(aspect_ratio=aspect_ratio, orientation=orientation)
    actual_seed = seed if seed is not None else int(time.time() * 1000) % (2**31 - 1)

    model_ref: list[Any] = ["1", 0]
    clip_ref: list[Any] = ["1", 1]

    workflow: dict[str, Any] = {
        "1": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": ckpt_name},
        },
        "4": {
            "class_type": "EmptySD3LatentImage" if is_flux else "EmptyLatentImage",
            "inputs": {"width": width, "height": height, "batch_size": 1},
        },
        "5": {
            "class_type": "KSampler",
            "inputs": {
                "seed": actual_seed,
                "steps": steps,
                "cfg": cfg,
                "sampler_name": sampler,
                "scheduler": scheduler,
                "denoise": 1.0,
                "model": model_ref,
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["4", 0],
            },
        },
        "6": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["5", 0], "vae": ["1", 2]},
        },
        "7": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": "huishi", "images": ["6", 0]},
        },
    }

    # Skip SDXL LoRAs when running FLUX to prevent tensor shape mismatch
    if lora_name and not is_flux:
        workflow["8"] = {
            "class_type": "LoraLoader",
            "inputs": {
                "lora_name": lora_name,
                "strength_model": 0.85,
                "strength_clip": 0.85,
                "model": ["1", 0],
                "clip": ["1", 1],
            },
        }
        model_ref = ["8", 0]
        workflow["5"]["inputs"]["model"] = model_ref
        clip_ref = ["8", 1]

    workflow["2"] = {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": positive, "clip": clip_ref},
    }
    workflow["3"] = {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": "" if is_flux else negative, "clip": clip_ref},
    }

    positive_ref: list[Any] = ["2", 0]
    if is_flux:
        workflow["15"] = {
            "class_type": "FluxGuidance",
            "inputs": {"conditioning": ["2", 0], "guidance": 3.5},
        }
        positive_ref = ["15", 0]
        workflow["5"]["inputs"]["positive"] = positive_ref

    if uploaded_ref_names:
        _attach_reference_nodes(
            workflow=workflow,
            uploaded_ref_names=uploaded_ref_names,
            reference_mode=reference_mode,
            reference_weight=reference_weight,
            is_flux=is_flux,
            model_ref=model_ref,
            positive_ref=positive_ref,
        )

    return workflow


def build_edit_workflow(
    uploaded_source_name: str,
    prompt_text: str,
    style_preset: dict[str, Any],
    denoise: float = 0.45,
    uploaded_mask_name: Optional[str] = None,
    vram_mode: str = "low_vram",
    seed: Optional[int] = None,
) -> dict[str, Any]:
    """Build ComfyUI Img2Img (full refine) or Inpaint (masked regional repaint) workflow."""
    pos_tpl = style_preset.get("positivePromptTemplate") or "{prompt}"
    positive = pos_tpl.replace("{prompt}", prompt_text) if "{prompt}" in pos_tpl else f"{prompt_text}, {pos_tpl}"
    negative = style_preset.get("negativePromptTemplate") or "lowres, blurry, watermark"
    raw_sampler = style_preset.get("sampler") or "euler_ancestral"
    raw_steps = int(style_preset.get("steps") or 26)
    raw_cfg = float(style_preset.get("cfgScale") or 6.5)
    lora_name = (style_preset.get("loraName") or "").strip()

    ckpt_name = resolve_checkpoint_name(style_preset, vram_mode=vram_mode)
    is_flux = "flux" in ckpt_name.lower()
    sampler, scheduler, steps, cfg = adapt_sampler_params_for_checkpoint(
        ckpt_name, raw_sampler, raw_steps, raw_cfg
    )
    safe_denoise = max(0.15, min(float(denoise), 1.0))
    actual_seed = seed if seed is not None else int(time.time() * 1000) % (2**31 - 1)

    model_ref: list[Any] = ["1", 0]
    clip_ref: list[Any] = ["1", 1]

    workflow: dict[str, Any] = {
        "1": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": ckpt_name},
        },
        "9": {
            "class_type": "LoadImage",
            "inputs": {"image": uploaded_source_name},
        },
        "10": {
            "class_type": "VAEEncode",
            "inputs": {"pixels": ["9", 0], "vae": ["1", 2]},
        },
        "6": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["5", 0], "vae": ["1", 2]},
        },
        "7": {
            "class_type": "SaveImage",
            "inputs": {"filename_prefix": "huishi_edit", "images": ["6", 0]},
        },
    }

    latent_ref: list[Any] = ["10", 0]
    if uploaded_mask_name:
        workflow["11"] = {
            "class_type": "LoadImageMask",
            "inputs": {"image": uploaded_mask_name, "channel": "red"},
        }
        workflow["12"] = {
            "class_type": "SetLatentNoiseMask",
            "inputs": {"samples": ["10", 0], "mask": ["11", 0]},
        }
        latent_ref = ["12", 0]

    workflow["5"] = {
        "class_type": "KSampler",
        "inputs": {
            "seed": actual_seed,
            "steps": steps,
            "cfg": cfg,
            "sampler_name": sampler,
            "scheduler": scheduler,
            "denoise": safe_denoise,
            "model": model_ref,
            "positive": ["2", 0],
            "negative": ["3", 0],
            "latent_image": latent_ref,
        },
    }

    if lora_name and not is_flux:
        workflow["8"] = {
            "class_type": "LoraLoader",
            "inputs": {
                "lora_name": lora_name,
                "strength_model": 0.85,
                "strength_clip": 0.85,
                "model": ["1", 0],
                "clip": ["1", 1],
            },
        }
        workflow["5"]["inputs"]["model"] = ["8", 0]
        clip_ref = ["8", 1]

    workflow["2"] = {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": positive, "clip": clip_ref},
    }
    workflow["3"] = {
        "class_type": "CLIPTextEncode",
        "inputs": {"text": "" if is_flux else negative, "clip": clip_ref},
    }

    if is_flux:
        workflow["15"] = {
            "class_type": "FluxGuidance",
            "inputs": {"conditioning": ["2", 0], "guidance": 3.5},
        }
        workflow["5"]["inputs"]["positive"] = ["15", 0]

    return workflow


def free_comfyui_vram(comfy_url: str = COMFYUI_URL) -> None:
    """ADR-03: Call ComfyUI /free endpoint to unload models and prevent OOM."""
    req = urllib.request.Request(
        f"{comfy_url}/free",
        data=json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        resp.read()


def compress_to_webp_data_uri(image_bytes: bytes, max_size: int = 512, quality: int = 80) -> str:
    """Compress raw PNG/JPEG bytes into a lightweight WebP data URI for Firestore."""
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=quality)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/webp;base64,{b64}"


def _submit_and_fetch_image(
    job_id: str,
    workflow: dict[str, Any],
    comfy_url: str,
    output_dir: Path,
) -> dict[str, str]:
    payload = json.dumps({"prompt": workflow, "client_id": f"huishi-{job_id}"}).encode("utf-8")
    req = urllib.request.Request(
        f"{comfy_url}/prompt",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            prompt_id = json.loads(resp.read().decode("utf-8"))["prompt_id"]
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"ComfyUI /prompt 拒絕 ({exc.code}): {detail}") from exc

    image_meta = None
    for _ in range(420):
        with urllib.request.urlopen(f"{comfy_url}/history/{prompt_id}", timeout=15) as hresp:
            history = json.loads(hresp.read().decode("utf-8"))
        if prompt_id in history:
            status_info = history[prompt_id].get("status", {})
            if status_info.get("status_str") == "error":
                raise RuntimeError(
                    f"ComfyUI 執行錯誤: {json.dumps(status_info.get('messages', []), ensure_ascii=False)[:400]}"
                )
            outputs = history[prompt_id].get("outputs", {})
            for node_out in outputs.values():
                images = node_out.get("images") or []
                if images:
                    image_meta = images[0]
                    break
            if image_meta:
                break
        time.sleep(1.0)

    if not image_meta:
        raise TimeoutError(f"ComfyUI prompt {prompt_id} did not produce output image")

    query = urllib.parse.urlencode({
        "filename": image_meta["filename"],
        "subfolder": image_meta.get("subfolder", ""),
        "type": image_meta.get("type", "output"),
    })
    with urllib.request.urlopen(f"{comfy_url}/view?{query}", timeout=30) as vresp:
        raw_bytes = vresp.read()

    images_dir = output_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    rel_path = f"images/{job_id}.png"
    (output_dir / rel_path).write_bytes(raw_bytes)

    thumb_webp = compress_to_webp_data_uri(raw_bytes)
    return {
        "output_drive_path": rel_path,
        "thumbnail_webp": thumb_webp,
    }


def upload_reference_images_to_comfyui(
    reference_images: list[str],
    job_id: str,
    comfy_url: str = COMFYUI_URL,
    output_dir: Path = OUTPUT_DIR,
) -> list[str]:
    """Decode up to 4 base64 reference images, save to refs/, and upload each to ComfyUI."""
    uploaded: list[str] = []
    if not reference_images:
        return uploaded
    refs_dir = output_dir / "refs"
    refs_dir.mkdir(parents=True, exist_ok=True)
    for idx, raw_b64 in enumerate(reference_images[:4]):
        if not raw_b64:
            continue
        payload = raw_b64.split(",", 1)[1] if "," in raw_b64 else raw_b64
        img_bytes = base64.b64decode(payload)
        img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        ref_file = refs_dir / f"{job_id}_ref_{idx}.png"
        img.save(ref_file, format="PNG")
        uploaded.append(upload_image_to_comfyui(ref_file, comfy_url=comfy_url))
    return uploaded


def run_comfyui_txt2img(
    job_id: str,
    prompt_text: str,
    style_preset: dict[str, Any],
    vram_mode: str = "low_vram",
    aspect_ratio: str = "1:1",
    orientation: str = "portrait",
    reference_images: Optional[list[str]] = None,
    reference_mode: str = "face",
    reference_weight: float = 0.75,
    comfy_url: str = COMFYUI_URL,
    output_dir: Path = OUTPUT_DIR,
) -> dict[str, str]:
    """Execute txt2img (optionally with 1-4 reference images) via ComfyUI API."""
    free_comfyui_vram(comfy_url)
    uploaded_refs = upload_reference_images_to_comfyui(
        reference_images or [],
        job_id=job_id,
        comfy_url=comfy_url,
        output_dir=output_dir,
    )
    workflow = build_txt2img_workflow(
        prompt_text,
        style_preset,
        vram_mode=vram_mode,
        aspect_ratio=aspect_ratio,
        orientation=orientation,
        uploaded_ref_names=uploaded_refs,
        reference_mode=reference_mode,
        reference_weight=reference_weight,
    )
    return _submit_and_fetch_image(job_id, workflow, comfy_url=comfy_url, output_dir=output_dir)


def run_comfyui_edit(
    job_id: str,
    source_drive_path: str,
    prompt_text: str,
    style_preset: dict[str, Any],
    denoise: float = 0.45,
    mask_base64: Optional[str] = None,
    vram_mode: str = "low_vram",
    comfy_url: str = COMFYUI_URL,
    output_dir: Path = OUTPUT_DIR,
) -> dict[str, str]:
    """Execute Img2Img refine or masked Inpainting via ComfyUI API."""
    free_comfyui_vram(comfy_url)
    src_path = (output_dir / source_drive_path).resolve()
    if not str(src_path).startswith(str(output_dir.resolve())) or not src_path.is_file():
        raise FileNotFoundError(f"Source image not found: {source_drive_path}")

    uploaded_src = upload_image_to_comfyui(src_path, comfy_url=comfy_url)
    uploaded_mask: Optional[str] = None

    if mask_base64:
        b64_payload = mask_base64.split(",", 1)[1] if "," in mask_base64 else mask_base64
        mask_bytes = base64.b64decode(b64_payload)
        mask_dir = output_dir / "masks"
        mask_dir.mkdir(parents=True, exist_ok=True)
        mask_file = mask_dir / f"{job_id}_mask.png"
        mask_file.write_bytes(mask_bytes)
        uploaded_mask = upload_image_to_comfyui(mask_file, comfy_url=comfy_url)

    workflow = build_edit_workflow(
        uploaded_source_name=uploaded_src,
        prompt_text=prompt_text,
        style_preset=style_preset,
        denoise=denoise,
        uploaded_mask_name=uploaded_mask,
        vram_mode=vram_mode,
    )
    return _submit_and_fetch_image(job_id, workflow, comfy_url=comfy_url, output_dir=output_dir)


WAN21_I2V_UNET = os.getenv("HUISHI_WAN21_UNET", "wan2.1_i2v_480p_14B_fp8_e4m3fn.safetensors")
WAN21_CLIP = os.getenv("HUISHI_WAN21_CLIP", "umt5_xxl_fp8_e4m3fn_scaled.safetensors")
WAN21_VAE = os.getenv("HUISHI_WAN21_VAE", "wan_2.1_vae.safetensors")
WAN21_CLIP_VISION = os.getenv("HUISHI_WAN21_CLIP_VISION", "clip_vision_h.safetensors")

LTXV_CKPT = os.getenv("HUISHI_LTXV_CKPT", "ltx-video-2b-v0.9.5.safetensors")
LTXV_CLIP = os.getenv("HUISHI_LTXV_CLIP", "t5xxl_fp8_e4m3fn.safetensors")


def build_i2v_workflow(
    uploaded_image_name: str,
    prompt_text: str,
    video_style_preset: Optional[dict[str, Any]] = None,
    vram_mode: str = "low_vram",
    seed: Optional[int] = None,
    i2v_engine: str = "ltxv",
) -> dict[str, Any]:
    """
    Build real ComfyUI Image-to-Video workflow:
    - 'wan21': Wan 2.1 I2V 480p 14B FP8 (highest motion quality, recommended on L4)
    - 'ltxv':  LTX-Video 2B v0.9.5 I2V (fast lightweight real animation, T4/L4 compatible)
    """
    preset = video_style_preset or {}
    pos_tpl = preset.get("positivePromptTemplate") or "{prompt}, smooth natural motion, cinematic camera"
    positive = pos_tpl.replace("{prompt}", prompt_text) if "{prompt}" in pos_tpl else f"{prompt_text}, {pos_tpl}"
    negative = preset.get("negativePromptTemplate") or "static, frozen, blurry, distorted, morphing, low quality"
    actual_seed = seed if seed is not None else int(time.time() * 1000) % (2**31 - 1)
    engine = "wan21" if str(i2v_engine).lower() == "wan21" else "ltxv"

    if engine == "wan21":
        width, height = (832, 480)
        return {
            "1": {
                "class_type": "LoadImage",
                "inputs": {"image": uploaded_image_name},
            },
            "2": {
                "class_type": "UNETLoader",
                "inputs": {
                    "unet_name": WAN21_I2V_UNET,
                    "weight_dtype": "fp8_e4m3fn",
                },
            },
            "3": {
                "class_type": "CLIPLoader",
                "inputs": {
                    "clip_name": WAN21_CLIP,
                    "type": "wan",
                },
            },
            "4": {
                "class_type": "VAELoader",
                "inputs": {"vae_name": WAN21_VAE},
            },
            "5": {
                "class_type": "CLIPVisionLoader",
                "inputs": {"clip_name": WAN21_CLIP_VISION},
            },
            "6": {
                "class_type": "CLIPVisionEncode",
                "inputs": {
                    "clip_vision": ["5", 0],
                    "image": ["1", 0],
                    "crop": "none",
                },
            },
            "7": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": positive, "clip": ["3", 0]},
            },
            "8": {
                "class_type": "CLIPTextEncode",
                "inputs": {"text": negative, "clip": ["3", 0]},
            },
            "9": {
                "class_type": "WanImageToVideo",
                "inputs": {
                    "positive": ["7", 0],
                    "negative": ["8", 0],
                    "vae": ["4", 0],
                    "start_image": ["1", 0],
                    "clip_vision_output": ["6", 0],
                    "width": width,
                    "height": height,
                    "length": 49,
                    "batch_size": 1,
                },
            },
            "10": {
                "class_type": "KSampler",
                "inputs": {
                    "seed": actual_seed,
                    "steps": 20,
                    "cfg": 6.0,
                    "sampler_name": "uni_pc",
                    "scheduler": "simple",
                    "denoise": 1.0,
                    "model": ["2", 0],
                    "positive": ["9", 0],
                    "negative": ["9", 1],
                    "latent_image": ["9", 2],
                },
            },
            "11": {
                "class_type": "VAEDecode",
                "inputs": {"samples": ["10", 0], "vae": ["4", 0]},
            },
            "12": {
                "class_type": "VHS_VideoCombine",
                "inputs": {
                    "images": ["11", 0],
                    "frame_rate": 16,
                    "loop_count": 0,
                    "filename_prefix": "huishi_wan21",
                    "format": "video/h264-mp4",
                    "pingpong": False,
                    "save_output": True,
                },
            },
        }

    # Default / Fast engine: LTX-Video 2B v0.9.5 I2V
    width, height = (768, 512)
    return {
        "1": {
            "class_type": "LoadImage",
            "inputs": {"image": uploaded_image_name},
        },
        "2": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": LTXV_CKPT},
        },
        "3": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": LTXV_CLIP,
                "type": "ltxv",
            },
        },
        "4": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": positive, "clip": ["3", 0]},
        },
        "5": {
            "class_type": "CLIPTextEncode",
            "inputs": {"text": negative, "clip": ["3", 0]},
        },
        "6": {
            "class_type": "LTXVImgToVideo",
            "inputs": {
                "positive": ["4", 0],
                "negative": ["5", 0],
                "vae": ["2", 2],
                "image": ["1", 0],
                "width": width,
                "height": height,
                "length": 65,
                "batch_size": 1,
                "strength": 0.9,
            },
        },
        "7": {
            "class_type": "LTXVConditioning",
            "inputs": {
                "positive": ["6", 0],
                "negative": ["6", 1],
                "frame_rate": 24.0,
            },
        },
        "8": {
            "class_type": "KSampler",
            "inputs": {
                "seed": actual_seed,
                "steps": 25,
                "cfg": 3.5,
                "sampler_name": "euler",
                "scheduler": "normal",
                "denoise": 1.0,
                "model": ["2", 0],
                "positive": ["7", 0],
                "negative": ["7", 1],
                "latent_image": ["6", 2],
            },
        },
        "9": {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["8", 0], "vae": ["2", 2]},
        },
        "10": {
            "class_type": "VHS_VideoCombine",
            "inputs": {
                "images": ["9", 0],
                "frame_rate": 24,
                "loop_count": 0,
                "filename_prefix": "huishi_ltxv",
                "format": "video/h264-mp4",
                "pingpong": False,
                "save_output": True,
            },
        },
    }


def upload_image_to_comfyui(image_path: Path, comfy_url: str = COMFYUI_URL) -> str:
    """Upload keyframe PNG to ComfyUI /upload/image using multipart/form-data."""
    boundary = f"----HuishiBoundary{int(time.time() * 1000)}"
    img_bytes = image_path.read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{image_path.name}"\r\n'
        f"Content-Type: image/png\r\n\r\n"
    ).encode("utf-8") + img_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    req = urllib.request.Request(
        f"{comfy_url}/upload/image",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data.get("name", image_path.name)


def run_comfyui_i2v(
    job_id: str,
    shot_id: str,
    keyframe_drive_path: str,
    prompt_text: str,
    video_style_preset: Optional[dict[str, Any]] = None,
    vram_mode: str = "low_vram",
    i2v_engine: str = "ltxv",
    comfy_url: str = COMFYUI_URL,
    output_dir: Path = OUTPUT_DIR,
) -> dict[str, str]:
    """ADR-03: Unload previous model via /free, then run real ComfyUI I2V (Wan 2.1 or LTX-Video)."""
    keyframe_path = output_dir / keyframe_drive_path
    videos_dir = output_dir / "videos"
    videos_dir.mkdir(parents=True, exist_ok=True)
    rel_path = f"videos/{job_id}_{shot_id}.mp4"
    out_mp4_path = output_dir / rel_path

    free_comfyui_vram(comfy_url)
    uploaded_name = upload_image_to_comfyui(keyframe_path, comfy_url=comfy_url)
    workflow = build_i2v_workflow(
        uploaded_image_name=uploaded_name,
        prompt_text=prompt_text,
        video_style_preset=video_style_preset,
        vram_mode=vram_mode,
        i2v_engine=i2v_engine,
    )

    payload = json.dumps({"prompt": workflow, "client_id": f"huishi-{job_id}-{shot_id}"}).encode("utf-8")
    req = urllib.request.Request(
        f"{comfy_url}/prompt",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        prompt_id = json.loads(resp.read().decode("utf-8"))["prompt_id"]

    video_meta = None
    for _ in range(400):
        with urllib.request.urlopen(f"{comfy_url}/history/{prompt_id}", timeout=15) as hresp:
            history = json.loads(hresp.read().decode("utf-8"))
        if prompt_id in history:
            status_info = history[prompt_id].get("status", {})
            if status_info.get("status_str") == "error":
                raise RuntimeError(f"ComfyUI I2V ({i2v_engine}) 執行失敗，請確認 Cell 3 模型與顯存狀態")
            outputs = history[prompt_id].get("outputs", {})
            for node_out in outputs.values():
                gifs = node_out.get("gifs") or node_out.get("videos") or []
                if gifs:
                    video_meta = gifs[0]
                    break
            if video_meta:
                break
        time.sleep(1.5)

    if not video_meta:
        raise TimeoutError(f"ComfyUI I2V ({i2v_engine}) prompt {prompt_id} did not produce output video")

    query = urllib.parse.urlencode({
        "filename": video_meta["filename"],
        "subfolder": video_meta.get("subfolder", ""),
        "type": video_meta.get("type", "output"),
    })
    with urllib.request.urlopen(f"{comfy_url}/view?{query}", timeout=60) as vresp:
        raw_mp4 = vresp.read()

    out_mp4_path.write_bytes(raw_mp4)
    return {"video_path": rel_path}
