#!/usr/bin/env python3
"""Batch compress images offline by default (or via the TinyPNG API) and keep *_origin backups.

Overview:
    Compress PNG, JPG/JPEG, WebP, AVIF, and JXL locally without uploading or quota limits.
    Default offline mode uses perceptual quality-to-size optimization ("balanced" preset):
      - JPEG: Adaptive luminance SSIM (mean + p05) binary search + MozJPEG progressive entropy pass.
      - PNG:  Perceptual palette quantization (libimagequant) + oxipng lossless recompression.
      - WebP: Adaptive luminance SSIM binary search with libwebp method=6.
      - AVIF: Adaptive luminance SSIM binary search with libavif.
      - JXL:  Perceptual Butteraugli distance encoding with libjxl.
    Optionally switch back to the official TinyPNG API with --online.
    Rename photo.png to photo_origin.png and save the compressed image as photo.png.

Quick Start:
    python3 tinyimg.py /path/to/images
    python3 tinyimg.py first.png second.jpg "photo with spaces.png"

Full Command:
    python3 tinyimg.py /path/to/images --recursive --jobs 4
    python3 tinyimg.py /path/to/images --preset high
    python3 tinyimg.py /path/to/images --preset small --resize 1080
    python3 tinyimg.py /path/to/images --suffix _small --scale 0.5
    python3 tinyimg.py /path/to/images --online --timeout 120
    python3 tinyimg.py --usage

Options:
    paths: Image files or directories separated by spaces; defaults to the current directory.
    -r, --recursive: Scan all subdirectories without following directory symlinks.
    --preset: Offline quality/size preset: balanced (default), high, or small.
    --online: Use the official TinyPNG cloud API instead of local offline compression.
    --reset-key: Prompt for and save a replacement TinyPNG API key (online mode).
    --timeout: Timeout per network operation in seconds (online mode); default: 120.
    -j, --jobs: Number of parallel worker processes; default: 4.
    --usage: Query monthly TinyPNG API usage without compressing images, then exit.
    --suffix: Append this suffix to compressed image stems; default: no suffix.
    --resize: Set the longest edge to 1080, 720, or 360 pixels, preserving aspect ratio.
    --scale: Multiply both dimensions by a finite positive factor, e.g. 0.5.

Notes:
    Offline mode auto-activates $XDG_DATA_HOME/tinyimg/venv (default ~/.local/share/tinyimg/venv)
    when installed, so running `tinyimg` works regardless of the active conda/venv Python.
    Install offline codecs once with:
      uv venv ~/.local/share/tinyimg/venv && uv pip install --python ~/.local/share/tinyimg/venv/bin/python -r requirements.txt
    --resize and --scale are mutually exclusive and require Pillow (pip install Pillow).
    Resizing may enlarge images. Dimensions are rounded to at least one pixel.
    Animated images fail locally instead of silently dropping frames.
    Without --resize/--scale, offline mode guarantees compressed output is never larger than the
    original; already-optimal images are skipped untouched when writing in-place.
    Skip *_origin backups, legacy *_tiny files, symlinks, and existing backup/output conflicts.
    With --suffix, also skip stems ending in that suffix. Existing backups mark processed images.
    Only rename originals after complete encoding/download; never overwrite an existing backup.
    Sizes use decimal MB (1 MB = 1,000,000 bytes).
"""

import argparse
import base64
from concurrent.futures import ProcessPoolExecutor, as_completed
import getpass
import http.client
from io import BytesIO
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".jxl"}
API_URL = "https://api.tinify.com/shrink"
FREE_MONTHLY_LIMIT = 500
MAX_PRESERVED_ICC_BYTES = 16 * 1024
SSIM_MAX_EDGE = 1600

# Calibrated offline presets:
# "balanced" matches/beats TinyPNG size while maintaining equal or better SSIM.
OFFLINE_PRESETS = {
    "balanced": {
        "jpeg": {"min_q": 65, "max_q": 85, "mean_ssim": 0.935, "p05_ssim": 0.800, "fallback_q": 68},
        "png": {"min_q": 65, "max_q": 85, "oxipng_level": 4},
        "webp": {"min_q": 68, "max_q": 85, "mean_ssim": 0.945, "p05_ssim": 0.830, "fallback_q": 78},
        "avif": {"min_q": 48, "max_q": 72, "mean_ssim": 0.945, "p05_ssim": 0.830, "fallback_q": 54},
        "jxl": {"distance": 2.0, "effort": 7},
    },
    "high": {
        "jpeg": {"min_q": 76, "max_q": 90, "mean_ssim": 0.965, "p05_ssim": 0.880, "fallback_q": 80},
        "png": {"min_q": 80, "max_q": 95, "oxipng_level": 4},
        "webp": {"min_q": 78, "max_q": 90, "mean_ssim": 0.970, "p05_ssim": 0.900, "fallback_q": 84},
        "avif": {"min_q": 58, "max_q": 78, "mean_ssim": 0.970, "p05_ssim": 0.900, "fallback_q": 66},
        "jxl": {"distance": 1.2, "effort": 7},
    },
    "small": {
        "jpeg": {"min_q": 55, "max_q": 78, "mean_ssim": 0.910, "p05_ssim": 0.740, "fallback_q": 60},
        "png": {"min_q": 50, "max_q": 75, "oxipng_level": 4},
        "webp": {"min_q": 58, "max_q": 78, "mean_ssim": 0.920, "p05_ssim": 0.780, "fallback_q": 70},
        "avif": {"min_q": 40, "max_q": 64, "mean_ssim": 0.920, "p05_ssim": 0.780, "fallback_q": 46},
        "jxl": {"distance": 2.8, "effort": 7},
    },
}


def offline_venv_dir():
    """Return the dedicated offline virtual environment path."""
    data_root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return data_root / "tinyimg" / "venv"


def maybe_reexec_offline_venv():
    """Re-exec inside the dedicated offline venv if present and codecs are missing."""
    if os.environ.get("TINYIMG_NO_REEXEC"):
        return
    venv_dir = offline_venv_dir()
    venv_python = venv_dir / "bin" / "python"
    if not venv_python.is_file():
        return
    try:
        if Path(sys.prefix).resolve() == venv_dir.resolve():
            return
    except OSError:
        return
    try:
        import mozjpeg_lossless_optimization  # noqa: F401
        import imagequant  # noqa: F401
        import oxipng  # noqa: F401
        return
    except ImportError:
        pass
    os.environ["TINYIMG_NO_REEXEC"] = "1"
    os.execv(str(venv_python), [str(venv_python), *sys.argv])


def format_size(size):
    """Format a byte count in decimal megabytes."""
    return f"{size / 1_000_000:,.3f} MB"


def load_key(reset=False):
    """Load the saved key or prompt for one and save it with owner-only permissions."""
    config_root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    key_path = config_root / "tinyimg" / "api_key"
    if not reset and key_path.exists():
        key_path.chmod(0o600)
        key = key_path.read_text(encoding="utf-8").strip()
        if key:
            return key
    if not sys.stdin.isatty():
        raise ValueError("Run the script in an interactive terminal first to enter your API key.")
    key = getpass.getpass("Enter your TinyPNG API key (input hidden): ").strip()
    if not key or any(character.isspace() for character in key):
        raise ValueError("The API key must not be empty or contain whitespace.")
    key_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=key_path.parent,
                                         delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            stream.write(key + "\n")
        os.replace(temporary, key_path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(f"API key saved to: {key_path}")
    return key


def find_images(target, recursive):
    """Collect supported images without following directory symlinks during recursion."""
    if target.is_file():
        if target.suffix.lower() not in EXTENSIONS:
            raise ValueError(f"Unsupported image format: {target.suffix}")
        return [target]
    if not target.is_dir():
        raise ValueError(f"Path does not exist or is not a regular file or directory: {target}")
    images = []
    for directory, subdirectories, filenames in os.walk(target, onerror=raise_walk_error):
        subdirectories.sort()
        for name in sorted(filenames):
            path = Path(directory) / name
            if path.suffix.lower() in EXTENSIONS and path.is_file():
                images.append(path)
        if not recursive:
            break
    return images


def raise_walk_error(error):
    """Report directory access errors instead of silently omitting images."""
    raise error


def backup_path(source):
    """Return the original image backup path with its extension preserved."""
    return source.with_name(f"{source.stem}_origin{source.suffix}")


def publish_compressed_bytes(source, destination, original_stat, payload):
    """Atomically back up source to *_origin and publish compressed payload bytes."""
    backup = backup_path(source)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".tinyimg-",
                                         delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), original_stat.st_mode & 0o777)
            stream.write(payload)
        current_stat = source.stat()
        if (original_stat.st_ino, original_stat.st_size, original_stat.st_mtime_ns) != (
                current_stat.st_ino, current_stat.st_size, current_stat.st_mtime_ns):
            raise ValueError(f"Source changed during compression; left untouched: {source}")
        # A hard link reserves the backup name without overwriting another file.
        os.link(source, backup)
        try:
            if destination == source:
                os.replace(temporary, destination)
            else:
                os.link(temporary, destination)
        except BaseException:
            backup.unlink()
            raise
        if destination != source:
            source.unlink()
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _register_optional_pillow_plugins():
    """Register optional Pillow codec plugins when installed."""
    try:
        import pillow_avif  # noqa: F401
    except ImportError:
        pass


class _LuminanceSSIMReference:
    """Precomputed luminance statistics for fast repeated SSIM evaluation during binary search."""

    _KERNEL = (0.00443, 0.05399, 0.24197, 0.39894, 0.24197, 0.05399, 0.00443)

    def __init__(self, image):
        import numpy as np
        from PIL import Image

        self.np = np
        self.kernel = np.array(self._KERNEL, dtype=np.float32)
        gray = image.convert("L")
        self.eval_size = None
        if max(gray.size) > SSIM_MAX_EDGE:
            scale = SSIM_MAX_EDGE / max(gray.size)
            self.eval_size = (max(1, round(gray.width * scale)), max(1, round(gray.height * scale)))
            gray = gray.resize(self.eval_size, Image.Resampling.BILINEAR)
        self.ref = np.asarray(gray, dtype=np.float32)
        self.mu1 = self._blur2d(self.ref)
        self.mu1_sq = self.mu1 * self.mu1
        self.sigma1_sq = np.maximum(0.0, self._blur2d(self.ref * self.ref) - self.mu1_sq)

    def _blur2d(self, array):
        np = self.np
        k = self.kernel
        pad = 3
        xp = np.pad(array, ((0, 0), (pad, pad)), mode="reflect")
        horiz = sum(k[i] * xp[:, i:i + array.shape[1]] for i in range(7))
        yp = np.pad(horiz, ((pad, pad), (0, 0)), mode="reflect")
        return sum(k[i] * yp[i:i + array.shape[0], :] for i in range(7))

    def score(self, candidate_image):
        """Return (mean_ssim, p05_ssim) between reference and candidate image."""
        from PIL import Image

        gray = candidate_image.convert("L")
        if self.eval_size is not None and gray.size != self.eval_size:
            gray = gray.resize(self.eval_size, Image.Resampling.BILINEAR)
        cand = self.np.asarray(gray, dtype=self.np.float32)
        mu2 = self._blur2d(cand)
        mu2_sq = mu2 * mu2
        mu1_mu2 = self.mu1 * mu2
        sigma2_sq = self.np.maximum(0.0, self._blur2d(cand * cand) - mu2_sq)
        sigma12 = self._blur2d(self.ref * cand) - mu1_mu2
        c1 = (0.01 * 255.0) ** 2
        c2 = (0.03 * 255.0) ** 2
        ssim_map = ((2.0 * mu1_mu2 + c1) * (2.0 * sigma12 + c2)) / (
            (self.mu1_sq + mu2_sq + c1) * (self.sigma1_sq + sigma2_sq + c2)
        )
        return float(self.np.mean(ssim_map)), float(self.np.percentile(ssim_map, 5))


class LocalImgCompressor:
    """Offline perceptual image compressor with per-format best-practice encoders."""

    def __init__(self, preset="balanced", resize=None, scale=None):
        """Configure offline quality preset and optional resizing."""
        self.preset_name = preset
        self.preset = OFFLINE_PRESETS[preset]
        self.resize = resize
        self.scale = scale

    @staticmethod
    def _has_meaningful_alpha(image):
        """Return True if image has an alpha channel with any non-opaque pixel."""
        if "A" not in image.getbands():
            return False
        alpha = image.getchannel("A")
        lo, _ = alpha.getextrema()
        return lo < 255

    @staticmethod
    def _icc_profile(image):
        """Preserve compact ICC color profiles while stripping oversized metadata."""
        profile = image.info.get("icc_profile")
        if profile and len(profile) <= MAX_PRESERVED_ICC_BYTES:
            return profile
        return None

    def _resize_if_needed(self, image):
        """Resize image with Lanczos when --resize or --scale is active."""
        if self.resize is None and self.scale is None:
            return image, False
        from PIL import Image

        factor = self.scale if self.scale is not None else self.resize / max(image.size)
        dimensions = tuple(max(1, round(edge * factor)) for edge in image.size)
        return image.resize(dimensions, Image.Resampling.LANCZOS), True

    @staticmethod
    def _adaptive_search(ref_image, min_q, max_q, target_mean, target_p05, fallback_q, encode_fn, decode_fn):
        """Find the lowest encoder quality meeting both mean and p05 luminance SSIM targets."""
        try:
            ssim_ref = _LuminanceSSIMReference(ref_image)
        except ImportError:
            return encode_fn(fallback_q)

        lo, hi = min_q, max_q
        best_payload = None
        while lo <= hi:
            mid = (lo + hi) // 2
            payload = encode_fn(mid)
            decoded = decode_fn(payload)
            mean_s, p05_s = ssim_ref.score(decoded)
            if mean_s >= target_mean and p05_s >= target_p05:
                best_payload = payload
                hi = mid - 1
            else:
                lo = mid + 1
        if best_payload is None:
            best_payload = encode_fn(max_q)
        return best_payload

    @staticmethod
    def _mozjpeg_optimize(jpeg_bytes, keep_icc=False):
        """Run MozJPEG lossless progressive + optimal Huffman pass when available."""
        try:
            import mozjpeg_lossless_optimization
            copy_mode = (
                mozjpeg_lossless_optimization.COPY_MARKERS.ICC
                if keep_icc
                else mozjpeg_lossless_optimization.COPY_MARKERS.NONE
            )
            optimized = mozjpeg_lossless_optimization.optimize(jpeg_bytes, copy=copy_mode)
            return optimized if len(optimized) < len(jpeg_bytes) else jpeg_bytes
        except Exception:
            return jpeg_bytes

    def _compress_jpeg(self, raw_bytes, image, resized, exif_orientation):
        from PIL import Image

        cfg = self.preset["jpeg"]
        icc = self._icc_profile(image)
        rgb = image.convert("L") if image.mode == "L" else image.convert("RGB")

        def encode_jpeg(quality):
            out = BytesIO()
            kwargs = {
                "format": "JPEG",
                "quality": quality,
                "optimize": True,
                "progressive": True,
                "subsampling": "4:2:0",
            }
            if icc:
                kwargs["icc_profile"] = icc
            rgb.save(out, **kwargs)
            return out.getvalue()

        def decode_jpeg(data):
            with Image.open(BytesIO(data)) as decoded:
                return decoded.convert("RGB")

        candidate = self._adaptive_search(
            rgb,
            cfg["min_q"],
            cfg["max_q"],
            cfg["mean_ssim"],
            cfg["p05_ssim"],
            cfg["fallback_q"],
            encode_jpeg,
            decode_jpeg,
        )
        candidate = self._mozjpeg_optimize(candidate, keep_icc=bool(icc))

        if not resized:
            options = [candidate, raw_bytes]
            # Lossless MozJPEG strips EXIF; only safe on original bytes when orientation is normal (1).
            if exif_orientation in (None, 1):
                options.append(self._mozjpeg_optimize(raw_bytes, keep_icc=bool(icc)))
            return min(options, key=len)
        return candidate

    @staticmethod
    def _oxipng_optimize(png_bytes, level):
        """Run oxipng lossless DEFLATE + safe chunk stripping when available."""
        try:
            import oxipng
            return oxipng.optimize_from_memory(
                png_bytes,
                level=level,
                strip=oxipng.StripChunks.safe(),
                optimize_alpha=True,
            )
        except Exception:
            return png_bytes

    def _compress_png(self, raw_bytes, image, resized):
        cfg = self.preset["png"]
        icc = self._icc_profile(image)
        candidates = []

        # 1. Always prepare a lossless baseline.
        if resized:
            base_buf = BytesIO()
            save_kw = {"format": "PNG", "optimize": True}
            if icc:
                save_kw["icc_profile"] = icc
            image.save(base_buf, **save_kw)
            lossless = self._oxipng_optimize(base_buf.getvalue(), cfg["oxipng_level"])
            candidates.append(lossless)
        else:
            candidates.append(raw_bytes)
            candidates.append(self._oxipng_optimize(raw_bytes, cfg["oxipng_level"]))

        # 2. Perceptual palette quantization (TinyPNG's signature technique) for truecolor PNGs.
        if image.mode not in ("1", "P"):
            try:
                import imagequant

                rgba = image.convert("RGBA")
                quantized = imagequant.quantize_pil_image(
                    rgba,
                    dithering_level=1.0,
                    max_colors=256,
                    min_quality=cfg["min_q"],
                    max_quality=cfg["max_q"],
                )
                q_buf = BytesIO()
                save_kw = {"format": "PNG", "optimize": True}
                if icc:
                    save_kw["icc_profile"] = icc
                quantized.save(q_buf, **save_kw)
                q_opt = self._oxipng_optimize(q_buf.getvalue(), cfg["oxipng_level"])
                candidates.append(q_opt)
            except Exception:
                # QualityError (e.g. smooth gradients that would band) or missing imagequant -> keep lossless.
                pass

        return min(candidates, key=len)

    def _compress_webp(self, raw_bytes, image, resized):
        from PIL import Image

        cfg = self.preset["webp"]
        icc = self._icc_profile(image)
        has_alpha = self._has_meaningful_alpha(image)
        work = image.convert("RGBA" if has_alpha else "RGB")

        def encode_webp(quality):
            out = BytesIO()
            kwargs = {"format": "WEBP", "quality": quality, "method": 6}
            if icc:
                kwargs["icc_profile"] = icc
            work.save(out, **kwargs)
            return out.getvalue()

        def decode_webp(data):
            with Image.open(BytesIO(data)) as decoded:
                return decoded.convert("RGB")

        candidate = self._adaptive_search(
            work,
            cfg["min_q"],
            cfg["max_q"],
            cfg["mean_ssim"],
            cfg["p05_ssim"],
            cfg["fallback_q"],
            encode_webp,
            decode_webp,
        )
        if not resized and len(raw_bytes) <= len(candidate):
            return raw_bytes
        return candidate

    def _compress_avif(self, raw_bytes, image, resized):
        from PIL import Image

        _register_optional_pillow_plugins()
        cfg = self.preset["avif"]
        icc = self._icc_profile(image)
        has_alpha = self._has_meaningful_alpha(image)
        work = image.convert("RGBA" if has_alpha else "RGB")

        def encode_avif(quality):
            out = BytesIO()
            kwargs = {"format": "AVIF", "quality": quality, "speed": 6}
            if icc:
                kwargs["icc_profile"] = icc
            work.save(out, **kwargs)
            return out.getvalue()

        def decode_avif(data):
            with Image.open(BytesIO(data)) as decoded:
                return decoded.convert("RGB")

        try:
            candidate = self._adaptive_search(
                work,
                cfg["min_q"],
                cfg["max_q"],
                cfg["mean_ssim"],
                cfg["p05_ssim"],
                cfg["fallback_q"],
                encode_avif,
                decode_avif,
            )
        except KeyError as error:
            raise ValueError(
                "AVIF offline encoding requires pillow-avif-plugin. "
                "Install it in ~/.local/share/tinyimg/venv or use --online."
            ) from error
        if not resized and len(raw_bytes) <= len(candidate):
            return raw_bytes
        return candidate

    def _compress_jxl(self, raw_bytes, image, resized):
        try:
            import imagecodecs
            import numpy as np
        except ImportError as error:
            raise ValueError(
                "JXL offline encoding requires imagecodecs and numpy. "
                "Install them in ~/.local/share/tinyimg/venv or use --online."
            ) from error

        cfg = self.preset["jxl"]
        has_alpha = self._has_meaningful_alpha(image)
        work = image.convert("RGBA" if has_alpha else "RGB")
        arr = np.asarray(work, dtype=np.uint8)
        candidate = imagecodecs.jpegxl_encode(
            arr,
            level=None,
            distance=cfg["distance"],
            effort=cfg["effort"],
        )
        if not resized and len(raw_bytes) <= len(candidate):
            return raw_bytes
        return candidate

    def _open_image(self, raw_bytes, suffix):
        """Decode source bytes with Pillow (or imagecodecs for JXL)."""
        _register_optional_pillow_plugins()
        from PIL import Image, ImageOps

        if suffix == ".jxl":
            try:
                import imagecodecs
            except ImportError as error:
                raise ValueError(
                    "JXL offline decoding requires imagecodecs. "
                    "Install it in ~/.local/share/tinyimg/venv or use --online."
                ) from error
            arr = imagecodecs.jpegxl_decode(raw_bytes)
            if arr.ndim == 4:
                raise ValueError("Compressing animated JXL images is not supported offline.")
            return Image.fromarray(arr), 1

        with Image.open(BytesIO(raw_bytes)) as original:
            if getattr(original, "is_animated", False) or getattr(original, "n_frames", 1) > 1:
                raise ValueError("Compressing animated images is not supported offline (use --online).")
            exif_orientation = original.getexif().get(274, 1)
            icc = original.info.get("icc_profile")
            transposed = ImageOps.exif_transpose(original)
            loaded = transposed.copy()
            if icc:
                loaded.info["icc_profile"] = icc
            return loaded, exif_orientation

    def compress(self, source, destination):
        """Compress one image locally and atomically publish output with *_origin backup."""
        backup = backup_path(source)
        if source.is_symlink() or os.path.lexists(backup):
            raise ValueError(f"Source is a symlink or its backup already exists: {source}")
        if destination != source and os.path.lexists(destination):
            raise FileExistsError(f"Output already exists: {destination}")

        original_stat = source.stat()
        raw_bytes = source.read_bytes()
        suffix = source.suffix.lower()

        image, exif_orientation = self._open_image(raw_bytes, suffix)
        image, resized = self._resize_if_needed(image)

        if suffix in (".jpg", ".jpeg"):
            payload = self._compress_jpeg(raw_bytes, image, resized, exif_orientation)
        elif suffix == ".png":
            payload = self._compress_png(raw_bytes, image, resized)
        elif suffix == ".webp":
            payload = self._compress_webp(raw_bytes, image, resized)
        elif suffix == ".avif":
            payload = self._compress_avif(raw_bytes, image, resized)
        elif suffix == ".jxl":
            payload = self._compress_jxl(raw_bytes, image, resized)
        else:
            raise ValueError(f"Unsupported image format: {suffix}")

        if not resized and destination == source and len(payload) >= len(raw_bytes):
            return original_stat.st_size, original_stat.st_size, True

        publish_compressed_bytes(source, destination, original_stat, payload)
        return original_stat.st_size, len(payload), False


class TinyImgClient:
    """Handle Tinify uploads, downloads, and usage tracking."""

    def __init__(self, key, timeout, resize=None, scale=None):
        """Configure client authentication and the network timeout."""
        token = base64.b64encode(f"api:{key}".encode()).decode("ascii")
        self.authorization = f"Basic {token}"
        self.timeout = timeout
        self.compression_count = None
        self.resize = resize
        self.scale = scale

    def prepare_upload(self, source):
        """Resize image bytes locally when requested, leaving the source untouched."""
        data = source.read_bytes()
        if self.resize is None and self.scale is None:
            return data
        _register_optional_pillow_plugins()
        from PIL import Image, ImageOps

        with Image.open(BytesIO(data)) as original:
            if getattr(original, "is_animated", False):
                raise ValueError("Resizing animated images is not supported.")
            image_format = original.format
            image = ImageOps.exif_transpose(original)
            factor = self.scale if self.scale is not None else self.resize / max(image.size)
            dimensions = tuple(max(1, round(edge * factor)) for edge in image.size)
            resized = image.resize(dimensions, Image.Resampling.LANCZOS)
            output = BytesIO()
            options = {}
            if image_format in ("JPEG", "WEBP", "AVIF"):
                options["quality"] = 100
            if image_format == "JPEG":
                options["subsampling"] = 0
            try:
                resized.save(output, format=image_format, **options)
            except KeyError as error:
                raise ValueError(f"Pillow cannot encode this image format: {image_format}") from error
            return output.getvalue()

    def record_usage(self, headers):
        """Keep the highest reported count when concurrent responses arrive out of order."""
        count = headers.get("Compression-Count")
        if count is not None:
            self.compression_count = max(self.compression_count or 0, int(count))

    def request(self, url, data=None):
        """Send an authenticated request and record the reported monthly usage."""
        request = Request(url, data=data, headers={"Authorization": self.authorization})
        if data is not None:
            request.add_header("Content-Type", "application/octet-stream")
        try:
            response = urlopen(request, timeout=self.timeout)
        except HTTPError as error:
            self.record_usage(error.headers)
            raise
        self.record_usage(response.headers)
        return response

    def query_usage(self):
        """Read usage with the empty POST used by the official SDK for key validation."""
        self.compression_count = None
        try:
            with self.request(API_URL, data=b""):
                pass
        except HTTPError as error:
            error.close()
            if error.code not in (400, 429):
                raise
            if error.code == 429:
                print("API reports a quota or rate limit (HTTP 429).")
        if self.compression_count is None:
            raise ValueError("Tinify did not return a Compression-Count header; usage is unavailable.")
        return self.compression_count

    def print_usage(self):
        """Display account usage and the remaining allowance under the free tier."""
        if self.compression_count is not None:
            remaining = max(0, FREE_MONTHLY_LIMIT - self.compression_count)
            print(f"Account compressions used this month: {self.compression_count}")
            print(f"Free monthly allowance remaining: {remaining}/{FREE_MONTHLY_LIMIT}")
            print("Free-tier estimate only; paid billing limits are not returned by this API.")

    def compress(self, source, destination):
        """Download compression before backing up the original and publishing the output."""
        backup = backup_path(source)
        if source.is_symlink() or os.path.lexists(backup):
            raise ValueError(f"Source is a symlink or its backup already exists: {source}")
        if destination != source and os.path.lexists(destination):
            raise FileExistsError(f"Output already exists: {destination}")
        original_stat = source.stat()
        data = self.prepare_upload(source)
        with self.request(API_URL, data=data) as response:
            output_url = response.headers.get("Location", "")
        location = urlsplit(output_url)
        if (location.scheme != "https" or location.netloc != "api.tinify.com"
                or not location.path.startswith("/output/")):
            raise ValueError("Tinify returned an invalid download URL.")
        with self.request(output_url) as response:
            chunks = []
            output_size = 0
            while chunk := response.read(1024 * 1024):
                chunks.append(chunk)
                output_size += len(chunk)
            expected_size = response.headers.get("Content-Length")
            if output_size == 0 or (expected_size is not None and output_size != int(expected_size)):
                raise ValueError("The download is empty or incomplete; no output file was created.")
        publish_compressed_bytes(source, destination, original_stat, b"".join(chunks))
        return original_stat.st_size, output_size, False


class CompressionError(Exception):
    """Carry a worker failure and its usage count back to the parent process."""


def compress_image(worker, source, destination):
    """Compress one image in a worker and return sizes, skipped flag, and optional usage count."""
    try:
        before, after, already_optimal = worker.compress(source, destination)
    except HTTPError as error:
        error.close()
        count = getattr(worker, "compression_count", None)
        raise CompressionError(error.code, f"Tinify HTTP {error.code}", count) from None
    except (OSError, URLError, ValueError, http.client.HTTPException) as error:
        count = getattr(worker, "compression_count", None)
        raise CompressionError(None, str(error), count) from None
    return before, after, already_optimal, getattr(worker, "compression_count", None)


def main():
    """Parse CLI arguments, query usage or compress images, and report results."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", type=Path, help="Image files or directories; defaults to the current directory")
    parser.add_argument("-r", "--recursive", action="store_true", help="Process subdirectories recursively")
    parser.add_argument("--preset", choices=tuple(OFFLINE_PRESETS.keys()), default="balanced",
                        help="Offline quality/size preset: balanced (default), high, or small")
    parser.add_argument("--online", action="store_true",
                        help="Use the official TinyPNG API instead of local offline compression")
    parser.add_argument("--reset-key", action="store_true", help="Prompt for and save a replacement TinyPNG API key")
    parser.add_argument("--timeout", type=float, default=120, help="Network timeout in seconds (online mode); default: 120")
    parser.add_argument("-j", "--jobs", type=int, default=4, help="Parallel worker processes; default: 4")
    parser.add_argument("--usage", action="store_true", help="Query monthly TinyPNG API usage without compressing images")
    parser.add_argument("--suffix", default="", help="Suffix for compressed image stems; default: none")
    sizing = parser.add_mutually_exclusive_group()
    sizing.add_argument("--resize", type=int, choices=(1080, 720, 360),
                        help="Resize the longest edge to this many pixels before compression")
    sizing.add_argument("--scale", type=float,
                        help="Scale width and height by this positive factor before compression")
    args = parser.parse_intermixed_args()

    use_online = args.online or args.usage or args.reset_key
    if not use_online:
        maybe_reexec_offline_venv()

    if any(character in args.suffix for character in ("/", "\\", "\0")):
        parser.error("--suffix must not contain path separators or null characters")
    if args.suffix.lower().endswith("_origin"):
        parser.error("--suffix must not end in the reserved backup suffix _origin")
    if args.jobs < 1:
        parser.error("--jobs must be a positive integer")
    if not 0 < args.timeout < float("inf"):
        parser.error("--timeout must be a finite positive number")
    if args.scale is not None and not 0 < args.scale < float("inf"):
        parser.error("--scale must be a finite positive number")
    if not args.usage and (not use_online or args.resize is not None or args.scale is not None):
        try:
            from PIL import Image  # noqa: F401
        except ImportError:
            parser.error("Local compression/resizing requires Pillow; install it with: pip install Pillow")

    try:
        images = []
        if not args.usage:
            seen = set()
            for target in args.paths or [Path(".")]:
                for source in find_images(target.expanduser(), args.recursive):
                    identity = source.resolve()
                    if source.is_symlink() or identity not in seen:
                        images.append(source)
                        if not source.is_symlink():
                            seen.add(identity)
        if use_online:
            worker = TinyImgClient(load_key(args.reset_key), args.timeout, args.resize, args.scale)
            if args.usage:
                worker.query_usage()
                worker.print_usage()
                return 0
        else:
            worker = LocalImgCompressor(preset=args.preset, resize=args.resize, scale=args.scale)
    except HTTPError as error:
        error.close()
        print(f"Error: Tinify HTTP {error.code}. Check your API key or account status.", file=sys.stderr)
        return 1
    except (OSError, ValueError, EOFError, http.client.HTTPException) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    succeeded = skipped = failed = 0
    input_total = output_total = 0
    mode_label = "TinyPNG API (--online)" if use_online else f"local offline (preset: {args.preset})"
    print(f"Mode: {mode_label}. Found {len(images)} supported image file(s).")
    pending = []
    for source in images:
        destination = source.with_name(f"{source.stem}{args.suffix}{source.suffix}")
        generated = source.stem.lower().endswith(("_origin", "_tiny"))
        if args.suffix:
            generated = generated or source.stem.lower().endswith(args.suffix.lower())
        if (generated or source.is_symlink() or os.path.lexists(backup_path(source))
                or (destination != source and os.path.lexists(destination))):
            skipped += 1
            print(f"Skipping: {source}")
        else:
            pending.append((source, destination))
    stop = False
    with ProcessPoolExecutor(max_workers=args.jobs, mp_context=multiprocessing.get_context("spawn")) as executor:
        for offset in range(0, len(pending), args.jobs):
            futures = {}
            for source, destination in pending[offset:offset + args.jobs]:
                print(f"Compressing: {source}", flush=True)
                futures[executor.submit(compress_image, worker, source, destination)] = (source, destination)
            for future in as_completed(futures):
                source, destination = futures[future]
                try:
                    before, after, already_optimal, count = future.result()
                    if use_online and count is not None:
                        worker.record_usage({"Compression-Count": str(count)})
                except CompressionError as error:
                    failed += 1
                    status, message, count = error.args
                    if use_online and count is not None:
                        worker.record_usage({"Compression-Count": str(count)})
                    print(f"Failed ({destination}): {message}", file=sys.stderr)
                    if use_online and (status in (401, 403, 429) or (status is not None and status >= 500)):
                        stop = True
                except (OSError, URLError, ValueError, http.client.HTTPException) as error:
                    failed += 1
                    print(f"Failed ({destination}): {error}", file=sys.stderr)
                else:
                    if already_optimal:
                        skipped += 1
                        print(f"  -> Skipped (already optimal): {source} ({format_size(before)})")
                    else:
                        succeeded += 1
                        input_total += before
                        output_total += after
                        ratio = (1 - after / before) * 100 if before else 0
                        print(f"  -> {destination}: {format_size(before)} -> {format_size(after)}, reduction: {ratio:.1f}%")
            if stop:
                print("Stopped. Check your API key (--reset-key), quota, rate limit, or service status.", file=sys.stderr)
                break
    remaining = len(images) - succeeded - skipped - failed
    print(f"Done: {succeeded} succeeded, {skipped} skipped, {failed} failed, {remaining} unprocessed.")
    if input_total:
        print(f"Total size: {format_size(input_total)} -> {format_size(output_total)}, reduction: {(1 - output_total / input_total) * 100:.1f}%")
    if use_online:
        worker.print_usage()
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        sys.exit(130)
