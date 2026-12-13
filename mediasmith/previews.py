from PIL import Image, ImageOps

from . import media
from .errors import MediaError


def clip_options(info, options, start, *, listen=False):
    if info["type"] == "image":
        return options
    bounds = options.get("trim") or (0, options.get("duration") or info.get("duration"))
    begin, end = bounds
    if end is None:
        raise MediaError("La durée du média doit être connue pour générer un extrait.")
    if not begin <= start < end:
        start = begin
    minimum = max(0.02, 1 / (options.get("fps") or info.get("fps") or 25)) if options["has_video"] else 0.02
    start = min(start, max(begin, end - minimum))
    stop = min(start + 10, end)
    if stop <= start:
        raise MediaError("La sélection est trop courte pour générer un aperçu.")
    result = {**options, "trim": [start, stop], "duration": stop - start, "target": None,
              "preview_reencoded": bool((options["has_video"] and not options["video_encoder"])
                                        or (options["has_audio"] and not options["audio_encoder"])),
              "copy": False, "cover": {"action": "remove"}}
    result.pop("copy_tracks", None)
    caption = result.get("subtitles")
    if caption and caption.get("mode") != "burn":
        result["subtitles"] = None
    output = result["format"]
    if result["has_video"]:
        result["video_encoder"] = result["video_encoder"] or media.VIDEO_FORMATS[output][1]
    if result["has_audio"]:
        audio_encoder = (media.VIDEO_FORMATS[output][2] if result["has_video"] else
                         media.AUDIO_FORMATS.get(output, ("", "libopus"))[1])
        result["audio_encoder"] = result["audio_encoder"] or audio_encoder
    if listen:
        result.update(format="m4a", audio_encoder="aac")
    return result


def comparison(source, output, folder):
    with Image.open(output) as converted, media.open_image(source) as original:
        dimensions = converted.size
        # Both views use identical geometry, including the transparent margins in ICO.
        original = ImageOps.exif_transpose(original)
        converted.thumbnail((2560, 2560), Image.Resampling.LANCZOS)
        after = converted.convert("RGBA")
        if output.suffix == ".ico":
            before = ImageOps.pad(original.convert("RGBA"), after.size, color=(0, 0, 0, 0))
        else:
            before = original.convert("RGBA").resize(after.size, Image.Resampling.LANCZOS)
        for label, image, profile in (("before", before, original.info.get("icc_profile")),
                                      ("after", after, converted.info.get("icc_profile"))):
            image.save(folder / f"{label}.png", icc_profile=profile)
    return {"width": dimensions[0], "height": dimensions[1], "comparison": True}
