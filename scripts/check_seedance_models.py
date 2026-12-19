"""Check Ark model activation without submitting a video task."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT.parents[1])]
from py import nodes  # noqa: E402


def main():
    models = [name.rsplit("-", 1)[0] for name in nodes.OMNI_MODEL_OPTIONS]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=models, action="append", help="Base model name. Defaults to all Omni models.")
    args = parser.parse_args()
    if nodes._resolve_api_provider(nodes._load_json_config()) != "ark":
        parser.error("Model activation details require the Ark provider.")
    failed = False
    with nodes._asset_client() as client:
        for model in args.model or models:
            try:
                result = client.request("GetModelActivation", {"FoundationModelName": model})
            except nodes.AssetAPIError as exc:
                metadata = exc.response.get("ResponseMetadata", {}) if isinstance(exc.response, dict) else {}
                code = metadata.get("Error", {}).get("Code", "UnknownError")
                sys.stderr.write(f"{model}: HTTP {exc.status_code} {code}\n")
                failed = True
                continue
            item = result.get("Item") or {}
            state = item.get("State", "Unknown")
            sys.stdout.write(f"{model}: {state}\n")
            if state not in ("Available", "Unavailable"):
                failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
