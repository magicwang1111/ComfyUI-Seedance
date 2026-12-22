import io
import json
import os
import re
import tempfile
import urllib.parse
import wave
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path

import folder_paths
import av
import numpy
import PIL.Image
import torch

from .image_files import ImageFile, image_input_files, required_image_inputs

from .api import (
    ARK_MODEL_OPTIONS,
    AssetAPIError,
    AssetClient,
    LASAssetClient,
    Client,
    DEFAULT_ASSET_BASE_URL,
    DEFAULT_ASSET_GROUP_TYPE,
    DEFAULT_ASSET_POLL_INTERVAL,
    DEFAULT_ASSET_TIMEOUT,
    DEFAULT_ASSET_WAIT_TIMEOUT,
    DEFAULT_SPEECH_BASE_URL,
    DEFAULT_SPEECH_POLL_INTERVAL,
    DEFAULT_SPEECH_REQUEST_TIMEOUT,
    DEFAULT_SPEECH_WAIT_TIMEOUT,
    DEFAULT_OSS_SIGNED_URL_EXPIRES,
    DEFAULT_UPLOAD_TIMEOUT,
    DRAFT_FINAL_RESOLUTIONS,
    IMAGE_DATA_URL_MAX_SIZE_BYTES,
    MODEL_OPTIONS,
    LAS_MODEL_OPTIONS,
    NODE_DURATION_OPTIONS,
    OMNI_MODEL_OPTIONS,
    OUTPUT_FORMAT_OPTIONS,
    RATIO_OPTIONS,
    RESOLUTION_OPTIONS,
    SEEDANCE_25_DURATION_OPTIONS,
    SEEDANCE_25_MODEL,
    SEEDANCE_25_TASK_TYPE_OPTIONS,
    VideoAPIError,
    SpeechAPIError,
    SpeechClient,
    build_tts_payload,
    build_voice_clone_payload,
    build_audio_reference_payload,
    build_asset_image_reference_payload,
    build_draft_video_payload,
    build_first_frame_payload,
    build_generation_payload,
    build_seedance_25_omni_payload,
    build_image_reference_payload,
    build_last_frame_payload,
    build_video_reference_payload,
    asset_uri_from_id,
    estimate_ark_video_cost,
    extract_result_video_url,
    extract_task_id,
    extract_video_usage_tokens,
    file_to_data_url,
    submit_video_generation,
    upload_file_to_public_url,
    wait_for_video_completion,
    voice_status_name,
)

ROOT_DIR = Path(__file__).resolve().parents[1]
CONFIG_JSON_PATH = ROOT_DIR / "config.local.json"

NODE_PREFIX = "ComfyUI-Seedance"
NODE_CATEGORY = NODE_PREFIX
DEFAULT_FILENAME_PREFIX = "Seedance_%year%%month%%day%_%hour%%minute%%second%"
DEFAULT_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
DEFAULT_LAS_BASE_URL = "https://operator.las.cn-shanghai.volces.com/api/v1"
DEFAULT_POLL_INTERVAL = 15.0
DEFAULT_REQUEST_TIMEOUT = 60
DEFAULT_UPLOAD_TIMEOUT_SECONDS = DEFAULT_UPLOAD_TIMEOUT
DEFAULT_ASSET_PROJECT_NAME = "default"
DEFAULT_ASSET_GROUP_NAME = "virtual_person_group"
DEFAULT_ASSET_GROUP_PROJECT = "ailookora"
DEFAULT_ASSET_GROUP_DESCRIPTION = "AIGC virtual person references"
LANGUAGE_OPTIONS = {
    "cn": 0,
    "en": 1,
    "ja": 2,
    "es": 3,
    "id": 4,
    "pt": 5,
    "de": 6,
    "fr": 7,
    "ko": 8,
    "it": 9,
    "th": 10,
    "vi": 11,
    "ru": 12,
    "fil": 13,
    "ms": 14,
    "ar": 15,
    "mx": 16,
    "pt-br": 17,
    "pl": 19,
    "tr": 20,
    "sv": 21,
}
EXPLICIT_LANGUAGE_OPTIONS = ["auto", "zh-cn", "en", "ja", "es-mx", "id", "pt-br", "pt", "ko", "it", "de", "fr", "th", "vi", "ru", "fil", "ms", "ar", "pl", "tr", "sv"]
VOICE_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{6,254}[A-Za-z0-9]$")
VOICE_ID_RESERVED_PREFIXES = (
    "s_", "icl_", "mix_", "dit_", "bv", "wvae_", "moon_", "mercury_", "venus_", "earth_",
    "mars_", "jupiter_", "saturn_", "uranus_", "neptune_", "pluto_", "umm_",
)
VOICE_ID_RESERVED_SUFFIXES = ("_bigtts", "_bigtts_cc", "_tob", "_cs_tob", "_streaming")
ASSET_TYPE_OPTIONS = ["Image", "Video", "Audio"]
DEFAULT_ASSET_MODEL_PROMPT = (
    "图片1中的模特穿上图片2中的服装，保持图片1的人脸身份、发型和身材特征一致，"
    "服装款式、颜色、材质严格参考图片2。生成电商模特展示视频，人物自然站立/转身展示服装，"
    "背景简洁，画面干净。"
)
SEEDANCE_25_TOGGLE_OPTIONS = ["开启", "关闭"]
SEEDANCE_25_DYNAMIC_INPUT_PATTERN = re.compile(r"^(image|video|audio|asset)_(\d{2})$")
SEEDANCE_25_DYNAMIC_INPUT_LIMITS = {"image": 30, "video": 10, "audio": 10, "asset": 50}
SEEDANCE_ASSET_URI_PATTERN = re.compile(r"^asset://(asset-.+)$", re.IGNORECASE)


class Seedance25DynamicInputs(dict):
    def __contains__(self, key):
        return super().__contains__(key) or self._input_type(key) is not None

    def __getitem__(self, key):
        if super().__contains__(key):
            return super().__getitem__(key)
        input_type = self._input_type(key)
        if input_type is None:
            raise KeyError(key)
        return (input_type, {"lazy": True}) if input_type == "IMAGE" else (input_type,)

    @staticmethod
    def _input_type(key):
        match = SEEDANCE_25_DYNAMIC_INPUT_PATTERN.fullmatch(str(key))
        if not match:
            return None
        media_type, raw_index = match.groups()
        if not 1 <= int(raw_index) <= SEEDANCE_25_DYNAMIC_INPUT_LIMITS[media_type]:
            return None
        return {"image": "IMAGE", "video": "VIDEO", "audio": "AUDIO", "asset": "STRING"}[media_type]


def _load_json_config():
    if not CONFIG_JSON_PATH.exists():
        return {}

    try:
        with CONFIG_JSON_PATH.open("r", encoding="utf-8") as handle:
            config_data = json.load(handle)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{CONFIG_JSON_PATH.name} is not valid JSON: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"Failed to read {CONFIG_JSON_PATH.name}: {exc}") from exc

    if not isinstance(config_data, dict):
        raise ValueError(f"{CONFIG_JSON_PATH.name} must contain a top-level JSON object.")

    return config_data


def _json_value_present(config_data, key):
    if key not in config_data:
        return False

    value = config_data[key]
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def _load_env_value(*keys):
    for key in keys:
        value = os.getenv(key, "").strip()
        if value:
            return value
    return ""


def _parse_request_timeout(value):
    if isinstance(value, bool):
        raise ValueError("request_timeout must be an integer.")

    if isinstance(value, int):
        timeout = value
    else:
        try:
            timeout = int(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError("request_timeout must be an integer.") from exc

    if timeout < 5:
        raise ValueError("request_timeout must be greater than or equal to 5.")

    return timeout


def _parse_poll_interval(value):
    if isinstance(value, bool):
        raise ValueError("poll_interval must be a number.")

    if isinstance(value, (int, float)):
        interval = float(value)
    else:
        try:
            interval = float(str(value).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError("poll_interval must be a number.") from exc

    if interval <= 0:
        raise ValueError("poll_interval must be greater than 0.")

    return interval


def _normalize_base_url(value):
    normalized = str(value or "").strip().rstrip("/")
    return normalized or DEFAULT_BASE_URL


def _resolve_api_provider(config_data):
    provider = str(config_data.get("api_provider") or "ark").strip().lower()
    if provider not in {"ark", "las"}:
        raise ValueError("api_provider must be either 'ark' or 'las'.")
    return provider


def _resolve_las_api_key(config_data):
    for key in ("las_api_key", "LAS_DEFAULT_API_KEY"):
        if _json_value_present(config_data, key):
            return str(config_data[key]).strip()
    env_value = _load_env_value("LAS_API_KEY")
    if env_value:
        return env_value
    raise ValueError("A las_api_key is required when api_provider is 'las'.")


def _resolve_api_key(config_data):
    if _json_value_present(config_data, "api_key"):
        return str(config_data["api_key"]).strip()

    env_value = _load_env_value("ARK_API_KEY", "SEEDANCE_API_KEY")
    if env_value:
        return env_value

    raise ValueError("An api_key is required. Add api_key to config.local.json or set ARK_API_KEY or SEEDANCE_API_KEY.")


def _resolve_base_url(config_data):
    if _resolve_api_provider(config_data) == "las":
        region = str(config_data.get("las_region") or "cn-shanghai").strip().lower()
        if region != "cn-shanghai":
            raise ValueError("las_region must be 'cn-shanghai'.")
        if _json_value_present(config_data, "las_base_url"):
            return str(config_data["las_base_url"]).strip().rstrip("/")
        return DEFAULT_LAS_BASE_URL
    if _json_value_present(config_data, "base_url"):
        return _normalize_base_url(config_data["base_url"])

    env_value = _load_env_value("SEEDANCE_BASE_URL")
    if env_value:
        return _normalize_base_url(env_value)

    return DEFAULT_BASE_URL


def _resolve_poll_interval(config_data):
    if _json_value_present(config_data, "poll_interval"):
        return _parse_poll_interval(config_data["poll_interval"])

    env_value = _load_env_value("SEEDANCE_POLL_INTERVAL")
    if env_value:
        return _parse_poll_interval(env_value)

    return DEFAULT_POLL_INTERVAL


def _resolve_request_timeout(config_data):
    if _json_value_present(config_data, "request_timeout"):
        return _parse_request_timeout(config_data["request_timeout"])

    env_value = _load_env_value("SEEDANCE_REQUEST_TIMEOUT")
    if env_value:
        return _parse_request_timeout(env_value)

    return DEFAULT_REQUEST_TIMEOUT


def _resolve_speech_api_key(config_data):
    if _json_value_present(config_data, "speech_api_key"):
        return str(config_data["speech_api_key"]).strip()

    env_value = _load_env_value("SEEDANCE_SPEECH_API_KEY")
    if env_value:
        return env_value

    raise ValueError(
        "A speech_api_key is required for voice cloning and speech synthesis. "
        "Add speech_api_key to config.local.json or set SEEDANCE_SPEECH_API_KEY."
    )


def _resolve_speech_base_url(config_data):
    if _json_value_present(config_data, "speech_base_url"):
        return str(config_data["speech_base_url"]).strip().rstrip("/")
    return DEFAULT_SPEECH_BASE_URL


def _resolve_speech_request_timeout(config_data):
    if _json_value_present(config_data, "speech_request_timeout"):
        return _parse_request_timeout(config_data["speech_request_timeout"])
    return DEFAULT_SPEECH_REQUEST_TIMEOUT


def _resolve_speech_poll_interval(config_data):
    if _json_value_present(config_data, "speech_poll_interval"):
        return _parse_poll_interval(config_data["speech_poll_interval"])
    return DEFAULT_SPEECH_POLL_INTERVAL


def _resolve_speech_wait_timeout(config_data):
    if _json_value_present(config_data, "speech_wait_timeout"):
        return _parse_request_timeout(config_data["speech_wait_timeout"])
    return DEFAULT_SPEECH_WAIT_TIMEOUT


def _resolve_upload_timeout(config_data):
    if _json_value_present(config_data, "upload_timeout"):
        return _parse_request_timeout(config_data["upload_timeout"])

    env_value = _load_env_value("SEEDANCE_UPLOAD_TIMEOUT")
    if env_value:
        return _parse_request_timeout(env_value)

    return DEFAULT_UPLOAD_TIMEOUT_SECONDS


def _resolve_access_key_id(config_data):
    if _json_value_present(config_data, "access_key_id"):
        return str(config_data["access_key_id"]).strip()

    env_value = _load_env_value("ARK_ACCESS_KEY_ID", "VOLCENGINE_ACCESS_KEY_ID", "VOLC_ACCESS_KEY_ID")
    if env_value:
        return env_value

    raise ValueError(
        "An access_key_id is required for asset upload. "
        "Add access_key_id to config.local.json or set ARK_ACCESS_KEY_ID."
    )


def _resolve_secret_access_key(config_data):
    if _json_value_present(config_data, "secret_access_key"):
        return str(config_data["secret_access_key"]).strip()

    env_value = _load_env_value("ARK_SECRET_ACCESS_KEY", "VOLCENGINE_SECRET_ACCESS_KEY", "VOLC_SECRET_ACCESS_KEY")
    if env_value:
        return env_value

    raise ValueError(
        "A secret_access_key is required for asset upload. "
        "Add secret_access_key to config.local.json or set ARK_SECRET_ACCESS_KEY."
    )


def _resolve_asset_base_url(config_data):
    if _json_value_present(config_data, "asset_base_url"):
        return str(config_data["asset_base_url"]).strip().rstrip("/")

    env_value = _load_env_value("SEEDANCE_ASSET_BASE_URL", "ARK_ASSET_BASE_URL")
    if env_value:
        return env_value.rstrip("/")

    return DEFAULT_ASSET_BASE_URL


def _resolve_asset_poll_interval(config_data):
    if _json_value_present(config_data, "asset_poll_interval"):
        return _parse_poll_interval(config_data["asset_poll_interval"])

    env_value = _load_env_value("SEEDANCE_ASSET_POLL_INTERVAL", "ARK_ASSET_POLL_INTERVAL")
    if env_value:
        return _parse_poll_interval(env_value)

    return DEFAULT_ASSET_POLL_INTERVAL


def _resolve_asset_timeout(config_data):
    if _json_value_present(config_data, "asset_timeout"):
        return _parse_request_timeout(config_data["asset_timeout"])

    env_value = _load_env_value("SEEDANCE_ASSET_TIMEOUT", "ARK_ASSET_TIMEOUT")
    if env_value:
        return _parse_request_timeout(env_value)

    return DEFAULT_ASSET_TIMEOUT


def _resolve_asset_wait_timeout(config_data):
    if _json_value_present(config_data, "asset_wait_timeout"):
        return _parse_request_timeout(config_data["asset_wait_timeout"])

    env_value = _load_env_value("SEEDANCE_ASSET_WAIT_TIMEOUT", "ARK_ASSET_WAIT_TIMEOUT")
    if env_value:
        return _parse_request_timeout(env_value)

    return DEFAULT_ASSET_WAIT_TIMEOUT


def _resolve_asset_project_name(config_data):
    if _json_value_present(config_data, "asset_project_name"):
        return str(config_data["asset_project_name"]).strip()

    env_value = _load_env_value("SEEDANCE_ASSET_PROJECT_NAME", "ARK_PROJECT_NAME")
    if env_value:
        return env_value

    return DEFAULT_ASSET_PROJECT_NAME


def _create_runtime_client():
    config_data = _load_json_config()
    provider = _resolve_api_provider(config_data)
    return Client(
        _resolve_las_api_key(config_data) if provider == "las" else _resolve_api_key(config_data),
        timeout=_resolve_request_timeout(config_data),
        base_url=_resolve_base_url(config_data),
        poll_interval=_resolve_poll_interval(config_data),
    )


def _create_upload_timeout():
    config_data = _load_json_config()
    return _resolve_upload_timeout(config_data)


def _create_speech_client():
    config_data = _load_json_config()
    return SpeechClient(
        _resolve_speech_api_key(config_data),
        timeout=_resolve_speech_request_timeout(config_data),
        base_url=_resolve_speech_base_url(config_data),
        poll_interval=_resolve_speech_poll_interval(config_data),
        wait_timeout=_resolve_speech_wait_timeout(config_data),
    )


def _resolve_oss_endpoint(config_data):
    if _json_value_present(config_data, "oss_endpoint"):
        return str(config_data["oss_endpoint"]).strip()

    return _load_env_value("OSS_ENDPOINT")


def _resolve_oss_access_key_id(config_data):
    if _json_value_present(config_data, "oss_access_key_id"):
        return str(config_data["oss_access_key_id"]).strip()

    return _load_env_value("OSS_ACCESS_KEY_ID")


def _resolve_oss_access_key_secret(config_data):
    if _json_value_present(config_data, "oss_access_key_secret"):
        return str(config_data["oss_access_key_secret"]).strip()

    return _load_env_value("OSS_ACCESS_KEY_SECRET")


def _resolve_oss_bucket(config_data):
    if _json_value_present(config_data, "oss_bucket"):
        return str(config_data["oss_bucket"]).strip()

    return _load_env_value("OSS_BUCKET")


def _resolve_oss_prefix(config_data):
    if _json_value_present(config_data, "oss_prefix"):
        return str(config_data["oss_prefix"]).strip()

    return _load_env_value("OSS_PREFIX")


def _resolve_oss_signed_url_expires(config_data):
    if _json_value_present(config_data, "oss_signed_url_expires"):
        return _parse_request_timeout(config_data["oss_signed_url_expires"])

    env_value = _load_env_value("OSS_SIGNED_URL_EXPIRES")
    if env_value:
        return _parse_request_timeout(env_value)

    return DEFAULT_OSS_SIGNED_URL_EXPIRES


def _create_public_upload_config():
    config_data = _load_json_config()
    return {
        "oss_endpoint": _resolve_oss_endpoint(config_data),
        "oss_access_key_id": _resolve_oss_access_key_id(config_data),
        "oss_access_key_secret": _resolve_oss_access_key_secret(config_data),
        "oss_bucket": _resolve_oss_bucket(config_data),
        "oss_prefix": _resolve_oss_prefix(config_data),
        "oss_signed_url_expires": _resolve_oss_signed_url_expires(config_data),
    }


def _create_asset_client():
    config_data = _load_json_config()
    if _resolve_api_provider(config_data) == "las":
        return LASAssetClient(
            _resolve_las_api_key(config_data),
            base_url=_resolve_base_url(config_data),
            timeout=_resolve_asset_timeout(config_data),
            poll_interval=_resolve_asset_poll_interval(config_data),
            wait_timeout=_resolve_asset_wait_timeout(config_data),
        )
    return AssetClient(
        _resolve_access_key_id(config_data),
        _resolve_secret_access_key(config_data),
        base_url=_resolve_asset_base_url(config_data),
        timeout=_resolve_asset_timeout(config_data),
        poll_interval=_resolve_asset_poll_interval(config_data),
        wait_timeout=_resolve_asset_wait_timeout(config_data),
    )


def _create_asset_project_name():
    config_data = _load_json_config()
    return _resolve_asset_project_name(config_data)


@contextmanager
def _runtime_client():
    client = _create_runtime_client()
    try:
        yield client
    finally:
        client.close()


@contextmanager
def _asset_client():
    client = _create_asset_client()
    try:
        yield client
    finally:
        client.close()


@contextmanager
def _speech_client():
    client = _create_speech_client()
    try:
        yield client
    finally:
        client.close()


def _raise_with_api_guidance(exc):
    provider = _resolve_api_provider(_load_json_config())
    if provider == "ark" and exc.status_code == 404 and "[ModelNotOpen]" in exc.message:
        raise ValueError(
            f"{exc} Check model activation for the account that owns this API key. "
            "If you just activated it, allow a few minutes for the change to take effect."
        ) from exc

    if exc.status_code in {401, 403}:
        credential_name = "las_api_key" if provider == "las" else "api_key"
        raise ValueError(
            f"{exc} "
            f"Check {credential_name}, base_url, billing, and model availability."
        ) from exc

    if exc.status_code == 429:
        raise ValueError(f"{exc} Check billing/quota or request rate according to the API error above.") from exc

    raise ValueError(str(exc)) from exc


def _raise_with_asset_api_guidance(exc):
    provider = _resolve_api_provider(_load_json_config())
    if exc.status_code in {401, 403}:
        if provider == "las":
            raise ValueError(
                f"{exc} "
                "Check las_api_key, LAS asset permissions, and project_name."
            ) from exc
        raise ValueError(
            f"{exc} "
            "Check access_key_id, secret_access_key, ArkFullAccess permission, and project_name."
        ) from exc

    if exc.status_code == 429:
        raise ValueError(f"{exc} Check billing/quota or request rate according to the API error above.") from exc

    raise ValueError(str(exc)) from exc


def _saved_result(filename, subfolder, folder_type):
    return {
        "filename": filename,
        "subfolder": subfolder,
        "type": folder_type,
    }


def _build_local_media_view_url(filename, subfolder, folder_type):
    query = [
        f"type={urllib.parse.quote(str(folder_type), safe='')}",
        f"filename={urllib.parse.quote(str(filename), safe='')}",
    ]
    if subfolder:
        query.append(f"subfolder={urllib.parse.quote(str(subfolder), safe='')}")
    return "/api/view?" + "&".join(query)


def _archive_reference(source):
    try:
        from server import PromptServer
    except ImportError:
        return
    save = getattr(getattr(PromptServer, 'instance', None), 'account_manager_reference', None)
    if save is not None:
        save(source)


def _workflow_hook():
    """Account Manager's submit/collect hook, when the queue owner installed it.

    None keeps this plugin's original synchronous behaviour, which is what
    happens on a stock ComfyUI or with the feature switched off.
    """
    try:
        from server import PromptServer
    except ImportError:
        return None
    instance = getattr(PromptServer, "instance", None)
    return getattr(instance, "account_manager_seedance_workflow", None)


def _hook_call(hook, name, *args, **kwargs):
    """Ask the hook one question; None means it does not take this call.

    Only a hook that lacks the method is treated as "not managed". Exceptions
    raised inside the hook propagate: once Account Manager has started handling
    a call, falling back to the synchronous path could pay twice.
    """
    method = getattr(hook, name, None)
    if method is None:
        return None
    return method(*args, **kwargs)


def _print_video_cost(model, task_id, cost_summary):
    message = f"[{NODE_PREFIX}] succeeded {model} task_id={task_id} | {cost_summary}"
    try:
        print(message)
    except UnicodeEncodeError:
        # Windows GBK consoles cannot print the yuan sign after a paid call.
        print(message.encode("ascii", "backslashreplace").decode("ascii"))


def _video_result_ui(task_info, task_id, cost_summary):
    if task_info.get("draft"):
        cost_summary += f"\nDraft ID: {task_id}"
    return {"seedance_cost": [cost_summary]}


def _handed_result(handed):
    """Turn the hook's answer into this node's return value."""
    if handed.get("state") == "waiting":
        return {"ui": {}, "result": tuple(handed["outputs"])}
    context = handed.get("context") or {}
    model = context.get("model") or ""
    provider = context.get("provider") or "ark"
    task_id = handed["task_id"]
    task_info = handed.get("task_info") or {}
    cost_summary = _build_cost_summary(
        model, task_info, bool(context.get("has_video_input")), provider, resolution=context.get("resolution"),
    )
    _print_video_cost(model, task_id, cost_summary)
    return {
        "ui": _video_result_ui(task_info, task_id, cost_summary),
        "result": (handed["video_url"], task_id, ""),
    }


def _submit_and_wait(client, model_name, payload, provider):
    try:
        submission = submit_video_generation(client, model_name, payload, provider=provider)
    except VideoAPIError as exc:
        _raise_with_api_guidance(exc)

    task_id = extract_task_id(client, submission)

    try:
        task_info = wait_for_video_completion(client, task_id)
    except VideoAPIError as exc:
        _raise_with_api_guidance(exc)

    return task_id, task_info


def _payload_has_video_input(payload):
    content = payload.get("content") if isinstance(payload, dict) else None
    return isinstance(content, list) and any(
        isinstance(item, dict) and item.get("type") == "video_url" for item in content
    )


def _build_cost_summary(model_name, task_info, has_video_input, provider, resolution=None):
    total_tokens = extract_video_usage_tokens(task_info)
    if total_tokens is None:
        return "Token 用量：API 未返回｜预估费用：不可用"

    token_text = f"{total_tokens:,} tokens"
    if provider != "ark":
        return f"Token 用量：{token_text}｜预估费用：不可用（当前 {provider.upper()} 模式未配置单价）"

    if has_video_input is None:
        # The final task inherits the draft's original references, which a task ID alone cannot reveal.
        with_video = estimate_ark_video_cost(model_name, task_info, True, resolution)
        without_video = estimate_ark_video_cost(model_name, task_info, False, resolution)
        if with_video and without_video:
            return (f"Token 用量：{token_text}｜成片预估费用：样片含视频输入 ¥{with_video['estimated_cost_cny']:.4f}，"
                    f"不含视频输入 ¥{without_video['estimated_cost_cny']:.4f}")
        return f"Token 用量：{token_text}｜预估费用：不可用（未知模型单价）"

    estimate = estimate_ark_video_cost(model_name, task_info, has_video_input, resolution=resolution)
    if estimate is None:
        return f"Token 用量：{token_text}｜预估费用：不可用（未知模型单价）"

    input_label = "包含视频输入" if has_video_input else "不含视频输入"
    unit_rate = estimate["unit_rate_cny_per_million"]
    estimated_cost = estimate["estimated_cost_cny"]
    return (
        f"Token 用量：{token_text}｜预估费用：¥{estimated_cost:.4f}"
        f"（{unit_rate:g} 元/百万 tokens，{input_label}）"
    )


def _build_video_result(client, task_id, task_info, cost_summary):
    remote_video_url = extract_result_video_url(client, task_id, task_info)
    return {
        "ui": _video_result_ui(task_info, task_id, cost_summary),
        "result": (remote_video_url, task_id, ""),
    }


def _build_preview_result(video_url, filename_prefix, save_output):
    if isinstance(video_url, list):
        video_url = video_url[0] if video_url else ""

    video_url = str(video_url or "").strip()
    if not video_url:
        raise ValueError("video_url is required.")

    if not save_output:
        return {
            "ui": {"video_url": [video_url]},
            "result": ("",),
        }

    filename_prefix = str(filename_prefix or "").strip() or DEFAULT_FILENAME_PREFIX
    output_dir = folder_paths.get_output_directory()
    full_output_folder, filename, counter, subfolder, _ = folder_paths.get_save_image_path(filename_prefix, output_dir)
    hook = _workflow_hook()
    accounted = 0

    def on_chunk(size):
        nonlocal accounted
        if hook is not None:
            # Raises when the disk budget is exhausted, which fails the
            # download; the paid result stays in the cloud call ledger.
            _hook_call(hook, "before_download", size)
            _hook_call(hook, "downloaded", size)
            accounted += size

    # A signed URL may have no file extension. Inspect the QuickTime brand before reserving the final name.
    with tempfile.NamedTemporaryFile(dir=full_output_folder, suffix=".part", delete=False) as temp:
        partial_path = temp.name
    reserved = None
    try:
        with _runtime_client() as client:
            if hook is None:
                client.download_to_file(video_url, partial_path)
            else:
                client.download_to_file(video_url, partial_path, on_chunk=on_chunk)
        with open(partial_path, "rb") as source:
            quicktime = source.read(12)[4:] == b"ftypqt  "
        extension = "mov" if quicktime or urllib.parse.urlsplit(video_url).path.lower().endswith(".mov") else "mp4"
        while True:
            saved_name = f"{filename}_{counter:05}_.{extension}"
            file_path = os.path.join(full_output_folder, saved_name)
            try:
                Path(file_path).touch(exist_ok=False)
                reserved = file_path
                break
            except FileExistsError:
                counter += 1
        os.replace(partial_path, reserved)
    except BaseException:
        Path(partial_path).unlink(missing_ok=True)
        if reserved is not None:
            Path(reserved).unlink(missing_ok=True)
        if hook is not None and accounted:
            _hook_call(hook, "downloaded", -accounted)
        raise

    local_preview_url = _build_local_media_view_url(saved_name, subfolder, "output")
    return {
        "ui": {
            "images": [_saved_result(saved_name, subfolder, "output")],
            "video_url": [local_preview_url],
            "animated": (True,),
        },
        "result": (file_path,),
    }


def _build_generation_result(
    model,
    prompt,
    resolution,
    duration,
    ratio,
    generate_audio,
    watermark,
    content=None,
    prompt_required=True,
    output_format="mp4",
    draft=False,
):
    config_data = _load_json_config()
    provider = _resolve_api_provider(config_data)
    payload = build_generation_payload(
        model,
        prompt,
        resolution,
        duration,
        ratio,
        generate_audio=generate_audio,
        watermark=watermark,
        content=content,
        prompt_required=prompt_required,
        provider=provider,
        output_format=output_format,
        draft=draft,
    )
    return _run_video_payload(payload, provider)


def _run_video_payload(payload, provider):
    model = payload["model"]
    has_video_input = None if payload["content"][0]["type"] == "draft_task" else _payload_has_video_input(payload)
    with _runtime_client() as client:
        task_id, task_info = _submit_and_wait(client, model, payload, provider)
        cost_summary = _build_cost_summary(
            model,
            task_info,
            has_video_input,
            provider,
            resolution=payload.get("resolution"),
        )
        _print_video_cost(model, task_id, cost_summary)
        return _build_video_result(client, task_id, task_info, cost_summary)


def _common_generation_inputs(models=None, durations=NODE_DURATION_OPTIONS):
    if models is None:
        provider = _resolve_api_provider(_load_json_config())
        models = LAS_MODEL_OPTIONS if provider == "las" else MODEL_OPTIONS
    return {
        "model": (models, {"default": "doubao-seedance-2-0-fast-260128"}),
        "prompt": ("STRING", {"multiline": True, "default": ""}),
        "resolution": (RESOLUTION_OPTIONS, {"default": "720p"}),
        "duration": (durations, {"default": "5"}),
        "ratio": (RATIO_OPTIONS, {"default": "adaptive"}),
        "generate_audio": ("BOOLEAN", {"default": True}),
        "watermark": ("BOOLEAN", {"default": False}),
    }


def _multimodal_optional_inputs():
    inputs = {}

    for index in range(1, 10):
        inputs[f"image_{index}"] = ("IMAGE",)
        inputs[f"image_asset_uri_{index}"] = ("STRING", {"default": ""})

    for index in range(1, 4):
        inputs[f"video_{index}"] = ("VIDEO",)
        inputs[f"video_asset_uri_{index}"] = ("STRING", {"default": ""})
        inputs[f"audio_{index}"] = ("AUDIO",)
        inputs[f"audio_asset_uri_{index}"] = ("STRING", {"default": ""})

    return inputs


def _video_output_inputs():
    return {
        "output_format": (OUTPUT_FORMAT_OPTIONS, {"default": "mp4"}),
        "draft": ("BOOLEAN", {"default": False, "tooltip": "Seedance 2.5 only. Create a separately billed 480p preview."}),
    }


def _text_or_frame_inputs(**optional):
    if _resolve_api_provider(_load_json_config()) == "ark":
        required = _common_generation_inputs(ARK_MODEL_OPTIONS, SEEDANCE_25_DURATION_OPTIONS)
        optional.update(_video_output_inputs())
    else:
        required = _common_generation_inputs(LAS_MODEL_OPTIONS)
    return {"required": required, "optional": optional}


def _seedance_25_omni_inputs():
    return {
        "required": {
            "model": (OMNI_MODEL_OPTIONS, {"default": SEEDANCE_25_MODEL}),
            "omni_reference_task_type": (SEEDANCE_25_TASK_TYPE_OPTIONS, {"default": "auto"}),
            "prompt": ("STRING", {"multiline": True, "default": ""}),
            "resolution": (RESOLUTION_OPTIONS, {"default": "720p"}),
            "duration": (SEEDANCE_25_DURATION_OPTIONS, {"default": "-1"}),
            "ratio": (RATIO_OPTIONS, {"default": "adaptive"}),
            "generate_audio": (SEEDANCE_25_TOGGLE_OPTIONS, {"default": "开启"}),
            "watermark": ("BOOLEAN", {"default": False}),
        },
        "optional": Seedance25DynamicInputs(_video_output_inputs()),
    }


def _first_frame_inputs():
    return _text_or_frame_inputs(
        image=("IMAGE",),
        image_asset_uri=("STRING", {"default": ""}),
        reference_video=("VIDEO",),
        reference_video_asset_uri=("STRING", {"default": ""}),
        reference_audio=("AUDIO",),
        reference_audio_asset_uri=("STRING", {"default": ""}),
    )


def _first_last_frame_inputs():
    return _text_or_frame_inputs(
        first_image=("IMAGE",),
        first_image_asset_uri=("STRING", {"default": ""}),
        last_image=("IMAGE",),
        last_image_asset_uri=("STRING", {"default": ""}),
    )


def _asset_model_inputs():
    common_inputs = _common_generation_inputs()
    return {
        "required": {
            "model": common_inputs["model"],
            "model_asset_uri": ("STRING", {"default": "asset://asset-"}),
            "prompt": ("STRING", {"multiline": True, "default": DEFAULT_ASSET_MODEL_PROMPT}),
            "resolution": common_inputs["resolution"],
            "duration": common_inputs["duration"],
            "ratio": common_inputs["ratio"],
            "generate_audio": common_inputs["generate_audio"],
            "watermark": common_inputs["watermark"],
        },
        "optional": {
            "outfit_image": ("IMAGE",),
            "outfit_asset_uri": ("STRING", {"default": ""}),
            "extra_reference_asset_uri": ("STRING", {"default": ""}),
            "extra_reference_image": ("IMAGE",),
            "reference_video": ("VIDEO",),
            "reference_video_asset_uri": ("STRING", {"default": ""}),
            "reference_audio": ("AUDIO",),
            "reference_audio_asset_uri": ("STRING", {"default": ""}),
        },
    }


def _create_asset_group_inputs():
    return {
        "required": {
            "name": ("STRING", {"default": DEFAULT_ASSET_GROUP_NAME}),
            "description": ("STRING", {"default": DEFAULT_ASSET_GROUP_DESCRIPTION, "multiline": True}),
            "project_name": ("STRING", {"default": DEFAULT_ASSET_GROUP_PROJECT}),
            "group_type": ("STRING", {"default": DEFAULT_ASSET_GROUP_TYPE}),
        }
    }


def _upload_asset_inputs():
    return {
        "required": {
            "group_id": ("STRING", {"default": "group-"}),
            "asset_type": (ASSET_TYPE_OPTIONS, {"default": "Image"}),
            "source_url": ("STRING", {"default": ""}),
            "project_name": ("STRING", {"default": DEFAULT_ASSET_PROJECT_NAME}),
            "name": ("STRING", {"default": ""}),
            "wait_for_active": ("BOOLEAN", {"default": True}),
        },
        "optional": {
            "image": ("IMAGE",),
            "video": ("VIDEO",),
            "audio": ("AUDIO",),
        },
    }


def _upload_image_asset_inputs():
    return {
        "required": {
            "group_id": ("STRING", {"default": "group-"}),
            "source_url": ("STRING", {"default": ""}),
            "project_name": ("STRING", {"default": DEFAULT_ASSET_PROJECT_NAME}),
            "name": ("STRING", {"default": ""}),
            "wait_for_active": ("BOOLEAN", {"default": True}),
        },
        "optional": {
            "image": ("IMAGE",),
        },
    }


def _get_asset_inputs():
    return {
        "required": {
            "asset_id": ("STRING", {"default": "asset-"}),
            "project_name": ("STRING", {"default": DEFAULT_ASSET_PROJECT_NAME}),
        }
    }


def _trusted_person_asset_inputs():
    return {
        "required": {
            "group_id": ("STRING", {"default": "group-"}),
            "callback_url": ("STRING", {"default": ""}),
            "source_url": ("STRING", {"default": ""}),
            "project_name": ("STRING", {"default": DEFAULT_ASSET_PROJECT_NAME}),
            "name": ("STRING", {"default": ""}),
            "wait_for_active": ("BOOLEAN", {"default": True}),
        },
        "optional": {
            "image": ("IMAGE",),
        },
    }


def _tensor_to_pil_image(image):
    if image is None:
        raise ValueError("image is required.")

    if isinstance(image, Iterable) and not hasattr(image, "ndim"):
        image = next(iter(image), None)

    if image is None:
        raise ValueError("image is required.")

    if getattr(image, "ndim", None) == 4:
        image = image[0]

    pixels = numpy.clip(image.cpu().numpy() * 255.0, 0.0, 255.0).astype(numpy.uint8)
    return PIL.Image.fromarray(pixels)


def _upload_image_reference(image):
    if isinstance(image, ImageFile):
        with image.upload_path() as path:
            _archive_reference(path)
            return file_to_data_url(path, max_size_bytes=IMAGE_DATA_URL_MAX_SIZE_BYTES)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
        temp_path = handle.name

    try:
        pil_image = _tensor_to_pil_image(image)
        pil_image.save(temp_path, format="PNG")
        _archive_reference(temp_path)
        return file_to_data_url(temp_path, "image/png", max_size_bytes=IMAGE_DATA_URL_MAX_SIZE_BYTES)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def _upload_image_for_asset(image):
    if isinstance(image, ImageFile):
        with image.upload_path() as path:
            _archive_reference(path)
            return upload_file_to_public_url(
                path, timeout=_create_upload_timeout(), public_upload_config=_create_public_upload_config(),
            )
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
        temp_path = handle.name

    try:
        pil_image = _tensor_to_pil_image(image)
        pil_image.save(temp_path, format="PNG")
        _archive_reference(temp_path)
        return upload_file_to_public_url(
            temp_path,
            timeout=_create_upload_timeout(),
            public_upload_config=_create_public_upload_config(),
        )
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def _upload_video_file(video):
    if video is None:
        raise ValueError("video is required.")

    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as handle:
        temp_path = handle.name

    try:
        video.save_to(temp_path)
        _archive_reference(temp_path)
        return upload_file_to_public_url(
            temp_path,
            timeout=_create_upload_timeout(),
            public_upload_config=_create_public_upload_config(),
        )
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def _upload_video_reference(video):
    return _upload_video_file(video)


def _write_audio_waveform_wav(file_path, waveform, sample_rate):
    if hasattr(waveform, "detach"):
        waveform = waveform.detach()
    if hasattr(waveform, "cpu"):
        waveform = waveform.cpu()
    if hasattr(waveform, "numpy"):
        waveform = waveform.numpy()

    samples = numpy.asarray(waveform, dtype=numpy.float32)
    if samples.ndim == 3:
        if samples.shape[0] == 0:
            raise ValueError("audio waveform batch is empty.")
        samples = samples[0]
    if samples.ndim == 1:
        samples = samples[numpy.newaxis, :]
    if samples.ndim != 2 or samples.shape[0] == 0 or samples.shape[1] == 0:
        raise ValueError("audio waveform must contain channels and samples.")

    try:
        normalized_sample_rate = int(sample_rate)
    except (TypeError, ValueError) as exc:
        raise ValueError("audio sample_rate must be a positive integer.") from exc
    if normalized_sample_rate <= 0:
        raise ValueError("audio sample_rate must be a positive integer.")

    pcm_samples = numpy.rint(numpy.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(file_path), "wb") as wav_file:
        wav_file.setnchannels(pcm_samples.shape[0])
        wav_file.setsampwidth(2)
        wav_file.setframerate(normalized_sample_rate)
        wav_file.writeframes(pcm_samples.T.tobytes())


def _upload_audio_file(audio):
    if audio is None:
        raise ValueError("audio is required.")

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        temp_path = handle.name

    try:
        _write_audio_waveform_wav(temp_path, audio["waveform"], audio["sample_rate"])
        return upload_file_to_public_url(
            temp_path,
            timeout=_create_upload_timeout(),
            public_upload_config=_create_public_upload_config(),
        )
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def _upload_audio_reference(audio):
    return _upload_audio_file(audio)


def _validate_custom_speaker_id(value):
    custom_speaker_id = str(value or "").strip()
    if not VOICE_ID_PATTERN.fullmatch(custom_speaker_id):
        raise ValueError(
            "custom_speaker_id must be 8-256 characters, start with a letter, end with a letter or digit, "
            "and contain only letters, digits, hyphens, or underscores."
        )
    lowered = custom_speaker_id.lower()
    if re.match(r"^[a-z]{2}_", custom_speaker_id):
        raise ValueError("custom_speaker_id must not start with a reserved two-letter language prefix.")
    if lowered.startswith(VOICE_ID_RESERVED_PREFIXES) or lowered.endswith(VOICE_ID_RESERVED_SUFFIXES):
        raise ValueError("custom_speaker_id conflicts with a reserved official voice name.")
    return custom_speaker_id


def _validate_demo_text(value):
    demo_text = str(value or "").strip()
    if not 4 <= len(demo_text) <= 300:
        raise ValueError("demo_text must contain 4-300 characters.")
    return demo_text


def _audio_to_wav_bytes(audio):
    if audio is None:
        raise ValueError("audio is required.")
    waveform = audio["waveform"]
    if hasattr(waveform, "detach"):
        waveform = waveform.detach()
    if hasattr(waveform, "cpu"):
        waveform = waveform.cpu()
    if hasattr(waveform, "numpy"):
        waveform = waveform.numpy()
    samples = numpy.asarray(waveform, dtype=numpy.float32)
    if samples.ndim == 3:
        if samples.shape[0] == 0:
            raise ValueError("audio waveform batch is empty.")
        samples = samples[0]
    if samples.ndim == 1:
        samples = samples[numpy.newaxis, :]
    if samples.ndim != 2 or samples.shape[0] == 0 or samples.shape[1] == 0:
        raise ValueError("audio waveform must contain channels and samples.")
    # Voice Clone 2.0 works best with a single-track prompt. Average channels
    # only for training; other audio upload paths preserve their source layout.
    if samples.shape[0] > 1:
        samples = samples.mean(axis=0, keepdims=True)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as handle:
        temp_path = handle.name
    try:
        _write_audio_waveform_wav(temp_path, samples, audio["sample_rate"])
        return Path(temp_path).read_bytes()
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def _decode_audio_bytes(audio_bytes):
    if not audio_bytes:
        raise ValueError("Downloaded audio is empty.")
    with av.open(io.BytesIO(audio_bytes)) as audio_file:
        if not audio_file.streams.audio:
            raise ValueError("Downloaded media contains no audio stream.")
        stream = audio_file.streams.audio[0]
        sample_rate = int(stream.codec_context.sample_rate)
        channels = int(stream.channels)
        frames = []
        for frame in audio_file.decode(streams=stream.index):
            samples = torch.from_numpy(frame.to_ndarray())
            if samples.shape[0] != channels:
                samples = samples.view(-1, channels).t()
            if samples.dtype == torch.int16:
                samples = samples.float() / (2 ** 15)
            elif samples.dtype == torch.int32:
                samples = samples.float() / (2 ** 31)
            elif not samples.dtype.is_floating_point:
                raise ValueError(f"Unsupported decoded audio dtype: {samples.dtype}.")
            frames.append(samples.float())
        if not frames:
            raise ValueError("Downloaded media contains no decodable audio frames.")
    return {"waveform": torch.cat(frames, dim=1).unsqueeze(0), "sample_rate": sample_rate}


def _pcm16_audio(audio_bytes, sample_rate=24000):
    if not audio_bytes:
        raise ValueError("Speech synthesis returned empty PCM audio.")
    if len(audio_bytes) % 2:
        raise ValueError("Speech synthesis returned an odd number of PCM16 bytes.")
    samples = numpy.frombuffer(audio_bytes, dtype="<i2").astype(numpy.float32) / 32768.0
    waveform = torch.from_numpy(samples.copy()).reshape(1, 1, -1)
    return {"waveform": waveform, "sample_rate": int(sample_rate)}


def _json_result(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def _response_int(result, key, default=-1):
    try:
        return int(result.get(key, default))
    except (TypeError, ValueError):
        return default


def _download_demo_audio(client, result, required=False):
    demo_audio_url = ""
    speaker_status = result.get("speaker_status")
    if isinstance(speaker_status, list):
        model_candidates = [entry for entry in speaker_status if isinstance(entry, dict)]
        model_candidates.sort(key=lambda entry: int(entry.get("model_type") or 0) != 5)
        for entry in model_candidates:
            demo_audio_url = str(entry.get("demo_audio") or "").strip()
            if demo_audio_url:
                break
    if not demo_audio_url:
        demo_audio_url = str(result.get("demo_audio") or "").strip()
    if not demo_audio_url:
        if required:
            raise ValueError("Voice training succeeded but the response did not contain demo_audio.")
        return None
    return _decode_audio_bytes(client.download_audio(demo_audio_url))


def _speech_api_error_message(exc):
    if exc.status_code in {401, 403}:
        guidance = "Check speech_api_key and enable both Voice Clone 2.0 and the postpaid voice service in the same project."
        return f"{exc} {guidance}"
    return str(exc)


def _normalize_optional_string(value):
    return str(value or "").strip()


def _resolve_media_reference_url(local_value, asset_uri, local_input_name, asset_uri_name, upload_local, required=False):
    normalized_asset_uri = _normalize_optional_string(asset_uri)
    if local_value is not None and normalized_asset_uri:
        raise ValueError(f"{local_input_name} and {asset_uri_name} cannot both be provided.")

    if normalized_asset_uri:
        return normalized_asset_uri

    if local_value is not None:
        return upload_local(local_value)

    if required:
        raise ValueError(f"Either {local_input_name} or {asset_uri_name} is required.")

    return ""


def _build_first_frame_content(
    image=None,
    image_asset_uri="",
    reference_video=None,
    reference_video_asset_uri="",
    reference_audio=None,
    reference_audio_asset_uri="",
):
    first_frame_url = _resolve_media_reference_url(
        image,
        image_asset_uri,
        "image",
        "image_asset_uri",
        _upload_image_reference,
        required=True,
    )
    content = [build_first_frame_payload(first_frame_url)]

    reference_video_url = _resolve_media_reference_url(
        reference_video,
        reference_video_asset_uri,
        "reference_video",
        "reference_video_asset_uri",
        _upload_video_reference,
    )
    if reference_video_url:
        content.append(build_video_reference_payload(reference_video_url))

    reference_audio_url = _resolve_media_reference_url(
        reference_audio,
        reference_audio_asset_uri,
        "reference_audio",
        "reference_audio_asset_uri",
        _upload_audio_reference,
    )
    if reference_audio_url:
        content.append(build_audio_reference_payload(reference_audio_url))

    return content


def _build_first_last_frame_content(first_image=None, last_image=None, first_image_asset_uri="", last_image_asset_uri=""):
    first_frame_url = _resolve_media_reference_url(
        first_image,
        first_image_asset_uri,
        "first_image",
        "first_image_asset_uri",
        _upload_image_reference,
        required=True,
    )
    last_frame_url = _resolve_media_reference_url(
        last_image,
        last_image_asset_uri,
        "last_image",
        "last_image_asset_uri",
        _upload_image_reference,
        required=True,
    )
    return [
        build_first_frame_payload(first_frame_url),
        build_last_frame_payload(last_frame_url),
    ]


def _build_asset_model_content(
    model_asset_uri,
    outfit_image=None,
    outfit_asset_uri="",
    extra_reference_image=None,
    extra_reference_asset_uri="",
    reference_video=None,
    reference_video_asset_uri="",
    reference_audio=None,
    reference_audio_asset_uri="",
):
    outfit_url = _resolve_media_reference_url(
        outfit_image,
        outfit_asset_uri,
        "outfit_image",
        "outfit_asset_uri",
        _upload_image_reference,
        required=True,
    )
    content = [
        build_asset_image_reference_payload(model_asset_uri),
        build_image_reference_payload(outfit_url),
    ]

    extra_reference_asset_uri = _normalize_optional_string(extra_reference_asset_uri)
    if extra_reference_asset_uri:
        content.append(build_image_reference_payload(extra_reference_asset_uri))

    if extra_reference_image is not None:
        content.append(build_image_reference_payload(_upload_image_reference(extra_reference_image)))

    reference_video_url = _resolve_media_reference_url(
        reference_video,
        reference_video_asset_uri,
        "reference_video",
        "reference_video_asset_uri",
        _upload_video_reference,
    )
    if reference_video_url:
        content.append(build_video_reference_payload(reference_video_url))

    reference_audio_url = _resolve_media_reference_url(
        reference_audio,
        reference_audio_asset_uri,
        "reference_audio",
        "reference_audio_asset_uri",
        _upload_audio_reference,
    )
    if reference_audio_url:
        content.append(build_audio_reference_payload(reference_audio_url))

    return content


def _resolve_asset_source_url(asset_type, source_url, image=None, video=None, audio=None):
    source_url = str(source_url or "").strip()
    if source_url:
        if asset_type in ('Image', 'Video') and source_url.startswith(('https://', 'http://')):
            _archive_reference(source_url)
        return source_url

    normalized_type = str(asset_type or "Image").strip()
    provided_inputs = [
        ("image", image is not None),
        ("video", video is not None),
        ("audio", audio is not None),
    ]
    present_inputs = [name for name, is_present in provided_inputs if is_present]

    if normalized_type == "Image":
        if video is not None or audio is not None:
            raise ValueError("asset_type=Image only accepts the image input.")
        if image is None:
            raise ValueError("Either source_url or image is required for Image asset upload.")
        return _upload_image_for_asset(image)

    if normalized_type == "Video":
        if image is not None or audio is not None:
            raise ValueError("asset_type=Video only accepts the video input.")
        if video is None:
            raise ValueError("Either source_url or video is required for Video asset upload.")
        return _upload_video_file(video)

    if normalized_type == "Audio":
        if image is not None or video is not None:
            raise ValueError("asset_type=Audio only accepts the audio input.")
        if audio is None:
            raise ValueError("Either source_url or audio is required for Audio asset upload.")
        return _upload_audio_file(audio)

    if not present_inputs:
        raise ValueError("Either source_url or a matching local media input is required for asset upload.")
    raise ValueError(f"Unsupported asset_type: {normalized_type}")


def _create_asset_once(kind, project, create):
    hook = getattr(_workflow_hook(), "create_asset_once", None)
    return create() if hook is None else hook(kind, project, create)


def _build_asset_group_result(name, description, project_name, group_type):
    project_name = str(project_name or "").strip() or _create_asset_project_name()
    normalized_group_type = str(group_type or DEFAULT_ASSET_GROUP_TYPE).strip() or DEFAULT_ASSET_GROUP_TYPE

    with _asset_client() as client:
        def create():
            group = client.create_asset_group(
                name=name,
                description=description,
                group_type=normalized_group_type,
                project_name=project_name,
            )
            return {"Id": group.get("Id")}

        try:
            group_info = _create_asset_once("group", project_name, create)
        except AssetAPIError as exc:
            _raise_with_asset_api_guidance(exc)

    group_id = str(group_info.get("Id") or "").strip()
    if not group_id:
        raise ValueError("CreateAssetGroup succeeded but did not return Id.")

    return {"result": (group_id, project_name, normalized_group_type, str(name or "").strip())}


def _build_asset_upload_result(group_id, asset_type, source_url, project_name, name, wait_for_active, image=None, video=None, audio=None):
    project_name = str(project_name or "").strip() or _create_asset_project_name()
    normalized_asset_type = str(asset_type or "Image").strip() or "Image"
    with _asset_client() as client:
        def create():
            url = _resolve_asset_source_url(
                normalized_asset_type, source_url, image=image, video=video, audio=audio,
            )
            asset = client.create_asset(
                group_id=group_id,
                source_url=url,
                asset_type=normalized_asset_type,
                project_name=project_name,
                name=name,
            )
            if wait_for_active:
                return {"Id": asset.get("Id")}
            return {key: asset.get(key) for key in ("Id", "Status", "URL")}

        try:
            created_asset = _create_asset_once("upload", project_name, create)
            asset_id = str(created_asset.get("Id") or "").strip()
            if not asset_id:
                raise ValueError("CreateAsset succeeded but did not return Id.")

            if wait_for_active:
                asset_info = client.wait_for_asset_active(asset_id, project_name=project_name, newly_created=True)
                status = str(asset_info.get("Status") or "Active").strip()
                asset_url = str(asset_info.get("URL") or "").strip()
            else:
                status = str(created_asset.get("Status") or "Processing").strip()
                asset_url = str(created_asset.get("URL") or "").strip()
        except AssetAPIError as exc:
            _raise_with_asset_api_guidance(exc)

    return {"result": (asset_uri_from_id(asset_id), group_id, asset_id, normalized_asset_type, status, asset_url)}


def _build_get_asset_result(asset_id, project_name):
    project_name = str(project_name or "").strip() or _create_asset_project_name()

    with _asset_client() as client:
        try:
            asset_info = client.get_asset(asset_id, project_name=project_name)
        except AssetAPIError as exc:
            _raise_with_asset_api_guidance(exc)

    normalized_asset_id = str(asset_info.get("Id") or asset_id or "").strip()
    if not normalized_asset_id:
        raise ValueError("GetAsset did not return Id.")

    return {
        "result": (
            asset_uri_from_id(normalized_asset_id),
            str(asset_info.get("GroupId") or "").strip(),
            str(asset_info.get("AssetType") or "").strip(),
            str(asset_info.get("Status") or "").strip(),
            str(asset_info.get("URL") or "").strip(),
            str(asset_info.get("Name") or "").strip(),
        )
    }


def _collect_reference_content(images, image_asset_uris, videos, video_asset_uris, audios, audio_asset_uris):
    content = []
    image_count = 0
    video_count = 0

    for index, (image, image_asset_uri) in enumerate(zip(images, image_asset_uris, strict=False), start=1):
        reference_url = _resolve_media_reference_url(
            image,
            image_asset_uri,
            f"image_{index}",
            f"image_asset_uri_{index}",
            _upload_image_reference,
        )
        if reference_url:
            image_count += 1
            content.append(build_image_reference_payload(reference_url))

    for index, (video, video_asset_uri) in enumerate(zip(videos, video_asset_uris, strict=False), start=1):
        reference_url = _resolve_media_reference_url(
            video,
            video_asset_uri,
            f"video_{index}",
            f"video_asset_uri_{index}",
            _upload_video_reference,
        )
        if reference_url:
            video_count += 1
            content.append(build_video_reference_payload(reference_url))

    has_audio_input = any(audio is not None for audio in audios) or any(
        str(audio_asset_uri or "").strip() for audio_asset_uri in audio_asset_uris
    )
    if has_audio_input and not image_count and not video_count:
        raise ValueError("At least one image or video reference is required when audio references are provided.")

    audio_count = 0
    for index, (audio, audio_asset_uri) in enumerate(zip(audios, audio_asset_uris, strict=False), start=1):
        reference_url = _resolve_media_reference_url(
            audio,
            audio_asset_uri,
            f"audio_{index}",
            f"audio_asset_uri_{index}",
            _upload_audio_reference,
        )
        if reference_url:
            audio_count += 1
            content.append(build_audio_reference_payload(reference_url))

    if not content:
        raise ValueError("At least one image, video, or audio reference is required.")

    return content


def _collect_seedance_25_reference_content(dynamic_inputs):
    grouped = {"image": [], "video": [], "audio": [], "asset": []}
    for name, value in dynamic_inputs.items():
        match = SEEDANCE_25_DYNAMIC_INPUT_PATTERN.fullmatch(str(name))
        if match is None or value is None:
            continue
        media_type, raw_index = match.groups()
        index = int(raw_index)
        limit = SEEDANCE_25_DYNAMIC_INPUT_LIMITS[media_type]
        if index > limit:
            raise ValueError(f"Seedance Omni supports at most {limit} {media_type} references.")
        grouped[media_type].append((index, value))

    content = []
    builders = {
        "image": (_upload_image_reference, build_image_reference_payload),
        "video": (_upload_video_reference, build_video_reference_payload),
        "audio": (_upload_audio_reference, build_audio_reference_payload),
    }
    for media_type in ("image", "video", "audio"):
        upload, build = builders[media_type]
        for _index, value in sorted(grouped[media_type], key=lambda item: item[0]):
            content.append(build(upload(value)))

    asset_inputs = sorted(grouped["asset"], key=lambda item: item[0])
    if asset_inputs:
        project_name = _create_asset_project_name()
        with _asset_client() as client:
            for _index, asset_uri in asset_inputs:
                normalized_uri = str(asset_uri or "").strip()
                match = SEEDANCE_ASSET_URI_PATTERN.fullmatch(normalized_uri)
                if match is None:
                    raise ValueError("Seedance Omni asset inputs must use asset://asset-... format.")
                try:
                    asset_info = client.get_asset(match.group(1), project_name=project_name)
                except AssetAPIError as exc:
                    _raise_with_asset_api_guidance(exc)
                asset_type = str(asset_info.get("AssetType") or "").strip().lower()
                builder = {
                    "image": build_image_reference_payload,
                    "video": build_video_reference_payload,
                    "audio": build_audio_reference_payload,
                }.get(asset_type)
                if builder is None:
                    raise ValueError(
                        f"Seedance Omni asset {normalized_uri} has unsupported AssetType: "
                        f"{asset_info.get('AssetType') or 'missing'}."
                    )
                url = str(asset_info.get('URL') or '').strip()
                if asset_type in ('image', 'video') and url.startswith(('https://', 'http://')):
                    _archive_reference(url)
                content.append(builder(normalized_uri))

    if not content:
        raise ValueError("Seedance Omni requires at least one image, video, or audio reference.")
    return content


def _seedance_25_toggle_enabled(value, field_name):
    normalized = str(value).strip()
    if normalized not in {"开启", "关闭"}:
        raise ValueError(f"{field_name} must be 开启 or 关闭.")
    return normalized == "开启"


def _image_inputs(schema):
    for name, value in list(schema["optional"].items()):
        if value[0] == "IMAGE":
            schema["optional"][name] = ("IMAGE", {"lazy": True})
    schema["hidden"] = {"dynprompt": "DYNPROMPT", "unique_id": "UNIQUE_ID"}
    return schema


def _resolve_image_input(image, dynprompt, unique_id, name):
    if image is not None or dynprompt is None:
        return image
    files = image_input_files(dynprompt, unique_id, name)
    if files is not None:
        # Existing Seedance IMAGE inputs select the first image of a batch.
        return files[0]
    if name in dynprompt.get_node(unique_id)["inputs"]:
        raise ValueError("Reference image changed before upload; run the workflow again.")
    return None


class _ImageInputNode:
    def check_lazy_status(self, dynprompt=None, unique_id=None, **kwargs):
        if str(kwargs.get("source_url") or "").strip():
            return []
        optional = self.INPUT_TYPES()["optional"]
        images = {name: value for name, value in kwargs.items()
                  if name in optional and optional[name][0] == "IMAGE"}
        return required_image_inputs(dynprompt, unique_id, images)


class SeedanceTextNode:
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("url", "video_id", "file_path")
    FUNCTION = "generate"
    OUTPUT_NODE = True
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return _text_or_frame_inputs()

    def generate(self, model, prompt, resolution, duration, ratio, generate_audio, watermark, output_format="mp4", draft=False):
        return _build_generation_result(
            model,
            prompt,
            resolution,
            duration,
            ratio,
            generate_audio,
            watermark,
            output_format=output_format,
            draft=draft,
        )


class SeedanceCreateAssetGroupNode:
    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("group_id", "project_name", "group_type", "name")
    FUNCTION = "create"
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return _create_asset_group_inputs()

    def create(
        self,
        name=DEFAULT_ASSET_GROUP_NAME,
        description=DEFAULT_ASSET_GROUP_DESCRIPTION,
        project_name=DEFAULT_ASSET_GROUP_PROJECT,
        group_type=DEFAULT_ASSET_GROUP_TYPE,
    ):
        return _build_asset_group_result(
            name=name,
            description=description,
            project_name=project_name,
            group_type=group_type,
        )


class SeedanceUploadAssetNode(_ImageInputNode):
    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("asset_uri", "group_id", "asset_id", "asset_type", "status", "asset_url")
    FUNCTION = "upload"
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return _image_inputs(_upload_asset_inputs())

    def upload(
        self,
        group_id,
        asset_type,
        source_url="",
        project_name=DEFAULT_ASSET_PROJECT_NAME,
        name="",
        wait_for_active=True,
        image=None,
        video=None,
        audio=None,
        dynprompt=None,
        unique_id=None,
    ):
        if not str(source_url or "").strip():
            image = _resolve_image_input(image, dynprompt, unique_id, "image")
        return _build_asset_upload_result(
            group_id=group_id,
            asset_type=asset_type,
            source_url=source_url,
            project_name=project_name,
            name=name,
            wait_for_active=wait_for_active,
            image=image,
            video=video,
            audio=audio,
        )


class SeedanceUploadImageAssetNode(_ImageInputNode):
    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("asset_uri", "asset_id", "status", "asset_url")
    FUNCTION = "upload"
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return _image_inputs(_upload_image_asset_inputs())

    def upload(self, group_id, source_url="", project_name=DEFAULT_ASSET_PROJECT_NAME, name="", wait_for_active=True, image=None, dynprompt=None, unique_id=None):
        if not str(source_url or "").strip():
            image = _resolve_image_input(image, dynprompt, unique_id, "image")
        result = _build_asset_upload_result(
            group_id=group_id,
            asset_type="Image",
            source_url=source_url,
            project_name=project_name,
            name=name,
            wait_for_active=wait_for_active,
            image=image,
        )
        asset_uri, _group_id, asset_id, _asset_type, status, asset_url = result["result"]
        return {"result": (asset_uri, asset_id, status, asset_url)}


class SeedanceGetAssetNode:
    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("asset_uri", "group_id", "asset_type", "status", "asset_url", "name")
    FUNCTION = "get"
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return _get_asset_inputs()

    def get(self, asset_id, project_name=DEFAULT_ASSET_PROJECT_NAME):
        return _build_get_asset_result(asset_id=asset_id, project_name=project_name)


class SeedanceFirstFrameNode(_ImageInputNode):
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("url", "video_id", "file_path")
    FUNCTION = "generate"
    OUTPUT_NODE = True
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return _image_inputs(_first_frame_inputs())

    def generate(
        self,
        model,
        prompt,
        resolution,
        duration,
        ratio,
        generate_audio,
        watermark,
        image=None,
        image_asset_uri="",
        reference_video=None,
        reference_video_asset_uri="",
        reference_audio=None,
        reference_audio_asset_uri="",
        dynprompt=None,
        unique_id=None,
        output_format="mp4",
        draft=False,
    ):
        if model in OMNI_MODEL_OPTIONS and (
            reference_video is not None or reference_audio is not None
            or _normalize_optional_string(reference_video_asset_uri) or _normalize_optional_string(reference_audio_asset_uri)
        ):
            raise ValueError("Seedance 2.5/2.6 first frames cannot mix with video or audio references. Use Omni-to-Video.")
        image = _resolve_image_input(image, dynprompt, unique_id, "image")
        return _build_generation_result(
            model,
            prompt,
            resolution,
            duration,
            ratio,
            generate_audio,
            watermark,
            content=_build_first_frame_content(
                image=image,
                image_asset_uri=image_asset_uri,
                reference_video=reference_video,
                reference_video_asset_uri=reference_video_asset_uri,
                reference_audio=reference_audio,
                reference_audio_asset_uri=reference_audio_asset_uri,
            ),
            prompt_required=False,
            output_format=output_format,
            draft=draft,
        )


class SeedanceFirstLastFrameNode(_ImageInputNode):
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("url", "video_id", "file_path")
    FUNCTION = "generate"
    OUTPUT_NODE = True
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return _image_inputs(_first_last_frame_inputs())

    def generate(
        self,
        model,
        prompt,
        resolution,
        duration,
        ratio,
        generate_audio,
        watermark,
        first_image=None,
        first_image_asset_uri="",
        last_image=None,
        last_image_asset_uri="",
        dynprompt=None,
        unique_id=None,
        output_format="mp4",
        draft=False,
    ):
        first_image = _resolve_image_input(first_image, dynprompt, unique_id, "first_image")
        last_image = _resolve_image_input(last_image, dynprompt, unique_id, "last_image")
        return _build_generation_result(
            model,
            prompt,
            resolution,
            duration,
            ratio,
            generate_audio,
            watermark,
            content=_build_first_last_frame_content(
                first_image=first_image,
                last_image=last_image,
                first_image_asset_uri=first_image_asset_uri,
                last_image_asset_uri=last_image_asset_uri,
            ),
            prompt_required=False,
            output_format=output_format,
            draft=draft,
        )


class SeedanceAssetModelNode(_ImageInputNode):
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("url", "video_id", "file_path")
    FUNCTION = "generate"
    OUTPUT_NODE = True
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return _image_inputs(_asset_model_inputs())

    def generate(
        self,
        model,
        model_asset_uri,
        prompt,
        resolution,
        duration,
        ratio,
        generate_audio,
        watermark,
        outfit_image=None,
        outfit_asset_uri="",
        extra_reference_asset_uri="",
        extra_reference_image=None,
        reference_video=None,
        reference_video_asset_uri="",
        reference_audio=None,
        reference_audio_asset_uri="",
        dynprompt=None,
        unique_id=None,
    ):
        outfit_image = _resolve_image_input(outfit_image, dynprompt, unique_id, "outfit_image")
        extra_reference_image = _resolve_image_input(extra_reference_image, dynprompt, unique_id, "extra_reference_image")
        return _build_generation_result(
            model,
            prompt,
            resolution,
            duration,
            ratio,
            generate_audio,
            watermark,
            content=_build_asset_model_content(
                model_asset_uri,
                outfit_image=outfit_image,
                outfit_asset_uri=outfit_asset_uri,
                extra_reference_image=extra_reference_image,
                extra_reference_asset_uri=extra_reference_asset_uri,
                reference_video=reference_video,
                reference_video_asset_uri=reference_video_asset_uri,
                reference_audio=reference_audio,
                reference_audio_asset_uri=reference_audio_asset_uri,
            ),
            prompt_required=True,
        )


class SeedanceMultimodalNode(_ImageInputNode):
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("url", "video_id", "file_path")
    FUNCTION = "generate"
    OUTPUT_NODE = True
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return _image_inputs({
            "required": _common_generation_inputs(),
            "optional": _multimodal_optional_inputs(),
        })

    def generate(
        self,
        model,
        prompt,
        resolution,
        duration,
        ratio,
        generate_audio,
        watermark,
        image_1=None,
        image_asset_uri_1="",
        image_2=None,
        image_asset_uri_2="",
        image_3=None,
        image_asset_uri_3="",
        image_4=None,
        image_asset_uri_4="",
        image_5=None,
        image_asset_uri_5="",
        image_6=None,
        image_asset_uri_6="",
        image_7=None,
        image_asset_uri_7="",
        image_8=None,
        image_asset_uri_8="",
        image_9=None,
        image_asset_uri_9="",
        video_1=None,
        video_asset_uri_1="",
        video_2=None,
        video_asset_uri_2="",
        video_3=None,
        video_asset_uri_3="",
        audio_1=None,
        audio_asset_uri_1="",
        audio_2=None,
        audio_asset_uri_2="",
        audio_3=None,
        audio_asset_uri_3="",
        dynprompt=None,
        unique_id=None,
    ):
        content = _collect_reference_content(
            [_resolve_image_input(image, dynprompt, unique_id, f"image_{index}")
             for index, image in enumerate(
                 [image_1, image_2, image_3, image_4, image_5, image_6, image_7, image_8, image_9], 1)],
            [
                image_asset_uri_1,
                image_asset_uri_2,
                image_asset_uri_3,
                image_asset_uri_4,
                image_asset_uri_5,
                image_asset_uri_6,
                image_asset_uri_7,
                image_asset_uri_8,
                image_asset_uri_9,
            ],
            [video_1, video_2, video_3],
            [video_asset_uri_1, video_asset_uri_2, video_asset_uri_3],
            [audio_1, audio_2, audio_3],
            [audio_asset_uri_1, audio_asset_uri_2, audio_asset_uri_3],
        )
        return _build_generation_result(
            model,
            prompt,
            resolution,
            duration,
            ratio,
            generate_audio,
            watermark,
            content=content,
            prompt_required=False,
        )


class Seedance25OmniNode(_ImageInputNode):
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("url", "video_id", "file_path")
    FUNCTION = "generate"
    OUTPUT_NODE = True
    CATEGORY = NODE_CATEGORY
    SEARCH_ALIASES = ["Seedance 2.6", "Seedance 2.5", "Seedance 2.5 Flash", "全模态参考", "视频编辑", "视频延长"]
    DESCRIPTION = "Seedance 2.5, 2.5 Flash and 2.6 reference generation, editing and extension on Ark."

    @classmethod
    def INPUT_TYPES(cls):
        return _image_inputs(_seedance_25_omni_inputs())

    def generate(
        self,
        model,
        omni_reference_task_type,
        prompt,
        resolution,
        duration,
        ratio,
        generate_audio,
        watermark,
        dynprompt=None,
        unique_id=None,
        output_format="mp4",
        draft=False,
        **dynamic_inputs,
    ):
        config_data = _load_json_config()
        provider = _resolve_api_provider(config_data)
        if provider != "ark":
            raise ValueError("Seedance Omni is only supported when api_provider='ark'.")

        # Account Manager may own this call: answer before reading or
        # uploading any reference, so a resumed prompt never repeats them.
        hook = _workflow_hook()
        if hook is not None:
            replayed = _hook_call(hook, "replay")
            if replayed is not None:
                return _handed_result(replayed)

        for name, value in list(dynamic_inputs.items()):
            if Seedance25DynamicInputs._input_type(name) == "IMAGE":
                dynamic_inputs[name] = _resolve_image_input(value, dynprompt, unique_id, name)
        content = _collect_seedance_25_reference_content(dynamic_inputs)
        payload = build_seedance_25_omni_payload(
            model,
            prompt,
            omni_reference_task_type,
            resolution,
            duration,
            ratio,
            _seedance_25_toggle_enabled(generate_audio, "generate_audio"),
            bool(watermark),
            content,
            output_format=output_format,
            draft=draft,
        )
        if hook is not None:
            handed = _hook_call(hook, "submit", model, payload, provider, context={
                "model": model,
                "provider": provider,
                "has_video_input": _payload_has_video_input(payload),
                "resolution": payload["resolution"],
            })
            if handed is not None:
                return _handed_result(handed)
        return _run_video_payload(payload, provider)


class SeedanceDraftToVideoNode:
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("url", "video_id", "file_path")
    FUNCTION = "generate"
    OUTPUT_NODE = True
    CATEGORY = NODE_CATEGORY
    DESCRIPTION = "Create a separately billed 1080p or 4K video from an approved Seedance 2.5 draft ID."

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "draft_task_id": ("STRING", {"default": "", "tooltip": "Paste the video_id of a successful Seedance 2.5 draft."}),
            "resolution": (DRAFT_FINAL_RESOLUTIONS, {"default": "1080p"}),
            "output_format": (OUTPUT_FORMAT_OPTIONS, {"default": "mp4"}),
            "watermark": ("BOOLEAN", {"default": False}),
        }}

    def generate(self, draft_task_id, resolution, output_format="mp4", watermark=False):
        provider = _resolve_api_provider(_load_json_config())
        if provider != "ark":
            raise ValueError("Draft-to-Video requires api_provider='ark'.")
        payload = build_draft_video_payload(draft_task_id, resolution, output_format, watermark)
        return _run_video_payload(payload, provider)


class SeedanceTrustedPersonAssetNode(_ImageInputNode):
    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("asset_uri", "group_id", "asset_id", "status", "asset_url")
    FUNCTION = "upload"
    CATEGORY = NODE_CATEGORY
    DESCRIPTION = (
        "Create a real-person validation session from the node UI, then upload an image "
        "to the verified Ark Asset Group."
    )

    @classmethod
    def INPUT_TYPES(cls):
        return _image_inputs(_trusted_person_asset_inputs())

    def upload(
        self,
        group_id,
        callback_url="",
        source_url="",
        project_name=DEFAULT_ASSET_PROJECT_NAME,
        name="",
        wait_for_active=True,
        image=None,
        dynprompt=None,
        unique_id=None,
    ):
        if not str(source_url or "").strip():
            image = _resolve_image_input(image, dynprompt, unique_id, "image")
        if _resolve_api_provider(_load_json_config()) == "las":
            raise ValueError(
                "Trusted Person Asset is not supported with api_provider='las'. "
                "Complete LAS real-person authorization in the console and use the resulting asset outside this node."
            )
        normalized_group_id = str(group_id or "").strip()
        if not normalized_group_id.startswith("group-") or normalized_group_id == "group-":
            raise ValueError("Complete real-person validation or provide a valid group_id before uploading.")

        upload_result = _build_asset_upload_result(
            group_id=normalized_group_id,
            asset_type="Image",
            source_url=source_url,
            project_name=project_name,
            name=name,
            wait_for_active=wait_for_active,
            image=image,
        )
        asset_uri, _group_id, asset_id, _asset_type, status, asset_url = upload_result["result"]
        return {"result": (asset_uri, normalized_group_id, asset_id, status, asset_url)}


class VoiceCloneV3TrainNode:
    RETURN_TYPES = ("STRING", "STRING", "INT", "AUDIO", "STRING")
    RETURN_NAMES = ("custom_speaker_id", "status", "available_training_times", "demo_audio", "result_json")
    FUNCTION = "train"
    CATEGORY = NODE_CATEGORY
    DESCRIPTION = "Train and audition a V3 postpaid custom voice without activating the 138 CNY formal TTS slot."

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "audio": ("AUDIO",),
                "custom_speaker_id": ("STRING", {"default": ""}),
                "language": (list(LANGUAGE_OPTIONS), {"default": "cn"}),
                "demo_text": ("STRING", {"multiline": True, "default": ""}),
                "enable_audio_denoise": ("BOOLEAN", {"default": False}),
                "disable_volume_normalization": ("BOOLEAN", {"default": False}),
            },
            "optional": {
                "reference_text": ("STRING", {"multiline": True, "default": ""}),
            },
        }

    def train(
        self,
        audio,
        custom_speaker_id,
        language,
        demo_text,
        enable_audio_denoise=False,
        disable_volume_normalization=False,
        reference_text="",
    ):
        voice_id = _validate_custom_speaker_id(custom_speaker_id)
        normalized_demo_text = _validate_demo_text(demo_text)
        audio_bytes = _audio_to_wav_bytes(audio)
        payload = build_voice_clone_payload(
            voice_id,
            audio_bytes,
            LANGUAGE_OPTIONS[language],
            normalized_demo_text,
            reference_text=str(reference_text or "").strip(),
            enable_audio_denoise=enable_audio_denoise,
            disable_volume_normalization=disable_volume_normalization,
        )
        try:
            with _speech_client() as client:
                submission = client.train_voice(payload)
                result = client.wait_for_voice(voice_id)
                demo_audio = _download_demo_audio(client, result, required=True)
        except SpeechAPIError as exc:
            raise ValueError(_speech_api_error_message(exc)) from exc

        status = voice_status_name(result.get("status"))
        available_training_times = _response_int(result, "available_training_times")
        print(f"[{NODE_PREFIX}] voice clone succeeded custom_speaker_id={voice_id} status={status}")
        return {
            "result": (
                voice_id,
                status,
                available_training_times,
                demo_audio,
                _json_result({"submission": submission, "voice": result}),
            )
        }


class VoiceCloneV3QueryNode:
    RETURN_TYPES = ("STRING", "STRING", "INT", "INT", "INT", "AUDIO", "STRING")
    RETURN_NAMES = (
        "custom_speaker_id",
        "status",
        "available_training_times",
        "create_time",
        "language",
        "demo_audio",
        "result_json",
    )
    FUNCTION = "query"
    CATEGORY = NODE_CATEGORY
    DESCRIPTION = "Query a V3 postpaid custom voice without activating it for formal TTS."

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"custom_speaker_id": ("STRING", {"default": ""})}}

    def query(self, custom_speaker_id):
        voice_id = _validate_custom_speaker_id(custom_speaker_id)
        try:
            with _speech_client() as client:
                result = client.get_voice(voice_id)
                demo_audio = _download_demo_audio(client, result)
        except SpeechAPIError as exc:
            raise ValueError(_speech_api_error_message(exc)) from exc
        return {
            "result": (
                voice_id,
                voice_status_name(result.get("status")),
                _response_int(result, "available_training_times"),
                _response_int(result, "create_time", 0),
                _response_int(result, "language"),
                demo_audio,
                _json_result(result),
            )
        }


class VoiceCloneV3TTSNode:
    RETURN_TYPES = ("AUDIO", "INT", "STRING")
    RETURN_NAMES = ("audio", "billed_characters", "result_json")
    FUNCTION = "synthesize"
    CATEGORY = NODE_CATEGORY
    DESCRIPTION = (
        "Formal seed-icl-2.0 synthesis. The first call activates the postpaid voice, charges the 138 CNY slot fee, "
        "and permanently prevents retraining."
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "text": ("STRING", {"multiline": True, "default": ""}),
                "custom_speaker_id": ("STRING", {"default": ""}),
                "speech_rate": ("INT", {"default": 0, "min": -50, "max": 100, "step": 1}),
                "loudness_rate": ("INT", {"default": 0, "min": -50, "max": 100, "step": 1}),
                "pitch": ("INT", {"default": 0, "min": -12, "max": 12, "step": 1}),
                "explicit_language": (EXPLICIT_LANGUAGE_OPTIONS, {"default": "auto"}),
                "tone_fidelity": ("BOOLEAN", {"default": False}),
                "confirm_activation_fee": ("BOOLEAN", {"default": False}),
            },
            "optional": {
                "voice_instruction": ("STRING", {"multiline": True, "default": ""}),
                "previous_context": ("STRING", {"multiline": True, "default": ""}),
            },
        }

    def synthesize(
        self,
        text,
        custom_speaker_id,
        speech_rate=0,
        loudness_rate=0,
        pitch=0,
        explicit_language="auto",
        tone_fidelity=False,
        confirm_activation_fee=False,
        voice_instruction="",
        previous_context="",
    ):
        if not confirm_activation_fee:
            raise ValueError(
                "Formal TTS is blocked. Enable confirm_activation_fee only after auditioning the voice; "
                "the first call charges the 138 CNY slot fee and permanently prevents retraining."
            )
        normalized_text = str(text or "").strip()
        if not normalized_text:
            raise ValueError("text is required.")
        voice_id = _validate_custom_speaker_id(custom_speaker_id)
        context_texts = [
            value
            for value in (
                str(previous_context or "").strip(),
                str(voice_instruction or "").strip(),
            )
            if value
        ]
        payload = build_tts_payload(
            normalized_text,
            voice_id,
            speech_rate=speech_rate,
            loudness_rate=loudness_rate,
            pitch=pitch,
            explicit_language="" if explicit_language == "auto" else explicit_language,
            tone_fidelity=tone_fidelity,
            context_texts=context_texts,
        )
        try:
            with _speech_client() as client:
                pcm_bytes, billed_characters, result = client.synthesize(payload)
        except SpeechAPIError as exc:
            raise ValueError(_speech_api_error_message(exc)) from exc
        return {"result": (_pcm16_audio(pcm_bytes), billed_characters, _json_result(result))}


class PreviewVideoNode:
    RETURN_TYPES = ("STRING",)
    RETURN_NAMES = ("file_path",)
    FUNCTION = "run"
    OUTPUT_NODE = True
    CATEGORY = NODE_CATEGORY

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "video_url": ("STRING", {"forceInput": True}),
            }
        }

    def run(self, video_url, filename_prefix=DEFAULT_FILENAME_PREFIX, save_output=True):
        return _build_preview_result(video_url, filename_prefix, save_output)
