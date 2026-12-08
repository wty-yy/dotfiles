#!/usr/bin/env python3
"""
使用ffmpeg处理视频文件脚本，目前支持功能：
1. 默认模式（视觉近无损高效压缩）：自动检测 NVIDIA GPU（hevc_nvenc, CQ=34），无可用 GPU 时自动回退 CPU（libx265, CRF=26），保留原分辨率/帧率/8或10-bit色深/原音频，并启用 hvc1 + faststart 及自动旋正
2. -f, --file: 指定一个或多个输入目标，可以是文件、文件夹，或正则表达式
3. -e, --ext: 指定要搜索的视频扩展名，支持多个扩展名
4. -c, --vcodec: 指定使用的视频编码器（默认 HEVC 高效压缩；显式传入 libx264/h264 等可切换其他编码器）
5. --crf: 指定视频质量控制参数（默认 HEVC 下 GPU CQ=34 / CPU CRF=26；其他编码器默认 23）
6. --nvidia / --cpu: 手动指定 NVIDIA GPU 或强制 CPU 编码（默认自动检测 GPU 并回退 CPU）
7. --fps: 指定输出视频帧率，例如 30、60；不传则保持原视频帧率
8. --resolution: 指定输出分辨率短边，仅支持 1080、720、360；横向按高度缩放，纵向按宽度缩放
9. -o, --output-ext: 指定输出文件扩展名，例如 mp4 或 .mkv（默认 mp4）
10. --suffix: 指定输出文件名的追加后缀，默认 _encoded
11. --crop-top-left / --crop-bottom-right: 指定裁剪区域左上角和右下角坐标
12. --start-time / --end-time: 指定提取时间段，支持 h:m:s、m:s、s 及小数秒（如 12.5）
13. --speed: 指定音视频倍速，例如 2.0 表示 2 倍速，0.5 表示慢放
14. --no_sound: 移除视频的音频流，输出无声视频
15. --concat: 将去重后的多个视频按命令行输入顺序拼接为一个视频
16. --tune: 指定 libx264/libx265 的编码调优，如 animation（适合仿真/动画类画面），不传则不启用
17. --rotation: 逆时针旋转角度，支持 0、90、180、270；仅传参数时默认 90，不传则不旋转
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path


ROTATION_FILTERS = {
    0: (),
    90: ("transpose=cclock",),
    180: ("hflip", "vflip"),
    270: ("transpose=clock",),
}

COMPRESS_DEFAULT_CQ_GPU = 34
COMPRESS_DEFAULT_CRF_CPU = 26
STANDARD_DEFAULT_CRF = 23

X265_SUPPORTED_TUNES = {
    "animation",
    "grain",
    "fastdecode",
    "zerolatency",
    "psnr",
    "ssim",
    "none",
}

MP4_COPYABLE_AUDIO_CODECS = {
    "aac",
    "mp3",
    "ac3",
    "eac3",
    "alac",
    "mp2",
}

_NVENC_AVAILABLE_CACHE = None
_X265_10BIT_AVAILABLE_CACHE = None


def detect_hevc_nvenc():
    """
    实际探测当前环境是否可用 NVIDIA HEVC NVENC 硬编。
    """
    global _NVENC_AVAILABLE_CACHE
    if _NVENC_AVAILABLE_CACHE is not None:
        return _NVENC_AVAILABLE_CACHE

    try:
        res = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=black:s=256x256:d=0.04",
                "-frames:v",
                "1",
                "-c:v",
                "hevc_nvenc",
                "-f",
                "null",
                "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        _NVENC_AVAILABLE_CACHE = res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _NVENC_AVAILABLE_CACHE = False
    return _NVENC_AVAILABLE_CACHE


def detect_libx265_10bit():
    """
    探测当前 ffmpeg 的 libx265 是否支持 10-bit (yuv420p10le) 编码。
    """
    global _X265_10BIT_AVAILABLE_CACHE
    if _X265_10BIT_AVAILABLE_CACHE is not None:
        return _X265_10BIT_AVAILABLE_CACHE

    try:
        res = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=black:s=256x256:d=0.04",
                "-frames:v",
                "1",
                "-pix_fmt",
                "yuv420p10le",
                "-c:v",
                "libx265",
                "-x265-params",
                "log-level=error",
                "-f",
                "null",
                "-",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        _X265_10BIT_AVAILABLE_CACHE = res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _X265_10BIT_AVAILABLE_CACHE = False
    return _X265_10BIT_AVAILABLE_CACHE


def probe_media_streams(input_path):
    """
    通过 ffprobe 获取源视频的位深 (is_10bit)、旋转元数据 (rotation) 及主音轨编码 (audio_codec)。
    """
    default_info = {"is_10bit": False, "rotation": 0, "audio_codec": None}
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_streams",
                str(input_path),
            ],
            text=True,
            timeout=10,
        )
        data = json.loads(out)
        streams = data.get("streams", [])
        vstream = next(
            (s for s in streams if s.get("codec_type") == "video"),
            None,
        )
        astream = next(
            (s for s in streams if s.get("codec_type") == "audio"),
            None,
        )
        if vstream is None:
            return default_info

        pix_fmt = str(vstream.get("pix_fmt", ""))
        rotation = 0
        for sd in vstream.get("side_data_list") or []:
            if "rotation" in sd:
                rotation = int(round(float(sd["rotation"])))
                break
        else:
            tag_rotate = (vstream.get("tags") or {}).get("rotate")
            if tag_rotate is not None:
                rotation = int(round(float(tag_rotate)))

        audio_codec = str(astream.get("codec_name", "")).lower() if astream else None
        return {
            "is_10bit": "10" in pix_fmt,
            "rotation": rotation,
            "audio_codec": audio_codec,
        }
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return default_info


def format_size_mib(size_bytes):
    return f"{size_bytes / (1024 * 1024):.1f} MiB"


def normalize_extension(extension):
    """
    标准化扩展名格式，确保以 '.' 开头。
    """
    if extension is None:
        return None
    stripped = extension.strip()
    if not stripped:
        return None
    return stripped if stripped.startswith('.') else f'.{stripped}'


def build_output_path(file_path, suffix, output_ext=None):
    """
    根据输入文件生成输出路径。
    """
    final_ext = normalize_extension(output_ext) or file_path.suffix
    final_name = f"{file_path.stem}{suffix}{final_ext}"
    return file_path.parent / final_name


def build_temp_output_path(output_path):
    """
    生成同目录临时文件路径，保留扩展名以便 FFmpeg 识别容器格式。
    """
    return output_path.with_name(f".{output_path.stem}.reencode_tmp{output_path.suffix}")


def parse_time_to_seconds(time_str):
    """
    将 h:m:s / m:s / s 格式解析为秒数，最后一段支持小数秒（如 12.5、01:12.5）。
    """
    if time_str is None:
        return None

    raw = time_str.strip()
    if not raw:
        raise argparse.ArgumentTypeError("时间不能为空。")

    parts = raw.split(':')
    if len(parts) > 3:
        raise argparse.ArgumentTypeError(
            f"无效时间格式: '{time_str}'，仅支持 h:m:s、m:s 或 s。"
        )

    try:
        prefix_values = [int(part) for part in parts[:-1]]
        sec_value = float(parts[-1])
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"无效时间格式: '{time_str}'，小时/分钟必须为整数，秒可为整数或小数。"
        ) from exc

    if any(value < 0 for value in prefix_values) or sec_value < 0:
        raise argparse.ArgumentTypeError(
            f"无效时间格式: '{time_str}'，时间不能为负数。"
        )

    seconds = 0.0
    for value in prefix_values:
        seconds = seconds * 60 + value
    seconds = seconds * 60 + sec_value
    return seconds


def parse_speed_factor(speed_str):
    """
    解析并校验倍速参数，要求为正数。
    """
    try:
        speed = float(speed_str)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"无效倍速: '{speed_str}'，必须是数字。"
        ) from exc

    if speed <= 0:
        raise argparse.ArgumentTypeError(
            f"无效倍速: '{speed_str}'，必须大于 0。"
        )

    return speed


def format_seconds(seconds):
    """
    将秒数格式化为 ffmpeg 可接受的 hh:mm:ss 或 hh:mm:ss.mmm。
    """
    total_ms = int(round(seconds * 1000))
    whole_secs, ms = divmod(total_ms, 1000)
    hours = whole_secs // 3600
    minutes = (whole_secs % 3600) // 60
    secs = whole_secs % 60
    if ms:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def build_atempo_filters(speed):
    """
    构建 atempo 滤镜链。
    为兼容不同 ffmpeg 版本，将倍率拆分到 [0.5, 2.0] 区间内。
    """
    filters = []
    remaining = speed

    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0

    while remaining < 0.5:
        filters.append("atempo=0.5")
        remaining /= 0.5

    factor_str = f"{remaining:.6f}".rstrip("0").rstrip(".")
    filters.append(f"atempo={factor_str}")
    return filters


def validate_crop_args(crop_top_left, crop_bottom_right):
    """
    校验并转换裁剪坐标。
    """
    if crop_top_left is None and crop_bottom_right is None:
        return None

    if crop_top_left is None or crop_bottom_right is None:
        raise ValueError("裁剪时必须同时提供 --crop-top-left 和 --crop-bottom-right。")

    x1, y1 = crop_top_left
    x2, y2 = crop_bottom_right

    if x2 <= x1 or y2 <= y1:
        raise ValueError(
            "裁剪坐标无效：右下角坐标必须严格大于左上角坐标。"
        )

    return {
        "x": x1,
        "y": y1,
        "width": x2 - x1,
        "height": y2 - y1,
    }


def has_matching_extension(file_path, extensions):
    """
    判断文件后缀是否在目标扩展名列表中，忽略大小写。
    """
    return file_path.suffix.lower() in {ext.lower() for ext in extensions}


def resolve_input_targets(file_pattern, extensions):
    """
    解析输入目标：
    1. 如果是文件，直接返回该文件
    2. 如果是目录，递归搜索目录内匹配扩展名的文件（按路径排序）
    3. 否则按正则表达式匹配当前工作目录下的相对路径（按路径排序）
    """
    candidate_path = Path(file_pattern)

    if candidate_path.is_file():
        if not has_matching_extension(candidate_path, extensions):
            raise ValueError(
                f"输入文件扩展名不在目标范围内: '{candidate_path}'"
            )
        return [candidate_path.resolve()], f"单个文件: {candidate_path}"

    if candidate_path.is_dir():
        found_files = sorted(
            path for path in candidate_path.rglob("*")
            if path.is_file() and has_matching_extension(path, extensions)
        )
        return found_files, f"目录递归: {candidate_path}"

    try:
        pattern = re.compile(file_pattern)
    except re.error as exc:
        raise ValueError(f"既不是有效路径，也不是合法正则表达式: {exc}") from exc

    search_root = Path.cwd()
    found_files = []
    for path in sorted(search_root.rglob("*")):
        if not path.is_file():
            continue
        if not has_matching_extension(path, extensions):
            continue

        relative_path = str(path.relative_to(search_root))
        if pattern.search(relative_path):
            found_files.append(path)

    return found_files, f"正则匹配(相对 {search_root}): {file_pattern}"


def resolve_all_input_targets(file_patterns, extensions):
    """
    解析一个或多个输入目标，并按首次出现顺序汇总去重后的文件列表。
    """
    all_files = []
    seen_files = set()
    search_descriptions = []

    for file_pattern in file_patterns:
        found_files, search_desc = resolve_input_targets(file_pattern, extensions)
        for file_path in found_files:
            resolved_path = file_path.resolve()
            if resolved_path in seen_files:
                continue
            seen_files.add(resolved_path)
            all_files.append(resolved_path)
        search_descriptions.append(search_desc)

    return all_files, search_descriptions


def resolve_video_codec(vcodec, use_nvidia):
    """
    根据是否启用 NVIDIA 加速，确定最终使用的视频编码器。
    """
    if not use_nvidia:
        return vcodec

    nvenc_codec_map = {
        "libx264": "h264_nvenc",
        "h264": "h264_nvenc",
        "libx265": "hevc_nvenc",
        "hevc": "hevc_nvenc",
    }

    if vcodec in nvenc_codec_map:
        return nvenc_codec_map[vcodec]

    if vcodec.endswith("_nvenc"):
        return vcodec

    raise ValueError(
        "启用 NVIDIA 加速时，--vcodec 仅支持 libx264/h264/libx265/hevc，"
        "或直接传入 *_nvenc 编码器。"
    )


def build_resolution_filter(resolution):
    """
    构建自适应横向/纵向视频的缩放滤镜。
    """
    return (
        "scale="
        f"w='if(gte(iw,ih),-2,{resolution})':"
        f"h='if(gte(iw,ih),{resolution},-2)'"
    )


def can_copy_audio_to_output(audio_codec, output_path):
    """
    判断原音轨编码是否可以直接无损拷贝到目标容器，避免 mkv/avi 非标准音频写入 mp4 报错。
    """
    if audio_codec is None:
        return True
    if output_path.suffix.lower() in (".mp4", ".m4v", ".mov"):
        return audio_codec in MP4_COPYABLE_AUDIO_CODECS
    return True


def build_compress_video_args(resolved_vcodec, crf, is_10bit, use_nvidia, tune='none', zero_copy_cuda=False):
    """
    构建视觉近无损高效压缩预设的视频编码参数（支持 GPU NVENC 与 CPU libx265）。
    """
    if use_nvidia:
        profile = "main10" if is_10bit else "main"
        args = [
            '-c:v', resolved_vcodec,
            '-preset', 'p4',
            '-tune', 'hq',
            '-profile:v', profile,
            '-rc', 'vbr',
            '-cq', str(crf),
            '-b:v', '0',
            '-multipass', 'disabled',
            '-spatial-aq', '1',
            '-temporal-aq', '1',
            '-tag:v', 'hvc1',
            '-movflags', '+faststart',
        ]
        if not zero_copy_cuda:
            args.extend(['-pix_fmt', 'p010le' if is_10bit else 'yuv420p'])
        return args

    use_10bit = is_10bit and detect_libx265_10bit()
    profile = "main10" if use_10bit else "main"
    pix_fmt = "yuv420p10le" if use_10bit else "yuv420p"
    args = [
        '-c:v', resolved_vcodec,
        '-preset', 'medium',
        '-crf', str(crf),
        '-profile:v', profile,
        '-pix_fmt', pix_fmt,
        '-x265-params', 'aq-mode=2:log-level=error',
        '-tag:v', 'hvc1',
        '-movflags', '+faststart',
    ]
    if resolved_vcodec in ('libx264', 'libx265') and tune != 'none':
        args.extend(['-tune', tune])
    return args


def resolve_encoding_mode(explicit_compress, vcodec, crf, use_nvidia, force_cpu, tune='none'):
    """
    解析默认编码模式、后端（自动 GPU/CPU）、编码器与默认质量参数。
    - 默认（未显式指定非 HEVC 编码器时）即启用 HEVC 视觉近无损高效压缩，自动探测 GPU NVENC，否则回退 CPU libx265。
    - 若显式指定非 HEVC 编码器（如 -c libx264），则自动切回常规编码模式。
    """
    if use_nvidia and force_cpu:
        raise ValueError("--nvidia 和 --cpu 不能同时指定。")

    hevc_names = {"libx265", "hevc", "hevc_nvenc"}
    is_custom_non_hevc = vcodec is not None and vcodec not in hevc_names

    if explicit_compress and is_custom_non_hevc:
        raise ValueError(
            "--compress 预设仅支持 HEVC 编码器（hevc_nvenc / libx265），请不要同时指定其他 --vcodec。"
        )

    use_compress = not is_custom_non_hevc

    if not use_compress:
        effective_nvidia = use_nvidia or vcodec.endswith("_nvenc")
        if force_cpu and effective_nvidia:
            raise ValueError(f"--cpu 不能与 NVENC 编码器 '{vcodec}' 同时指定。")
        resolved_vcodec = resolve_video_codec(vcodec, effective_nvidia)
        effective_crf = STANDARD_DEFAULT_CRF if crf is None else crf
        backend_desc = "NVIDIA NVENC" if effective_nvidia else "CPU"
        return resolved_vcodec, effective_crf, effective_nvidia, False, backend_desc

    # 默认 HEVC 高效压缩模式：自动探测 GPU hevc_nvenc，否则自动回退到 CPU libx265
    if force_cpu:
        effective_nvidia = False
        backend_desc = "CPU libx265 (手动强制 --cpu)"
    elif use_nvidia or vcodec == "hevc_nvenc":
        effective_nvidia = True
        backend_desc = "NVIDIA NVENC (手动指定)"
    elif vcodec == "libx265":
        effective_nvidia = False
        backend_desc = "CPU libx265 (手动指定)"
    else:
        effective_nvidia = detect_hevc_nvenc()
        backend_desc = (
            "NVIDIA NVENC (自动检测)"
            if effective_nvidia
            else "CPU libx265 (未检测到可用 NVENC，自动回退)"
        )

    effective_vcodec = vcodec or ("hevc_nvenc" if effective_nvidia else "libx265")
    resolved_vcodec = resolve_video_codec(effective_vcodec, effective_nvidia)
    if resolved_vcodec == "libx265" and tune not in X265_SUPPORTED_TUNES:
        raise ValueError(
            f"libx265 不支持 --tune {tune}，可选值: {', '.join(sorted(X265_SUPPORTED_TUNES - {'none'}))}。"
        )

    if crf is None:
        effective_crf = (
            COMPRESS_DEFAULT_CQ_GPU if effective_nvidia else COMPRESS_DEFAULT_CRF_CPU
        )
    else:
        effective_crf = crf
    return resolved_vcodec, effective_crf, effective_nvidia, True, backend_desc


def run_ffmpeg_with_progress(cmd, temp_output_path, final_output_path):
    """
    执行 FFmpeg 并实时显示进度；写入临时文件并在成功后原子替换，失败或中断时清理临时文件。
    """
    process = None
    try:
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        last_progress = ""
        error_lines = []

        for line in process.stderr:
            line = line.strip()
            if not line:
                continue

            if "time=" in line:
                last_progress = line
                print(f"\r[进度] {last_progress}", end="", flush=True)
            else:
                error_lines.append(line)

        return_code = process.wait()
        if last_progress:
            print()

        if return_code != 0:
            raise subprocess.CalledProcessError(
                return_code,
                cmd,
                stderr="\n".join(error_lines),
            )

        temp_output_path.replace(final_output_path)
    except KeyboardInterrupt:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
        temp_output_path.unlink(missing_ok=True)
        print("\n[中断] 用户取消，已清理未完成的临时文件。")
        raise
    except Exception:
        temp_output_path.unlink(missing_ok=True)
        raise


def encode_video(
    input_path,
    output_path,
    vcodec='hevc_nvenc',
    crf=34,
    fps=None,
    resolution=None,
    crop=None,
    start_time=None,
    end_time=None,
    speed=1.0,
    use_nvidia=False,
    no_sound=False,
    tune='none',
    rotation=0,
    compress=True,
):
    """
    调用 ffmpeg 对视频进行重新编码，成功返回 True，失败返回 False。
    """
    resolved_vcodec = resolve_video_codec(vcodec, use_nvidia)

    if rotation not in ROTATION_FILTERS:
        raise ValueError("旋转角度仅支持 0、90、180、270（逆时针）。")
    # 先旋转，再缩放和裁剪；裁剪坐标以旋转、缩放后的画面为准。
    video_filters = list(ROTATION_FILTERS[rotation])
    audio_filters = []

    if speed != 1.0:
        video_speed_ratio = 1 / speed
        video_filters.append(f"setpts={video_speed_ratio:.10f}*PTS")
        audio_filters.extend(build_atempo_filters(speed))

    if fps is not None:
        video_filters.append(f"fps={fps}")
    if resolution is not None:
        # 横向视频按高度缩放，纵向视频按宽度缩放，另一边自动适配为偶数。
        video_filters.append(build_resolution_filter(resolution))
    if crop is not None:
        video_filters.append(
            f"crop={crop['width']}:{crop['height']}:{crop['x']}:{crop['y']}"
        )
    if resolved_vcodec in ("h264_nvenc", "libx264"):
        # H.264 主流播放器不支持 High 10，显式输出 8-bit yuv420p 确保兼容并避免 h264_nvenc 报错。
        video_filters.append("format=yuv420p")

    stream_info = probe_media_streams(input_path)
    needs_autorotate = (stream_info["rotation"] % 360) != 0
    zero_copy_cuda = compress and use_nvidia and (not needs_autorotate) and (not video_filters)

    cmd = ['ffmpeg', '-y']

    if compress and use_nvidia:
        if zero_copy_cuda:
            cmd.extend(['-hwaccel', 'cuda', '-hwaccel_output_format', 'cuda'])
        else:
            cmd.extend(['-hwaccel', 'cuda'])

    # 输入端切片：保证与 --speed 同时使用时，截的是原视频 [start_time, end_time] 区间
    if start_time is not None:
        cmd.extend(['-ss', format_seconds(start_time)])
    if start_time is not None and end_time is not None:
        cmd.extend(['-t', format_seconds(end_time - start_time)])
    elif end_time is not None:
        cmd.extend(['-to', format_seconds(end_time)])

    cmd.extend(['-i', str(input_path)])

    # 只保留主视频流与可选主音轨，剔除相机私有的 djmd/dbgi/缩略图数据流
    cmd.extend(['-map', '0:v:0'])
    if not no_sound:
        cmd.extend(['-map', '0:a:0?'])

    if compress:
        cmd.extend(
            build_compress_video_args(
                resolved_vcodec,
                crf,
                stream_info["is_10bit"],
                use_nvidia,
                tune=tune,
                zero_copy_cuda=zero_copy_cuda,
            )
        )
    else:
        cmd.extend(['-c:v', resolved_vcodec])
        if use_nvidia:
            cmd.extend(['-preset', 'p5', '-rc', 'vbr', '-cq', str(crf), '-b:v', '0'])
        else:
            cmd.extend(['-crf', str(crf)])
            if resolved_vcodec in ('libx264', 'libx265') and tune != 'none':
                cmd.extend(['-tune', tune])
        if output_path.suffix.lower() in ('.mp4', '.m4v', '.mov'):
            cmd.extend(['-movflags', '+faststart'])

    cmd.extend(['-map_metadata', '0'])

    if video_filters:
        cmd.extend(['-vf', ','.join(video_filters)])

    if no_sound:
        cmd.extend(['-an'])
    else:
        if audio_filters:
            cmd.extend(['-af', ','.join(audio_filters)])
            cmd.extend(['-c:a', 'aac', '-b:a', '192k'])
        elif can_copy_audio_to_output(stream_info["audio_codec"], output_path):
            cmd.extend(['-c:a', 'copy'])
        else:
            cmd.extend(['-c:a', 'aac', '-b:a', '192k'])

    temp_output_path = build_temp_output_path(output_path)
    cmd.append(str(temp_output_path))

    print(f"\n[处理中] {input_path.name} -> {output_path.name}")
    try:
        run_ffmpeg_with_progress(cmd, temp_output_path, output_path)
        in_bytes = input_path.stat().st_size
        out_bytes = output_path.stat().st_size
        ratio_pct = (out_bytes / in_bytes * 100.0) if in_bytes else 0.0
        print(
            f"[成功] 编码完成: {output_path.name} "
            f"({format_size_mib(in_bytes)} -> {format_size_mib(out_bytes)}, {ratio_pct:.1f}%)"
        )
        return True
    except subprocess.CalledProcessError as e:
        print(f"[错误] 编码失败: {input_path.name}")
        print(f"FFmpeg 报错信息:\n{e.stderr}")
        return False


def escape_concat_path(file_path):
    """
    转义 FFmpeg concat 文件列表中的单引号。
    """
    return str(file_path).replace("'", "'\\''")


def concat_videos(
    input_paths,
    output_path,
    vcodec='hevc_nvenc',
    crf=34,
    fps=None,
    resolution=None,
    crop=None,
    start_time=None,
    end_time=None,
    speed=1.0,
    use_nvidia=False,
    no_sound=False,
    tune='none',
    rotation=0,
    compress=True,
):
    """
    按输入顺序拼接视频，并对拼接结果进行重新编码。
    """
    resolved_vcodec = resolve_video_codec(vcodec, use_nvidia)
    if rotation not in ROTATION_FILTERS:
        raise ValueError("旋转角度仅支持 0、90、180、270（逆时针）。")
    video_filters = list(ROTATION_FILTERS[rotation])
    audio_filters = []

    if speed != 1.0:
        video_speed_ratio = 1 / speed
        video_filters.append(f"setpts={video_speed_ratio:.10f}*PTS")
        audio_filters.extend(build_atempo_filters(speed))
    if fps is not None:
        video_filters.append(f"fps={fps}")
    if resolution is not None:
        video_filters.append(build_resolution_filter(resolution))
    if crop is not None:
        video_filters.append(
            f"crop={crop['width']}:{crop['height']}:{crop['x']}:{crop['y']}"
        )
    if resolved_vcodec in ("h264_nvenc", "libx264"):
        video_filters.append("format=yuv420p")

    stream_info = probe_media_streams(input_paths[0])

    with tempfile.NamedTemporaryFile(
        mode="w",
        suffix=".ffconcat",
        encoding="utf-8",
    ) as concat_file:
        for input_path in input_paths:
            concat_file.write(f"file '{escape_concat_path(input_path)}'\n")
        concat_file.flush()

        cmd = ['ffmpeg', '-y']
        if start_time is not None:
            cmd.extend(['-ss', format_seconds(start_time)])
        if start_time is not None and end_time is not None:
            cmd.extend(['-t', format_seconds(end_time - start_time)])
        elif end_time is not None:
            cmd.extend(['-to', format_seconds(end_time)])

        cmd.extend(['-f', 'concat', '-safe', '0', '-i', concat_file.name])

        cmd.extend(['-map', '0:v:0'])
        if not no_sound:
            cmd.extend(['-map', '0:a:0?'])

        if compress:
            cmd.extend(
                build_compress_video_args(
                    resolved_vcodec,
                    crf,
                    stream_info["is_10bit"],
                    use_nvidia,
                    tune=tune,
                    zero_copy_cuda=False,
                )
            )
        else:
            cmd.extend(['-c:v', resolved_vcodec])
            if use_nvidia:
                cmd.extend(['-preset', 'p5', '-rc', 'vbr', '-cq', str(crf), '-b:v', '0'])
            else:
                cmd.extend(['-crf', str(crf)])
                if resolved_vcodec in ('libx264', 'libx265') and tune != 'none':
                    cmd.extend(['-tune', tune])
            if output_path.suffix.lower() in ('.mp4', '.m4v', '.mov'):
                cmd.extend(['-movflags', '+faststart'])

        if video_filters:
            cmd.extend(['-vf', ','.join(video_filters)])

        if no_sound:
            cmd.append('-an')
        else:
            if audio_filters:
                cmd.extend(['-af', ','.join(audio_filters)])
            cmd.extend(['-c:a', 'aac', '-b:a', '192k'])

        temp_output_path = build_temp_output_path(output_path)
        cmd.append(str(temp_output_path))

        input_names = ' -> '.join(path.name for path in input_paths)
        print(f"\n[拼接中] {input_names}")
        print(f"[输出] {output_path}")

        try:
            run_ffmpeg_with_progress(cmd, temp_output_path, output_path)
            in_bytes = sum(path.stat().st_size for path in input_paths)
            out_bytes = output_path.stat().st_size
            ratio_pct = (out_bytes / in_bytes * 100.0) if in_bytes else 0.0
            print(
                f"[成功] 拼接完成: {output_path.name} "
                f"({format_size_mib(in_bytes)} -> {format_size_mib(out_bytes)}, {ratio_pct:.1f}%)"
            )
            return True
        except subprocess.CalledProcessError as exc:
            print("[错误] 视频拼接失败")
            print(f"FFmpeg 报错信息:\n{exc.stderr}")
            return False


def main():
    parser = argparse.ArgumentParser(
        description="按文件、目录或正则表达式查找视频，默认使用视觉近无损 HEVC 10-bit 高效压缩（自动支持 GPU NVENC / CPU libx265）。"
    )
    parser.add_argument("-f", "--file", nargs='+', required=True, help="[必填] 输入目标，可以是一个或多个文件、文件夹，或正则表达式")
    parser.add_argument("-e", "--ext", nargs='+', default=['.mp4', '.mkv', '.lrf', '.avi'], help="要搜索的视频扩展名，用空格隔开，不区分大小写（默认：.mp4 .mkv .lrf .avi）")
    parser.add_argument("-z", "--compress", action="store_true", help="显式指定视觉近无损 HEVC 高效压缩预设（现已为默认行为，保留此参数向后兼容）")
    parser.add_argument("-c", "--vcodec", default=None, help="视频编码器（默认自动选 HEVC：GPU hevc_nvenc / CPU libx265；可手动指定如 libx264 切回常规模式）")
    parser.add_argument("--crf", type=int, default=None, help="视频质量参数（默认 HEVC 下 GPU CQ=34 / CPU CRF=26；常规编码器默认 23，越小画质越高）")
    parser.add_argument("--fps", type=int, help="输出视频帧率，例如 30、60；不传则保持原视频帧率")
    parser.add_argument("--resolution", type=int, choices=[1080, 720, 360], help="输出分辨率短边，仅支持 1080、720、360；横向按高度缩放，纵向按宽度缩放")
    parser.add_argument("-o", "--output-ext", default="mp4", help="输出文件扩展名，例如 mp4 或 .mkv（默认: mp4；传空字符串则保持原扩展名）")
    parser.add_argument("--suffix", default="_encoded", help="输出文件名的追加后缀（默认: _encoded）")
    parser.add_argument("--rotation", type=int, nargs='?', const=90, default=0, choices=[0, 90, 180, 270], help="逆时针旋转角度；仅传 --rotation 时默认 90 度，不传则不旋转。先旋转再缩放和裁剪")
    parser.add_argument("--crop-top-left", nargs=2, type=int, metavar=("X1", "Y1"), help="裁剪区域左上角坐标，例如: --crop-top-left 100 50")
    parser.add_argument("--crop-bottom-right", nargs=2, type=int, metavar=("X2", "Y2"), help="裁剪区域右下角坐标，例如: --crop-bottom-right 1820 1030")
    parser.add_argument("--start-time", type=parse_time_to_seconds, help="提取开始时间，支持 h:m:s、m:s、s 及小数秒，例如 00:01:30、1:30.5、90")
    parser.add_argument("--end-time", type=parse_time_to_seconds, help="提取结束时间，支持 h:m:s、m:s、s 及小数秒，例如 00:02:10、2:10.5、130")
    parser.add_argument("--nvidia", action="store_true", help="显式使用 NVIDIA NVENC 硬件加速编码（默认 HEVC 下已自动检测）")
    parser.add_argument("--cpu", action="store_true", help="强制使用 CPU 编码（跳过 GPU 自动检测，默认 HEVC 下使用 libx265）")
    parser.add_argument("--speed", type=parse_speed_factor, default=1.0, help="音视频倍速，1.0 为原速，2.0 为 2 倍速，0.5 为慢放")
    parser.add_argument("--tune", default="none", choices=["animation", "film", "grain", "stillimage", "fastdecode", "zerolatency", "psnr", "ssim", "none"], help="libx264/libx265 编码调优参数，不传则不启用；仿真/动画类画面可用 animation")
    parser.add_argument("--no_sound", action="store_true", help="移除视频的音频流，输出无声视频")
    parser.add_argument("--concat", action="store_true", help="将去重后的多个视频按命令行输入顺序拼接为一个视频")

    args = parser.parse_args()

    try:
        crop = validate_crop_args(args.crop_top_left, args.crop_bottom_right)
    except ValueError as exc:
        print(f"[错误] {exc}")
        sys.exit(1)

    if args.start_time is not None and args.end_time is not None and args.end_time <= args.start_time:
        print("[错误] 时间范围无效：--end-time 必须大于 --start-time。")
        sys.exit(1)

    try:
        resolved_vcodec, effective_crf, effective_nvidia, use_compress, backend_desc = resolve_encoding_mode(
            args.compress,
            args.vcodec,
            args.crf,
            args.nvidia,
            args.cpu,
            tune=args.tune,
        )
    except ValueError as exc:
        print(f"[错误] {exc}")
        sys.exit(1)

    extensions = [ext if ext.startswith('.') else f'.{ext}' for ext in args.ext]

    try:
        found_files, search_descriptions = resolve_all_input_targets(args.file, extensions)
    except ValueError as exc:
        print(f"[错误] {exc}")
        sys.exit(1)

    print(f"输入目标: {', '.join(args.file)}")
    print("解析方式:")
    for search_desc in search_descriptions:
        print(f"  - {search_desc}")
    print(f"目标格式: {', '.join(extensions)}")
    if use_compress:
        print("编码预设: 视觉近无损高效压缩 (HEVC hvc1 + faststart，默认模式)")
    print(f"运行后端: {backend_desc}")
    print(f"视频编码器: {resolved_vcodec}")
    quality_label = "CQ" if effective_nvidia else "CRF"
    print(f"质量参数({quality_label}): {effective_crf}")
    if args.rotation:
        print(f"旋转: 逆时针 {args.rotation} 度")
    if resolved_vcodec in ("libx264", "libx265") and args.tune != "none":
        print(f"编码调优(tune): {args.tune}")
    if args.fps is not None:
        print(f"目标帧率: {args.fps} fps")
    if args.resolution is not None:
        print(f"目标分辨率: {args.resolution}p")
    normalized_ext = normalize_extension(args.output_ext)
    if normalized_ext:
        print(f"输出扩展名: {normalized_ext}")
    if args.speed != 1.0:
        print(f"倍速: {args.speed}x")
    if args.no_sound:
        print("音频: 移除音频流")
    if crop is not None:
        print(
            "裁剪区域: "
            f"左上=({crop['x']}, {crop['y']}), "
            f"右下=({crop['x'] + crop['width']}, {crop['y'] + crop['height']})"
        )
    if args.start_time is not None or args.end_time is not None:
        start_label = format_seconds(args.start_time) if args.start_time is not None else "开头"
        end_label = format_seconds(args.end_time) if args.end_time is not None else "结尾"
        print(f"提取时间段: {start_label} -> {end_label}")

    if not found_files:
        print("没有找到符合条件的视频文件。")
        sys.exit(0)

    try:
        if args.concat:
            if len(found_files) < 2:
                print("[错误] --concat 至少需要两个去重后的视频文件。")
                sys.exit(1)

            output_path = build_output_path(
                found_files[0],
                args.suffix,
                args.output_ext,
            )
            if output_path.resolve() in found_files:
                print(f"[错误] 拼接输出不能覆盖输入文件: {output_path}")
                sys.exit(1)

            print("拼接顺序:")
            for index, file_path in enumerate(found_files, start=1):
                print(f"  {index}. {file_path}")

            succeeded = concat_videos(
                found_files,
                output_path,
                vcodec=resolved_vcodec,
                crf=effective_crf,
                fps=args.fps,
                resolution=args.resolution,
                crop=crop,
                start_time=args.start_time,
                end_time=args.end_time,
                speed=args.speed,
                use_nvidia=effective_nvidia,
                no_sound=args.no_sound,
                tune=args.tune,
                rotation=args.rotation,
                compress=use_compress,
            )
            sys.exit(0 if succeeded else 1)

        print(f"共找到 {len(found_files)} 个视频文件。开始编码任务...\n")
        print("-" * 40)

        planned_outputs = set()
        failed_count = 0

        for file_path in found_files:
            output_path = build_output_path(file_path, args.suffix, args.output_ext)

            # 输出路径与输入路径相同则跳过，避免覆盖源文件
            if output_path == file_path:
                print(f"[跳过] 输出文件名与源文件相同: {file_path.name}")
                continue

            # 默认命名模式下，跳过已经包含后缀的文件，防止重复编码
            if args.suffix and args.suffix in file_path.stem:
                print(f"[跳过] 该文件似乎已被编码过: {file_path.name}")
                continue

            # 同目录下如果不同源文件会写到同一目标，直接跳过后续冲突项
            if output_path in planned_outputs:
                print(f"[跳过] 输出文件名冲突: {file_path.name} -> {output_path.name}")
                continue
            planned_outputs.add(output_path)

            ok = encode_video(
                file_path,
                output_path,
                vcodec=resolved_vcodec,
                crf=effective_crf,
                fps=args.fps,
                resolution=args.resolution,
                crop=crop,
                start_time=args.start_time,
                end_time=args.end_time,
                speed=args.speed,
                use_nvidia=effective_nvidia,
                no_sound=args.no_sound,
                tune=args.tune,
                rotation=args.rotation,
                compress=use_compress,
            )
            if not ok:
                failed_count += 1

        print("\n" + "-" * 40)
        if failed_count:
            print(f"处理结束，但有 {failed_count} 个文件编码失败。")
            sys.exit(1)
        print("所有任务处理完毕！")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
