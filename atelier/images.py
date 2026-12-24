import io
import logging
import os
import secrets
from django.core.files.uploadedfile import SimpleUploadedFile

logger = logging.getLogger("atelier.media")


def compress_uploaded_image(uploaded_file, *, max_side: int = 1400, quality: int = 82):
    """Optimize an uploaded image to WebP (resized, EXIF-oriented, metadata stripped).

    Falls back to the original file only if Pillow is unavailable or compression
    cannot safely shrink/process the image.
    """
    if not uploaded_file:
        return None
    try:
        from PIL import Image, ImageOps
    except ImportError:
        logger.warning("Pillow is not installed; skipping image compression.")
        return uploaded_file

    try:
        uploaded_file.seek(0)
        with Image.open(uploaded_file) as img:
            img = ImageOps.exif_transpose(img)
            # Guard against huge decompression bombs
            if img.width * img.height > 40_000_000:
                logger.warning("Rejected oversized image dimensions: %sx%s", img.width, img.height)
                return None

            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                img = img.convert("RGBA")
            else:
                img = img.convert("RGB")

            if max(img.width, img.height) > max_side:
                img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

            buf = io.BytesIO()
            img.save(buf, format="WEBP", quality=quality, method=6)
            optimized_bytes = buf.getvalue()

        orig_size = getattr(uploaded_file, "size", 0) or 0
        if not optimized_bytes:
            uploaded_file.seek(0)
            return uploaded_file

        # Keep optimized WebP with a clean random filename (never trusting user filename)
        new_name = f"{secrets.token_hex(12)}.webp"
        logger.info(
            "Compressed uploaded image: orig=%d bytes -> webp=%d bytes (%.1f%% saved)",
            orig_size,
            len(optimized_bytes),
            ((orig_size - len(optimized_bytes)) / orig_size * 100.0) if orig_size else 0.0,
        )
        return SimpleUploadedFile(new_name, optimized_bytes, content_type="image/webp")
    except Exception:
        logger.exception("Failed to compress uploaded image %r", os.path.basename(getattr(uploaded_file, "name", "")))
        try:
            uploaded_file.seek(0)
        except Exception:
            pass
        return uploaded_file
