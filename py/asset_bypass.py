"""Reconcile Seedance asset links before ComfyUI validates and caches the prompt."""

import logging
import re


_GENERATORS = {
    "ComfyUI-Seedance First-Frame-to-Video": re.compile(r"(?:image|reference_video|reference_audio)_asset_uri"),
    "ComfyUI-Seedance First-Last-Frame-to-Video": re.compile(r"(?:first|last)_image_asset_uri"),
    # model_asset_uri must never be dropped, even if an outfit is supplied locally.
    "ComfyUI-Seedance Asset Model-to-Video": re.compile(
        r"(?:outfit|extra_reference|reference_video|reference_audio)_asset_uri"
    ),
    "ComfyUI-Seedance Multimodal-to-Video": re.compile(r"image_asset_uri_[1-9]|(?:video|audio)_asset_uri_[1-3]"),
    "ComfyUI-Seedance 2.5 Omni-to-Video": re.compile(r"asset_(?:0[1-9]|[1-4][0-9]|50)"),
}
_UPLOADS = {
    "ComfyUI-Seedance Upload Asset",
    "ComfyUI-Seedance Upload Image Asset",
    "ComfyUI-Seedance Trusted Person Asset",
}
_GROUP = "ComfyUI-Seedance Create Asset Group"


def _source(node, name, links):
    for index, port in enumerate(node.get("inputs") or []):
        if port.get("name") != name or port.get("link") is None:
            continue
        link = links.get(port["link"])
        if link and link[2] == 0 and link[3] == node["id"] and link[4] == index:
            return str(link[1])
    return None


def _bypassed_ports(prompt, workflow):
    nodes = {str(n["id"]): n for n in workflow["nodes"]}
    links = {link[0]: link for link in workflow["links"]}
    for uid, target in prompt.items():
        kind = target.get("class_type")
        if kind not in _GENERATORS or nodes.get(uid, {}).get("type") != kind:
            continue
        for name, source in target["inputs"].items():
            if not _GENERATORS[kind].fullmatch(name):
                continue
            if not isinstance(source, list) or len(source) != 2 or source[1] != 0:
                continue
            group = str(source[0])
            if prompt.get(group, {}).get("class_type") != _GROUP or nodes.get(group, {}).get("type") != _GROUP:
                continue
            upload = nodes.get(_source(nodes[uid], name, links), {})
            if upload.get("mode") != 4 or upload.get("type") not in _UPLOADS:
                continue
            if _source(upload, "group_id", links) == group:
                yield uid, name


def bypassed_ports(request):
    # Bypass can replace the uploaded asset URI with its STRING group_id. Only
    # remove that exact path. Leave direct wiring and API-only prompts intact.
    try:
        prompt = request["prompt"]
        if not any(n.get("class_type") in _GENERATORS for n in prompt.values()):
            return []
        workflow = request["extra_data"]["extra_pnginfo"]["workflow"]
        return list(_bypassed_ports(prompt, workflow))
    except (KeyError, IndexError, TypeError, AttributeError):
        return []


def filter_bypassed_assets(request):
    for uid, name in bypassed_ports(request):
        del request["prompt"][uid]["inputs"][name]
        logging.info("[Seedance] Skipped bypassed asset input %s.%s", uid, name)
    return request


# Output slots whose STRING is a group ID even though it can connect to a URI.
_GROUP_OUTPUTS = {
    _GROUP: 0,
    "ComfyUI-Seedance Upload Asset": 1,
    "ComfyUI-Seedance Trusted Person Asset": 1,
    "ComfyUI-Seedance Get Asset": 1,
}


def _is_group(value, prompt):
    if isinstance(value, str):
        return value.strip().lower().startswith("group-")
    if isinstance(value, list) and len(value) == 2:
        kind = prompt.get(str(value[0]), {}).get("class_type")
        return kind in _GROUP_OUTPUTS and value[1] == _GROUP_OUTPUTS[kind]
    return False


def asset_errors(request, node_classes):
    prompt = request["prompt"]
    skipped = set(bypassed_ports(request))
    targets = request.get("partial_execution_targets")
    if targets is None:
        targets = [uid for uid, node in prompt.items()
                   if getattr(node_classes.get(node["class_type"]), "OUTPUT_NODE", False)]
    # Ignore unused uploads and branches outside the requested outputs.
    pending = list(targets)
    visited = set()
    errors = {}
    while pending:
        uid = pending.pop()
        if uid in visited or uid not in prompt:
            continue
        visited.add(uid)
        node = prompt[uid]
        kind = node["class_type"]
        inputs = node["inputs"]
        bad = []
        for name, value in inputs.items():
            if (uid, name) in skipped:
                continue
            if isinstance(value, list) and len(value) == 2:
                pending.append(str(value[0]))
            if kind in _GENERATORS and (_GENERATORS[kind].fullmatch(name) or name == "model_asset_uri"):
                if _is_group(value, prompt):
                    bad.append(name)
        if bad:
            errors[uid] = (sorted(bad), "接入了资产组 group_id。请连接上传资产节点的 asset_uri，或断开不使用的可选输入。")
        if kind in _UPLOADS and not str(inputs.get("source_url") or "").strip():
            media = str(inputs.get("asset_type", "Image")).lower()
            if media in ("image", "video", "audio") and inputs.get(media) is None:
                errors[uid] = ([media], "缺少上传素材。请连接对应素材或填写 source_url。")
    return errors
