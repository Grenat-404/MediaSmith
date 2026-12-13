"""Entrypoint for native Pillow decoding inside the engine sandbox."""

import importlib.util
import json
import sys
from pathlib import Path

# Load the trusted package without granting the guard access to its parent directory.
package_path = Path(__file__).parent
spec = importlib.util.spec_from_file_location(
    "mediasmith", package_path / "__init__.py", submodule_search_locations=[str(package_path)],
)
package = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = package
spec.loader.exec_module(package)

from mediasmith import media, metadata, previews
from mediasmith.errors import MediaError


def inspect_metadata(path):
    with media.open_image(path) as image:
        return metadata.image_info(image)


def main(action, paths, options):
    if action == "inspect":
        return media.inspect_image(*paths)
    if action == "convert":
        return media.write_image(*paths, options)
    if action == "cover":
        source, destination = paths
        return metadata.prepare_cover(source.read_bytes(), destination)
    if action == "comparison":
        return previews.comparison(*paths)
    if action == "metadata":
        return inspect_metadata(*paths)
    raise MediaError("Opération d’image indisponible.")


if __name__ == "__main__":
    try:
        result = {"result": main(sys.argv[1], tuple(map(Path, sys.argv[2:])), json.load(sys.stdin))}
    except MediaError as exc:
        result = {"error": str(exc)}
    json.dump(result, sys.stdout, ensure_ascii=True)
