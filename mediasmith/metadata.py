import re
import subprocess
from io import BytesIO

from django.conf import settings
from PIL import Image, ImageOps, PngImagePlugin

from .errors import MediaError

FIELDS = {
    "title": "Titre", "artist": "Artiste / auteur", "album": "Album", "track": "Numéro de piste",
    "genre": "Genre", "date": "Date", "comment": "Commentaire",
}
PERSONAL = {
    "location": "Localisation", "author": "Auteur", "device": "Appareil", "software": "Logiciel",
    "comment": "Commentaires", "date": "Dates enregistrées",
}
PRIVATE_FIELDS = {"artist": "author", "comment": "comment", "date": "date"}
IMAGE_EXIF = {"jpg", "png", "webp", "avif", "tiff"}
AV_TAGS = {"mp3", "m4a", "mp4", "flac", "mkv", "mka", "webm", "ogg", "opus"}
AV_BASIC = {"wav", "avi", "mov", "aiff"}
COVER_FORMATS = {"mp3", "flac", "mp4", "m4a"}
ALIASES = {
    "title": "title", "artist": "artist", "author": "artist", "album": "album",
    "track": "track", "tracknumber": "track", "genre": "genre", "year": "date", "date": "date",
    "comment": "comment", "description": "comment",
}
EXIF_GROUPS = {
    "location": {34853},
    "author": {315, 33432, 40093},
    "device": {271, 272, 37500, 42016, 42032, 42033, 42034, 42035, 42036, 42037},
    "software": {305},
    "comment": {270, 37510, 40092},
    "date": {306, 36867, 36868, 36880, 36881, 36882, 37520, 37521, 37522},
}
PNG_KEYS = {
    "author": "author", "artist": "author", "copyright": "author", "software": "software",
    "comment": "comment", "description": "comment", "creationtime": "date", "date": "date",
    "make": "device", "model": "device", "gps": "location", "location": "location",
}
EXIF_TECHNICAL = {
    33434, 33437, 34850, 34855, 36864, 37121, 37377, 37378, 37380, 37381, 37382,
    37383, 37384, 37385, 37386, 41986, 41987, 41988, 41989, 41990, 41991, 41992,
    41993, 41994,
}


def capabilities(output):
    if output in AV_TAGS:
        fields = list(FIELDS)
    elif output in AV_BASIC:
        fields = ["title", "artist", "comment"] if output == "aiff" else ["title", "artist", "genre", "date", "comment"]
    elif output in IMAGE_EXIF:
        fields = ["title", "artist", "comment"]
    else:
        fields = []
    return {"fields": fields, "cover": output in COVER_FORMATS}


def validate(raw, info, output):
    incoming = raw.get("tags", {})
    cover = raw.get("cover", {})
    privacy = raw.get("privacy", "keep")
    if not isinstance(incoming, dict) or not isinstance(cover, dict) or privacy not in ("keep", "location", "personal"):
        raise MediaError("Les réglages de métadonnées sont invalides.")
    supported = capabilities(output)
    edits = {}
    for field, edit in incoming.items():
        if field not in FIELDS or not isinstance(edit, dict) or edit.get("action") not in ("keep", "set", "remove"):
            raise MediaError("Un réglage de métadonnées est invalide.")
        if edit["action"] == "keep":
            continue
        if edit["action"] == "set":
            if field not in supported["fields"]:
                raise MediaError(f"Le format {output.upper()} ne prend pas en charge le champ « {FIELDS[field]} ». Choisissez un autre format.")
            value = edit.get("value")
            if not isinstance(value, str) or not value.strip() or len(value) > 500 or "\x00" in value:
                raise MediaError(f"Renseignez le champ « {FIELDS[field]} » (500 caractères au maximum).")
            if field == "track" and not re.fullmatch(r"[1-9]\d{0,3}(?:/[1-9]\d{0,3})?", value.strip()):
                raise MediaError("Saisissez un numéro de piste entre 1 et 9999, éventuellement suivi du total, par exemple 2/12.")
            edits[field] = {"action": "set", "value": value.strip()}
        else:
            edits[field] = {"action": "remove"}
    cover_mode = cover.get("action", "keep")
    if cover_mode not in ("keep", "set", "remove"):
        raise MediaError("Le réglage de la pochette est invalide.")
    if cover_mode == "set":
        if not supported["cover"]:
            raise MediaError(f"Le format {output.upper()} ne peut pas contenir cette pochette. Choisissez MP3, FLAC, MP4 ou M4A.")
        token = cover.get("asset")
        if not isinstance(token, str) or not re.fullmatch(r"[a-f\d]{32}", token, re.ASCII):
            raise MediaError("Importez la pochette avant de lancer l’export.")
        cover = {"action": "set", "asset": token}
    else:
        cover = {"action": cover_mode}
    return {"tags": edits, "privacy": privacy, "cover": cover}


def changed(options):
    return bool(options.get("tags") or options.get("privacy", "keep") != "keep"
                or options.get("cover", {}).get("action", "keep") != "keep")


def summary(info, options, output):
    supported = capabilities(output)
    privacy = options.get("privacy", "keep")
    conflicts = [FIELDS[field] for field, edit in options.get("tags", {}).items()
                 if privacy == "personal" and field in PRIVATE_FIELDS and edit["action"] == "set"]
    incompatible = [FIELDS[field] for field in info.get("tags", {}) if field in FIELDS and field not in supported["fields"]]
    if info.get("cover") and not supported["cover"]:
        incompatible.append("Pochette")
    removed = [item["label"] for item in info.get("personal", [])
               if privacy == "personal" or privacy == "location" and item["id"] == "location"]
    return {"conflicts": conflicts, "incompatible": incompatible, "remove": removed}


def key_for_tag(value):
    return re.sub(r"[^a-z0-9]", "", value.lower())


def classify_av(key, value):
    key = key_for_tag(key)
    if any(token in key for token in ("gps", "location", "latitude", "longitude", "iso6709")) or "xyz" == key:
        return "location"
    if any(token in key for token in ("author", "artist", "composer", "copyright", "creator", "owner", "performer")):
        return "author"
    if any(token in key for token in ("make", "model", "serialnumber", "device", "camera")):
        return "device"
    if any(token in key for token in ("software", "encoder", "encodedby", "application")):
        if not re.match(r"^(Lavc|Lavf)\d", value):
            return "software"
    if any(token in key for token in ("comment", "description", "synopsis")):
        return "comment"
    if "date" in key or "creationtime" in key or "recordingtime" in key or key == "year":
        return "date"
    return None


def personal_list(categories):
    return [{"id": name, "label": PERSONAL[name], "value": ", ".join(sorted(categories[name]))[:350]}
            for name in PERSONAL if categories.get(name)]


def av_info(data):
    streams = data.get("streams", [])
    entries = {}
    # Les tags APIC (« Other », etc.) décrivent la pochette. Les titres
    # de sous-titres décrivent leur piste. L’éditeur utilise les tags du média.
    media_streams = [stream for stream in streams
                     if stream.get("codec_type") in {"audio", "video"}
                     and not stream.get("disposition", {}).get("attached_pic")]
    for group in [*media_streams, data.get("format", {})]:
        for key, value in group.get("tags", {}).items():
            if isinstance(value, str) and value.strip():
                entries[key.lower()] = value.strip()[:500]
    tags, personal, additional = {}, {}, {}
    for key, value in entries.items():
        canonical = ALIASES.get(key_for_tag(key))
        if canonical:
            tags[canonical] = value
        category = classify_av(key, value)
        if category:
            personal.setdefault(category, set()).add(value)
            if not canonical and re.fullmatch(r"[a-z0-9._:-]{1,70}", key) and len(additional) < 30:
                # FFmpeg attend la clé « location » pour l’atome GPS des conteneurs QuickTime.
                destination_key = "location" if category == "location" and "iso6709" in key else key
                additional[destination_key] = [category, value]
    cover = next((stream for stream in streams if stream.get("disposition", {}).get("attached_pic")), None)
    return {
        "tags": tags, "personal": personal_list(personal), "cover": bool(cover),
        "cover_index": cover.get("index") if cover else None, "cover_codec": cover.get("codec_name") if cover else None,
        "_extra_tags": additional,
    }


def exif_text(value):
    if isinstance(value, tuple) and len(value) <= 8192 and all(type(part) is int and 0 <= part <= 255 for part in value):
        value = bytes(value)
    if isinstance(value, bytes):
        if value.startswith(b"ASCII\0\0\0"):
            return value[8:].decode("ascii", "replace").rstrip("\0")[:500]
        if value.startswith(b"UNICODE\0"):
            return value[8:].decode("utf-16-be", "replace").rstrip("\0")[:500]
        try:
            return value.decode("utf-16-le").rstrip("\0")[:500]
        except UnicodeDecodeError:
            return value[:500].decode("utf-8", "replace").rstrip("\0")
    return str(value)[:500]


def gps_text(exif):
    coordinates = exif.get_ifd(34853)
    try:
        latitude, longitude = [
            " ".join(f"{float(value):g}" for value in coordinates[key]) + f" {coordinates[key - 1]}"
            for key in (2, 4)
        ]
    except (KeyError, ValueError, TypeError, ZeroDivisionError, OverflowError):
        return "Coordonnées GPS EXIF"
    return f"{latitude}, {longitude}"


def image_info(image):
    exif = image.getexif()
    nested = exif.get_ifd(34665) if 34665 in exif else {}
    all_exif = {**exif, **nested}
    tags = {}
    for name, keys in {"title": (40091,), "artist": (40093, 315), "comment": (37510, 40092, 270)}.items():
        value = next((exif_text(all_exif[key]) for key in keys if all_exif.get(key)), "")
        if value:
            tags[name] = value
    personal = {}
    for category, ids in EXIF_GROUPS.items():
        for tag in ids & all_exif.keys():
            value = all_exif[tag]
            if value:
                description = gps_text(exif) if category == "location" else "Identification EXIF" if tag == 37500 else exif_text(value)
                personal.setdefault(category, set()).add(description)
    for key, value in image.info.items():
        normalized = key_for_tag(key)
        if not isinstance(value, str) or not value.strip():
            continue
        value = value.strip()[:500]
        field = ALIASES.get(normalized)
        if field:
            tags.setdefault(field, value)
        category = PNG_KEYS.get(normalized)
        if category:
            personal.setdefault(category, set()).add(value)
    xmp = image.info.get("xmp") or image.info.get("XML:com.adobe.xmp")
    if xmp:
        if isinstance(xmp, bytes):
            xmp = xmp.decode("utf-8", "replace")
        if isinstance(xmp, str):
            patterns = {"location": "gps|latitude|longitude", "author": "author|creator", "device": "model|serial|make",
                        "software": "software|creatortool", "comment": "description|comment", "date": "createdate|datetime"}
            for key, pattern in patterns.items():
                if re.search(pattern, xmp[:100_000], re.I):
                    personal.setdefault(key, set()).add("Bloc XMP")
    return {"tags": tags, "personal": personal_list(personal), "cover": False}


def selected_values(info, options, output):
    supported = capabilities(output)["fields"]
    edits = options.get("tags", {})
    privacy = options.get("privacy", "keep")
    values = {}
    for field in supported:
        edit = edits.get(field, {})
        if edit.get("action") == "remove" or privacy == "personal" and field in PRIVATE_FIELDS:
            continue
        value = edit.get("value") if edit.get("action") == "set" else info.get("tags", {}).get(field)
        if value:
            values[field] = value
    return values


def image_save_options(image, output, options):
    if output not in IMAGE_EXIF:
        return {}
    info = image_info(image)
    values = selected_values(info, options, output)
    edits = options.get("tags", {})
    privacy = options.get("privacy", "keep")
    source_exif = image.getexif()
    safe_ids = set().union(EXIF_TECHNICAL, {40091}, *EXIF_GROUPS.values())
    exif = Image.Exif()
    for tag in safe_ids.intersection(source_exif):
        exif[tag] = source_exif.get_ifd(tag) if tag == 34853 else source_exif[tag]
    nested = {tag: value for tag, value in source_exif.get_ifd(34665).items() if tag in safe_ids} if 34665 in source_exif else {}
    remove = set()
    if privacy == "location":
        remove.update(EXIF_GROUPS["location"])
    if privacy == "personal":
        for ids in EXIF_GROUPS.values():
            remove.update(ids)
    for field, ids in {"title": {40091}, "artist": {40093, 315}, "comment": {270, 37510, 40092}}.items():
        if field in edits or field in values:
            remove.update(ids)
    for tag in remove:
        exif.pop(tag, None)
        nested.pop(tag, None)
    for field, tag in {"title": 40091, "artist": 40093}.items():
        if field in values:
            exif[tag] = (values[field] + "\0").encode("utf-16-le")
    if "comment" in values:
        nested[37510] = b"UNICODE\0" + values["comment"].encode("utf-16-be")
    if nested:
        exif[34665] = nested
    else:
        exif.pop(34665, None)
    result = {}
    if exif:
        result["exif"] = exif.tobytes()
    icc = image.info.get("icc_profile")
    # La chaîne existante rend les pixels en RGB(A). Un profil CMYK ou gris ne correspond plus.
    if icc and image.mode in {"RGB", "RGBA", "P"}:
        result["icc_profile"] = icc
    if output == "png" and privacy != "personal":
        retained = PngImagePlugin.PngInfo()
        for key, value in image.info.items():
            field = key_for_tag(key)
            if field in PNG_KEYS and field not in ALIASES and isinstance(value, str):
                if privacy != "location" or PNG_KEYS[field] != "location":
                    retained.add_text(key, value[:500])
        result["pnginfo"] = retained
    return result


def prepare_cover(blob, destination):
    if not blob or len(blob) > 10 * 1024**2:
        raise MediaError("Choisissez une pochette JPEG ou PNG de 10 Mio maximum.")
    try:
        with Image.open(BytesIO(blob), formats=["JPEG", "PNG"]) as source:
            if source.width * source.height > 32_000_000:
                raise MediaError("La pochette dépasse 32 mégapixels.")
            image = ImageOps.exif_transpose(source)
            image.thumbnail((1000, 1000))
            rgba = image.convert("RGBA")
            cover = Image.new("RGB", rgba.size, "white")
            cover.paste(rgba, mask=rgba.getchannel("A"))
            cover.save(destination, format="JPEG", quality=86, optimize=True)
    except (OSError, ValueError, Image.DecompressionBombError):
        raise MediaError("Impossible de lire la pochette. Importez un JPEG ou un PNG valide.") from None


def prepare_cover_file(path, destination):
    if settings.PRODUCTION:
        from .media import image_operation

        return image_operation("cover", destination.parent, (path, destination))
    prepare_cover(path.read_bytes(), destination)


def clean_source_cover(path, info, destination):
    from .media import LOCAL_INPUT, engine

    raw = destination.with_suffix(".raw.jpg")
    try:
        subprocess.run(
            [*engine(settings.FFMPEG, work=destination.parent), "-v", "error", "-nostdin", "-y", *LOCAL_INPUT, "-i", str(path),
             "-map", f"0:{info['cover_index']}", "-frames:v", "1", "-threads", "1",
             "-update", "1", str(raw)],
            capture_output=True, check=True, timeout=20,
        )
        prepare_cover_file(raw, destination)
    except (OSError, subprocess.SubprocessError):
        raise MediaError("La pochette d’origine ne peut pas être reprise. Supprimez-la ou remplacez-la par un JPEG ou un PNG.") from None
    finally:
        raw.unlink(missing_ok=True)


def av_flags(info, options, output, video_count, *, cover_index=None, original_input=0):
    values = selected_values(info, options, output)
    flags = []
    privacy = options.get("privacy", "keep")
    for key, (category, value) in info.get("_extra_tags", {}).items():
        if privacy != "personal" and not (privacy == "location" and category == "location"):
            flags.extend(["-metadata", f"{key}={value}"])
    for key, value in values.items():
        key = "author" if output == "aiff" and key == "artist" else key
        flags.extend(["-metadata", f"{key}={value}"])
    action = options.get("cover", {}).get("action", "keep")
    cover_map = None
    if action != "remove" and capabilities(output)["cover"]:
        if cover_index is not None:
            cover_map = f"{cover_index}:v:0"
        elif action == "keep" and privacy == "keep" and info.get("cover_index") is not None:
            cover_map = f"{original_input}:{info['cover_index']}"
    if cover_map:
        stream = int(video_count)
        cover_codec = "copy" if cover_index is not None or info.get("cover_codec") in {"png", "mjpeg"} else "mjpeg"
        flags.extend(["-map", cover_map, f"-c:v:{stream}", cover_codec, f"-disposition:v:{stream}", "attached_pic"])
    return flags


def copy_compatible(info, output):
    video, audio = info.get("video_codec"), info.get("audio_codec")
    if output == "m4a":
        return audio in {"aac", "alac"}
    if output == "mp3":
        return audio == "mp3"
    if output in {"flac", "ogg", "opus", "wav", "aiff"}:
        return audio == {"flac": "flac", "ogg": "vorbis", "opus": "opus", "wav": "pcm_s16le", "aiff": "pcm_s16be"}[output]
    allowed = {
        "mp4": ({"h264", "hevc", "av1", "mpeg4"}, {"aac", "alac", "mp3", "ac3", "eac3", "opus"}),
        "mov": ({"h264", "hevc", "prores", "mpeg4", "mjpeg"}, {"aac", "alac", "pcm_s16le", "pcm_s24le", "mp3"}),
        "webm": ({"vp8", "vp9", "av1"}, {"vorbis", "opus"}),
        "mkv": ({"h264", "hevc", "vp8", "vp9", "av1", "mpeg4", "mjpeg", "mpeg2video"}, {"aac", "flac", "opus", "vorbis", "mp3", "ac3", "pcm_s16le"}),
        "avi": ({"mpeg4", "mjpeg", "h264", "msmpeg4v3"}, {"mp3", "pcm_s16le", "ac3"}),
    }.get(output)
    return bool(allowed and video in allowed[0] and (not audio or audio in allowed[1]))


def verify(path, info, options, output):
    from .media import image_operation, open_image, probe

    if output in IMAGE_EXIF | {"bmp", "ico"}:
        if settings.PRODUCTION:
            after = image_operation("metadata", path.parent, (path,))
        else:
            with open_image(path) as image:
                after = image_info(image)
    else:
        data = probe(path)
        streams = {stream["codec_type"] for stream in data["streams"]
                   if not stream.get("disposition", {}).get("attached_pic")}
        if (options.get("has_video") and "video" not in streams) or (options.get("has_audio") and "audio" not in streams):
            raise MediaError("L’extrait ne contient pas toutes les pistes prévues. Allongez la sélection ou essayez un autre format.")
        after = av_info(data)
    expected = selected_values(info, options, output)
    privacy = options.get("privacy", "keep")
    for field, edit in options.get("tags", {}).items():
        expected_value = expected.get(field) if edit["action"] == "set" else None
        if after["tags"].get(field) != expected_value:
            raise MediaError(f"Le champ « {FIELDS[field]} » n’a pas pu être vérifié. Choisissez un autre format ou modifiez ce champ.")
    action = options.get("cover", {}).get("action", "keep")
    if (action == "set" and not after["cover"]) or (action == "remove" and after["cover"]):
        raise MediaError("Impossible de vérifier le réglage de la pochette. Essayez un autre format.")
    before_personal = {item["id"] for item in info.get("personal", [])}
    after_personal = {item["id"] for item in after["personal"]}
    selected = before_personal if privacy == "personal" else before_personal & {"location"} if privacy == "location" else set()
    removed = [PERSONAL[field] for field in PERSONAL if field in selected - after_personal]
    if selected & after_personal:
        raise MediaError("Certains champs personnels sont encore présents dans le fichier produit. Essayez un autre format de sortie.")
    return {"tags": after["tags"], "cover": after["cover"], "removed": removed}
