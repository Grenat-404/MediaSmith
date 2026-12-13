"""Merge new station messages without discarding dynamic worker and UI labels."""
import argparse
import ast
import re
from pathlib import Path
from string import Formatter

ROOT = Path(__file__).resolve().parents[1] / "mediasmith"


def messages():
    for path in (ROOT / "templates").glob("*.html"):
        yield from re.findall(r"""{% translate ['"]([^'"]+)['"] %}""", path.read_text("utf-8"))
    for path in (ROOT / "static" / "mediasmith").glob("*.js"):
        script = path.read_text("utf-8")
        yield from re.findall(r'\bt\("([^"]+)"', script)
        for singular, plural in re.findall(r'\bplural\([^,]+,\s*"([^"]+)",\s*"([^"]+)"', script):
            yield singular
            yield plural
        # Include French literals passed indirectly to buttons, bindings or errors.
        for line in script.splitlines():
            if "console." not in line:
                for literal in re.findall(r'"([^"]+)"', line):
                    if re.search("[àâçèéêëîïôùûœÉ’]", literal):
                        yield literal
    for path in ROOT.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) in {"MediaError", "_"}
                    and node.args and isinstance(node.args[0], ast.Constant)):
                yield node.args[0].value
            if isinstance(node, ast.Assign) and any(getattr(target, "id", None) == "ERROR_TEMPLATES"
                                                     for target in node.targets):
                yield from ast.literal_eval(node.value)


def fields(text):
    return sorted(field for _, field, _, _ in Formatter().parse(text) if field)


def main():
    import polib  # Development only. Django reads the compiled file at runtime.

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", nargs="?", default="en")
    parser.add_argument("--check", action="store_true", help="Check the catalog and compiled file without writing")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z]{2}(?:_[A-Z]{2})?", args.language):
        parser.error("Use a language code such as en or de.")
    directory = ROOT / "locale"
    path = directory / args.language / "LC_MESSAGES" / "django.po"
    reference = polib.pofile(str(directory / "en/LC_MESSAGES/django.po"))
    catalog = polib.pofile(str(path), wrapwidth=106, check_for_duplicates=True) if path.exists() else polib.POFile()
    if not path.exists():
        catalog.metadata = {**reference.metadata, "Language": args.language}
    existing = {entry.msgid for entry in catalog}
    keys = set(messages()) | {entry.msgid for entry in reference}
    for key in sorted(keys - existing):
        catalog.append(polib.POEntry(msgid=key, flags=["python-brace-format"] if "{" in key else []))
    if not args.check:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(catalog), encoding="utf-8", newline="\n")
    missing = [entry.msgid for entry in catalog if not entry.translated() or fields(entry.msgid) != fields(entry.msgstr)]
    if missing:
        raise SystemExit("À traduire ou corriger dans le fichier PO\n" + "\n".join(missing))
    compiled = path.with_suffix(".mo")
    if args.check:
        if not compiled.exists() or compiled.read_bytes() != catalog.to_binary():
            raise SystemExit("Recompilez le catalogue avec ce script avant de le publier.")
    else:
        catalog.save_as_mofile(str(compiled))
    print(f"{args.language} · {len(catalog)} traductions vérifiées")


if __name__ == "__main__":
    main()
