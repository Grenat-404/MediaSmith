"""Share MediaSmith's gettext messages with the live interface, never the media data."""
import json
import re
from functools import lru_cache
from gettext import GNUTranslations
from pathlib import Path

from django.conf import settings
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.password_validation import (
    MinimumLengthValidator, get_default_password_validators, password_validators_help_texts,
)
from django.http import JsonResponse
from django.middleware.locale import LocaleMiddleware
from django.utils import formats, translation
from django.utils.cache import patch_vary_headers
from django.utils.translation import gettext, ngettext


# Jobs keep their original diagnostics, independently of the worker's locale.
# Only these messages interpolate parameters. Never translate arbitrary JSON fields.
ERROR_TEMPLATES = (
    "Budget insuffisant. Augmentez la taille à au moins {limit} Mio ou raccourcissez l’extrait.",
    "Cette vidéo dure {duration}. La limite est de {limit}.",
    "La durée détectée ({duration}) dépasse la limite autorisée ({limit}).",
    "Un lot accepte au maximum {count} éléments.",
    "Sélectionnez une à {count} pistes de sous-titres.",
    "Le serveur du fichier a répondu avec le code HTTP {code}.",
    "Le format {format} ne prend pas en charge le champ « {field} ». Choisissez un autre format.",
    "Le format {format} ne peut pas contenir cette pochette. Choisissez MP3, FLAC, MP4 ou M4A.",
    "Renseignez le champ « {field} » (500 caractères au maximum).",
    "Le champ « {field} » n’a pas pu être vérifié. Choisissez un autre format ou modifiez ce champ.",
)


def translate_error(message):
    for template in ERROR_TEMPLATES:
        pattern = re.sub(r"\\\{(\w+)\\\}", r"(?P<\1>.+?)", re.escape(template))
        if match := re.fullmatch(pattern, message):
            values = match.groupdict()
            if "field" in values:
                values["field"] = gettext(values["field"])
            for name in ("duration", "limit"):
                if name in values:
                    values[name] = values[name].replace(",", formats.get_format("DECIMAL_SEPARATOR"))
            return gettext(template).format(**values)
    return gettext(message)


class StationLocaleMiddleware(LocaleMiddleware):
    def process_request(self, request):
        # The first visit is always French, regardless of Accept-Language.
        language = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME)
        translation.activate(language if language in dict(settings.LANGUAGES) else settings.LANGUAGE_CODE)
        request.LANGUAGE_CODE = translation.get_language()

    def process_response(self, request, response):
        if (isinstance(response, JsonResponse) and response.status_code >= 400
                and request.LANGUAGE_CODE != settings.LANGUAGE_CODE):
            data = json.loads(response.content)
            if isinstance(data, dict) and isinstance(data.get("error"), str):
                # The UI can switch back to French even after this response arrived.
                data["error_source"] = data["error"]
                data["error"] = translate_error(data["error"])
                response.content = json.dumps(data, ensure_ascii=False)
        patch_vary_headers(response, ("Cookie",))
        return super().process_response(request, response)


def _auth_messages(language):
    """Use the installed Django translations for built-in form labels and validators."""
    with translation.override(language):
        form = PasswordChangeForm(None)
        labels = [str(field.label) + form.label_suffix for field in form.fields.values()]
        return [
            *labels, *password_validators_help_texts(), str(form.fields["new_password2"].help_text),
            str(form.fields["old_password"].error_messages["required"]),
            str(form.error_messages["password_incorrect"]),
            str(form.error_messages["password_mismatch"]),
            gettext("This password is too common."),
            gettext("This password is entirely numeric."),
            *[
                gettext("The password is too similar to the %(verbose_name)s.") % {"verbose_name": gettext(field)}
                for field in ("username", "first name", "last name", "email address")
            ],
            *[
                ngettext("This password is too short. It must contain at least %d character.",
                         "This password is too short. It must contain at least %d characters.",
                         validator.min_length) % validator.min_length
                for validator in get_default_password_validators()
                if isinstance(validator, MinimumLengthValidator)
            ],
        ]


@lru_cache
def _catalog(language):
    path = Path(__file__).parent / "locale" / language / "LC_MESSAGES" / "django.mo"
    with path.open("rb") as stream:
        messages = GNUTranslations(stream)
    catalog = {key: value for key, value in messages._catalog.items() if key and isinstance(key, str)}
    catalog.update(zip(_auth_messages(settings.LANGUAGE_CODE), _auth_messages(language), strict=True))
    return catalog


def catalogs(request):
    return {"station_languages": settings.LANGUAGES, "station_i18n": {
        "catalogs": {code: _catalog(code) for code, _ in settings.LANGUAGES if code != settings.LANGUAGE_CODE},
        "default": settings.LANGUAGE_CODE,
        "cookie": settings.LANGUAGE_COOKIE_NAME,
        "age": settings.LANGUAGE_COOKIE_AGE,
        "secure": settings.LANGUAGE_COOKIE_SECURE,
        "errors": ERROR_TEMPLATES,
    }}
