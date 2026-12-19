# ComfyUI-Seedance

`ComfyUI-Seedance` is a small ComfyUI custom node pack for generating Seedance videos through Volcengine Ark or LAS.

The `ComfyUI-Seedance` category contains sixteen nodes.

- `ComfyUI-Seedance Text-to-Video`
- `ComfyUI-Seedance First-Frame-to-Video`
- `ComfyUI-Seedance First-Last-Frame-to-Video`
- `ComfyUI-Seedance Asset Model-to-Video`
- `ComfyUI-Seedance Create Asset Group`
- `ComfyUI-Seedance Upload Asset`
- `ComfyUI-Seedance Get Asset`
- `ComfyUI-Seedance Trusted Person Asset`
- `ComfyUI-Seedance Upload Image Asset`
- `ComfyUI-Seedance Multimodal-to-Video`
- `ComfyUI-Seedance Omni-to-Video`
- `ComfyUI-Seedance Draft-to-Video`
- `ComfyUI-Seedance Preview Video`
- `ComfyUI-Seedance Voice Clone V3 Train`
- `ComfyUI-Seedance Voice Clone V3 Query`
- `ComfyUI-Seedance Voice Clone V3 TTS`

## What It Supports

Ark supports the following models in `Omni-to-Video`, `Text-to-Video`, `First-Frame-to-Video` and `First-Last-Frame-to-Video`.

| Model | Ark model ID | Resolutions | Omni limits (images / videos / audio clips) |
| --- | --- | --- | --- |
| Seedance 2.6 | `doubao-seedance-2-6-261215` | 720p, 1080p, 4k | 30 / 10 / 10 |
| Seedance 2.5 | `doubao-seedance-2-5-260628` | 480p, 720p, 1080p, 4k | 30 / 10 / 10 |
| Seedance 2.5 Flash | `doubao-seedance-2-5-flash-261115` | 480p, 720p | 10 / 5 / 5 |

- Start with the [4-second Seedance 2.6 example](./examples/12_comfyui_seedance_26_omni_workflow.json). Select a local image or follow the [example setup](./examples/README.md) for the strawberry reference. Running the workflow submits a billable Ark task.
- Seedance 2.0 standard, Fast and Mini remain available on Ark in the text and frame nodes, `Asset Model-to-Video` and `Multimodal-to-Video`. LAS supports Seedance 2.0 standard and Fast.
- `api_provider: "ark"` through `https://ark.cn-beijing.volces.com/api/v3`
- `api_provider: "las"` through `https://operator.las.cn-shanghai.volces.com/api/v1`
- Seedance-native parameter names:
  - `resolution`
  - `duration`
  - `ratio`
  - `generate_audio`
  - `watermark`
- Local image references are sent as `data:image/...;base64,...` values.
- Local video and audio references are uploaded to a public URL bridge.
- Public upload bridge priority:
  - configured Aliyun OSS signed URL
  - fallback `tmpfiles.org`
- Ark or LAS asset group creation through `CreateAssetGroup`
- Ark or LAS asset upload and status lookup through `CreateAsset` / `GetAsset`
- Direct `asset://asset-...` references for image / video / audio slots in generation nodes
- Real-person validation from the `Trusted Person Asset` node UI is Ark-only
- A standalone `Preview Video` node for explicit playback and saving
- V3 postpaid custom-voice training, status lookup, audition download, and formal `seed-icl-2.0` synthesis

## Image upload memory

Image inputs automatically read original RGB JPEG/PNG files from `LoadImage` without creating full-size IMAGE tensors. Static 8-bit RGBA PNGs are converted to RGB without retaining an alpha tensor. CPU `ImageResizeKJv2` with Lanczos and `stretch`, `resize`, or `total_pixels` is processed from the file with the same size calculation and pixel results; `BatchImagesNode` is supported when all resulting image sizes match. Existing sockets and workflows remain usable.

Other transformations, connected masks, rotated EXIF images, animated images, and unsupported formats use the normal tensor path. A preview or another branch that needs IMAGE data can still cause the source to load. An asset upload with `source_url` skips its connected image branch; reusable `asset://` references avoid uploading the same material again. File paths stay within the current user's input directory.

## V3 Postpaid Voice Clone

The speech nodes use the new-console speech API key and are independent from Ark/LAS video credentials.

1. `Voice Clone V3 Train` converts a ComfyUI `AUDIO` input to mono WAV, submits `/voice_clone`, polls `/get_voice`, and returns the temporary audition audio. The browser generates a persistent `custom_speaker_id` when a new node is created; use the node button when a fresh ID is needed. For best results, use a clean 14-30 second, single-speaker prompt with consistent emotion; the supplied language must match the recording.
2. `Voice Clone V3 Query` performs one `/get_voice` lookup for a manually entered or connected `custom_speaker_id` and downloads `demo_audio` when available.
3. `Voice Clone V3 TTS` performs formal HTTP Chunked synthesis with `X-Api-Resource-Id: seed-icl-2.0` and aggregates the PCM stream into ComfyUI `AUDIO`.

Postpaid warning: training and audition do not activate the 138 CNY voice slot, but audition text is still billed by character. The first formal TTS call activates the slot and permanently prevents retraining. The TTS node therefore refuses to send a request until `confirm_activation_fee` is enabled. Temporary audition-only voices are removed by the platform if they are not formally used within seven days.

## Mode Split

The generation nodes mirror the official Seedance image/video input modes instead of guessing from image count:

- `Text-to-Video`
  Pure text generation. `prompt` is required.
- `First-Frame-to-Video`
  Accepts a local `IMAGE` or an `image_asset_uri` as `first_frame`. For Seedance 2.5 and 2.6, use Omni for mixed references.
- `First-Last-Frame-to-Video`
  Accepts local or asset-backed `first_frame` and `last_frame` references.
- `Asset Model-to-Video`
  Uses an `asset://asset-...` human or virtual model asset as `图片1`, an outfit/product image or asset as `图片2`, and generates a model video from the prompt. It also accepts optional image, video, and audio references.
- `Create Asset Group`
  Creates a new Ark private asset group inside the selected project.
- `Upload Asset`
  Uploads a local or remote image/video/audio file into an existing Ark asset group and returns `asset://asset-...`.
- `Get Asset`
  Retrieves current Ark asset metadata so you can poll asynchronous asset processing explicitly.
- `Upload Image Asset`
  Keeps the old image-only upload workflow for compatibility.
- `Trusted Person Asset`
  Creates the H5 real-person validation session, writes the resulting `GroupId` into the node, then uploads an image into that verified Asset Group.
- `Multimodal-to-Video`
  Uses reference inputs only, and each slot can now be filled by either local media or a direct asset URI.
- `Omni-to-Video`
  Generates from image, video or audio references, edits an existing video or extends it in either direction.
- `Draft-to-Video`
  Creates a separately billed 1080p or 4K video from a successful Seedance 2.5 standard draft.

## Current API Notes

- Seedance 2.5 and 2.6 accept `duration=-1` for automatic timing or 4–30 whole seconds. These models use `ratio=adaptive` for first-frame and first/last-frame tasks. The first image determines the output aspect ratio.
- Choose `output_format=mp4` (default) or `mov` for Seedance 2.5 and 2.6. Browser support for MOV and 10-bit HEVC varies. Use a local player such as VLC if needed.
- `doubao-seedance-2-0-fast-260128` and `doubao-seedance-2-0-mini-260615` only support `480p` and `720p`.
- `doubao-seedance-2-0-260128` supports `480p`, `720p`, `1080p`, and `4k`.
- Seedance 2.0 nodes offer 4–15 seconds. The payload builder also accepts `-1` for automatic duration.
- `ratio` is limited to `adaptive`, `16:9`, `9:16`, `1:1`, `4:3`, `3:4`, and `21:9`.
- `Text-to-Video` requires a non-empty `prompt`.
- The non-text generation nodes allow an empty `prompt` and omit the text item from `content`.
- `Multimodal-to-Video` requires at least one reference input and rejects audio-only requests.
- `Asset Model-to-Video` requires `model_asset_uri` in `asset://asset-...` format and also requires either `outfit_image` or `outfit_asset_uri`.
- `CreateAsset` is asynchronous. When `wait_for_active=true`, upload nodes poll `GetAsset` until the asset reaches `Active`.
- Before the first successful lookup, upload nodes retry HTTP 404 `NotFound.asset_id` for up to 30 seconds (within the total wait timeout), using the same asset ID and configured poll interval (5 seconds by default). Other errors fail immediately.
- The `Upload Asset` node supports `Image`, `Video`, and `Audio`.
- When a local slot and its corresponding asset URI slot are both filled, the node raises an explicit conflict error instead of guessing.
- Seedance control fields are sent as top-level task API fields, and text prompts are sent as `{"type": "text"}` items in `content`.

## OSS Public Upload Bridge

Ark `CreateAsset` needs a public URL. This plugin now supports an OSS-first bridge for local files.

### Upload priority

1. If OSS is fully configured, local files are uploaded to OSS and returned as signed GET URLs.
2. If OSS is not configured, the plugin falls back to `tmpfiles.org`.

### OSS config fields

- `oss_endpoint`
- `oss_access_key_id`
- `oss_access_key_secret`
- `oss_bucket`
- `oss_prefix`
- `oss_signed_url_expires`

### Notes

- The generated OSS object key uses `oss_prefix/YYYY/MM/DD/<timestamp>-<random>.<ext>`.
- `oss_signed_url_expires` is in seconds.
- The fallback bridge still uses `tmpfiles.org`, with its existing public temporary-file behavior.
- Local image references used directly in generation requests still stay as `data:image/...` when supported by Ark; the public upload bridge is used for local asset upload and local video/audio references.

## Human Face Limitation

The official Volcengine Seedance 2.0 / 2.0 fast documentation states that multimodal reference mode does not directly support ordinary human-face reference images or videos.

Practical guidance:

- If your goal is “make this portrait photo come alive”, prefer `First-Frame-to-Video`.
- If your goal uses a real-person or virtual model asset from Ark, use `Asset Model-to-Video` and pass the asset URI, for example `asset://asset-20260624155748-cb5d4`.
- Use `Multimodal-to-Video` for reference-style composition, pacing, scene, or mixed media guidance.
- This plugin does not try to detect faces or block requests automatically; it only exposes the modes explicitly.

## Asset Library Workflow

### 1. Create an asset group

Use `ComfyUI-Seedance Create Asset Group`.

Inputs:

- `name`
- `description`
- `project_name`
- `group_type` (default `AIGC`)

Outputs:

- `group_id`
- `project_name`
- `group_type`
- `name`

### 2. Upload an asset

Use `ComfyUI-Seedance Upload Asset`.

Inputs:

- `group_id`
- `asset_type` = `Image` / `Video` / `Audio`
- `source_url`
- `project_name`
- `name`
- `wait_for_active`
- Optional `image`
- Optional `video`
- Optional `audio`

Rules:

- If `source_url` is provided, the node uploads directly from that URL.
- If `source_url` is blank, you must provide the local input matching `asset_type`.
- Mismatched local input types are rejected explicitly.

Outputs:

- `asset_uri`
- `group_id`
- `asset_id`
- `asset_type`
- `status`
- `asset_url`

### 3. Query an asset

Use `ComfyUI-Seedance Get Asset`.

Inputs:

- `asset_id`
- `project_name`

Outputs:

- `asset_uri`
- `group_id`
- `asset_type`
- `status`
- `asset_url`
- `name`

This is useful when `CreateAsset` is still processing or when you deliberately set `wait_for_active=false`.

## Asset Model Workflow

Use `ComfyUI-Seedance Asset Model-to-Video` when Ark rejects an ordinary image with `input image may contain real person`.

Inputs:

- `model_asset_uri`: a trusted Ark private or virtual model asset URI, such as `asset://asset-20260624155748-cb5d4`
- Either `outfit_image` or `outfit_asset_uri`: clothing, product, or main visual reference. The prompt should call this `图片2`.
- `extra_reference_asset_uri`: optional trusted background, scene, or style asset. The prompt should call this `图片3`.
- `extra_reference_image`: optional local scene, composition, or style reference. If `extra_reference_asset_uri` is also present, this becomes `图片4`.
- Optional `reference_video` or `reference_video_asset_uri`
- Optional `reference_audio` or `reference_audio_asset_uri`

Recommended prompt:

```text
图片1中的模特穿上图片2中的服装，保持图片1的人脸身份、发型和身材特征一致，服装款式、颜色、材质严格参考图片2。生成电商模特展示视频，人物自然站立/转身展示服装，背景简洁，画面干净。
```

Do not write the asset ID directly in the prompt. Use `图片1`, `图片2`, `图片3`, and so on to refer to references by their order in the request.

## Trusted Person Asset Workflow

Use `ComfyUI-Seedance Trusted Person Asset` when the real-person Asset Group has not been created yet.

This node is only available with `api_provider: "ark"`. LAS real-person assets must be authorized and added manually in the LAS console; running this node in LAS mode returns an explicit error.

1. Keep `project_name` aligned with the project used by the Seedance inference endpoint.
2. Click `创建真人认证`. The node creates a 30-minute validation session and opens the Ark H5 page.
3. Complete the validation and return to ComfyUI. The node writes the resulting `group_id` automatically.
4. Connect an `IMAGE`, or provide `source_url`, and queue the node.
5. Connect the returned `asset_uri` to `Asset Model-to-Video`.

The default callback targets the current ComfyUI server. Set `callback_url` only when ComfyUI is behind a proxy or must use a different browser-reachable address. The workflow never stores the H5 link or `BytedToken`.

## Configuration

Create [config.local.json](./config.local.json) in the repository root. Use [config.example.json](./config.example.json) as the template.

```json
{
  "speech_api_key": "",
  "speech_base_url": "https://openspeech.bytedance.com/api/v3/tts",
  "speech_request_timeout": 60,
  "speech_poll_interval": 5.0,
  "speech_wait_timeout": 900,
  "api_provider": "ark",
  "api_key": "",
  "base_url": "https://ark.cn-beijing.volces.com/api/v3",
  "poll_interval": 15.0,
  "request_timeout": 60,
  "upload_timeout": 120,
  "oss_endpoint": "oss-cn-hangzhou.aliyuncs.com",
  "oss_access_key_id": "",
  "oss_access_key_secret": "",
  "oss_bucket": "",
  "oss_prefix": "ComfyUI-Seedance-tmp",
  "oss_signed_url_expires": 86400,
  "access_key_id": "",
  "secret_access_key": "",
  "asset_base_url": "https://ark.cn-beijing.volcengineapi.com",
  "asset_project_name": "default",
  "asset_poll_interval": 5.0,
  "asset_timeout": 60,
  "asset_wait_timeout": 900,
  "las_api_key": "",
  "las_region": "cn-shanghai",
  "las_base_url": "https://operator.las.cn-shanghai.volces.com/api/v1"
}
```

- `api_provider` defaults to `ark`; set it to `las` to use LAS Shanghai.
- `api_key` and `access_key_id` / `secret_access_key` are used only by Ark.
- `las_api_key` is used by LAS generation and normal asset APIs. `LAS_DEFAULT_API_KEY` remains a compatible legacy config key.
- `oss_*` fields configure the public upload bridge for local files.
- `speech_api_key` is used only by the three V3 voice nodes. It is never used as an Ark or LAS credential.

Supported environment variables:

- `ARK_API_KEY`
- `LAS_API_KEY`
- `SEEDANCE_API_KEY`
- `SEEDANCE_BASE_URL`
- `SEEDANCE_POLL_INTERVAL`
- `SEEDANCE_REQUEST_TIMEOUT`
- `SEEDANCE_UPLOAD_TIMEOUT`
- `OSS_ENDPOINT`
- `OSS_ACCESS_KEY_ID`
- `OSS_ACCESS_KEY_SECRET`
- `OSS_BUCKET`
- `OSS_PREFIX`
- `OSS_SIGNED_URL_EXPIRES`
- `ARK_ACCESS_KEY_ID`
- `ARK_SECRET_ACCESS_KEY`
- `VOLCENGINE_ACCESS_KEY_ID`
- `VOLCENGINE_SECRET_ACCESS_KEY`
- `SEEDANCE_ASSET_BASE_URL`
- `SEEDANCE_ASSET_PROJECT_NAME`
- `SEEDANCE_ASSET_POLL_INTERVAL`
- `SEEDANCE_ASSET_TIMEOUT`
- `SEEDANCE_ASSET_WAIT_TIMEOUT`
- `SEEDANCE_SPEECH_API_KEY`

Priority:

1. `config.local.json`
2. Environment variables

## Installation

1. Place this folder under `ComfyUI/custom_nodes`.
2. Install Python dependencies:

   ```bash
   pip install -r ComfyUI/custom_nodes/ComfyUI-Seedance/requirements.txt
   ```

3. Add `config.local.json` with `api_provider: "ark"` and an Ark API key, or with `api_provider: "las"` and `las_api_key`.
4. Ark asset upload additionally needs `access_key_id` and `secret_access_key`; LAS asset upload needs only `las_api_key`.
5. To use OSS relay for local media, also fill the `oss_*` fields or set the corresponding `OSS_*` environment variables.
6. To use V3 voice cloning, add the separate new-console `speech_api_key` or set `SEEDANCE_SPEECH_API_KEY`.
7. Restart ComfyUI.

To check activation without generating a video, run `python scripts/check_seedance_models.py` in the plugin folder with ComfyUI's Python environment. It reads Ark `GetModelActivation` using the configured `access_key_id` and `secret_access_key`. To check only 2.6, add `--model doubao-seedance-2-6`. The generation API uses `api_key` separately. If it reports `ModelNotOpen`, check that both belong to the same account and allow time for a recent activation to propagate.

## Node Interfaces

On Ark the text and frame nodes also expose `output_format` and `draft`. These controls follow the selected model. Existing workflows default to MP4 with Draft disabled.

### Text-to-Video

Inputs:

- `model`
- `prompt`
- `resolution`
- `duration`
- `ratio`
- `generate_audio`
- `watermark`

### First-Frame-to-Video

Inputs:

- `model`
- `prompt`
- `resolution`
- `duration`
- `ratio`
- `generate_audio`
- `watermark`
- Optional `image`
- Optional `image_asset_uri`
- Optional `reference_video` as ComfyUI `VIDEO`
- Optional `reference_video_asset_uri`
- Optional `reference_audio` as ComfyUI `AUDIO`
- Optional `reference_audio_asset_uri`

### First-Last-Frame-to-Video

Inputs:

- `model`
- `prompt`
- `resolution`
- `duration`
- `ratio`
- `generate_audio`
- `watermark`
- Optional `first_image`
- Optional `first_image_asset_uri`
- Optional `last_image`
- Optional `last_image_asset_uri`

### Asset Model-to-Video

Inputs:

- `model`
- `model_asset_uri`
- `prompt`
- `resolution`
- `duration`
- `ratio`
- `generate_audio`
- `watermark`
- Optional `outfit_image`
- Optional `outfit_asset_uri`
- Optional `extra_reference_asset_uri`
- Optional `extra_reference_image`
- Optional `reference_video` as ComfyUI `VIDEO`
- Optional `reference_video_asset_uri`
- Optional `reference_audio` as ComfyUI `AUDIO`
- Optional `reference_audio_asset_uri`

### Create Asset Group

Inputs:

- `name`
- `description`
- `project_name`
- `group_type`

Outputs:

- `group_id`
- `project_name`
- `group_type`
- `name`

### Upload Asset

Inputs:

- `group_id`
- `asset_type`
- `source_url`
- `project_name`
- `name`
- `wait_for_active`
- Optional `image`
- Optional `video`
- Optional `audio`

Outputs:

- `asset_uri`
- `group_id`
- `asset_id`
- `asset_type`
- `status`
- `asset_url`

### Get Asset

Inputs:

- `asset_id`
- `project_name`

Outputs:

- `asset_uri`
- `group_id`
- `asset_type`
- `status`
- `asset_url`
- `name`

### Upload Image Asset

Inputs:

- `group_id`
- `source_url`
- `project_name`
- `name`
- `wait_for_active`
- Optional `image`

Outputs:

- `asset_uri`
- `asset_id`
- `status`
- `asset_url`

### Trusted Person Asset

Inputs:

- `group_id` (filled by the validation controls or provided manually)
- `callback_url` (optional; blank uses the current ComfyUI server)
- `source_url`
- `project_name`
- `name`
- `wait_for_active`
- Optional `image`

Outputs:

- `asset_uri`
- `group_id`
- `asset_id`
- `status`
- `asset_url`

### Multimodal-to-Video

Inputs:

- `model`
- `prompt`
- `resolution`
- `duration`
- `ratio`
- `generate_audio`
- `watermark`
- Optional `image_1` through `image_9` as ComfyUI `IMAGE`
- Optional `image_asset_uri_1` through `image_asset_uri_9`
- Optional `video_1` through `video_3` as ComfyUI `VIDEO`
- Optional `video_asset_uri_1` through `video_asset_uri_3`
- Optional `audio_1` through `audio_3` as ComfyUI `AUDIO`
- Optional `audio_asset_uri_1` through `audio_asset_uri_3`

### Omni-to-Video

Search for `Omni-to-Video` and select the Ark model. The default remains Seedance 2.5. Saved graphs and API prompts keep the original class name `ComfyUI-Seedance 2.5 Omni-to-Video` for compatibility. Use the dedicated text or frame nodes for those modes.

Connect at least one reference. Audio alone works. Image, video, audio and `asset://asset-...` inputs each grow a trailing socket up to the selected model's limit. The node resolves asset types with Ark `GetAsset`. Local files and assets share the counts in the model table. Switching to Flash preserves connected inputs, so disconnect any excess references before running. Total video duration and total audio duration each have a 30-second limit.

Inputs:

- `model` (Seedance 2.6 / Seedance 2.5 / Seedance 2.5 Flash)
- `omni_reference_task_type`: `auto`, `reference`, `edit`, or `extend`
- `prompt` (optional)
- `resolution` according to the model table
- `duration`: `-1` or 4 through 30 seconds
- `ratio`
- `generate_audio`: `开启` by default or `关闭`
- `watermark`: disabled by default
- `output_format` (`mp4` or `mov`)
- `draft` (off by default, available on Seedance 2.5 standard)
- Dynamic `image_01` through `image_30` inputs
- Dynamic `video_01` through `video_10` inputs
- Dynamic `audio_01` through `audio_10` inputs
- Dynamic `asset_01` through `asset_50` inputs for `asset://asset-...` strings

| Task | Settings and prompt |
| --- | --- |
| `auto` | Ark infers the task. `adaptive` and `-1` also work if Ark detects an edit or extension. |
| `reference` | Generate a new video. Describe each reference's role, e.g. `参考@图片1的外形和@视频1的运镜`. |
| `edit` | Supply a 4–30 second video. The node sets `ratio=adaptive` and `duration=-1`. Specify the change, e.g. `把@视频1的背景替换为雪山`. |
| `extend` | Supply a video. The node sets `ratio=adaptive`. Specify the direction, e.g. `向后延长@视频1，镜头缓慢拉远`. |

Ark can still reject mismatched prompts after submission. See the [official task constraints](https://ark.volcengine.com/region:cn-beijing/docs/seedance-2-5-and-2-6#2.5_task_type_intro).

The cost display uses the returned token count and [Ark public prices](https://ark.volcengine.com/region:cn-beijing/docs/model-pricing). Each pair below gives CNY per million tokens without / with video input. Actual charges depend on the account.

| Model | 480p | 720p | 1080p | 4k |
| --- | --- | --- | --- | --- |
| Seedance 2.6 | — | 70 / 42 | 77 / 46 | 31 / 19 |
| Seedance 2.5 | 70 / 42 | 70 / 42 | 77 / 46 | 31 / 19 |
| Seedance 2.5 Flash | 46 / 28 | 46 / 28 | — | — |

### Draft-to-Video

1. Select Seedance 2.5 standard on the text, frame or Omni node. Enable `draft` to select 480p. Run once, review the preview and copy the Draft ID shown below the cost or returned through `video_id`.
2. In a separate workflow, paste the ID into `Draft-to-Video.draft_task_id`. Choose `1080p` or `4k`, set the format and watermark, then connect `url` to `Preview Video`. Run only when ready to pay for the final video.

Ark reuses the draft's prompt, references, timing, aspect ratio, audio and task type. The final request contains only the draft ID, model and output options. New draft IDs expire after 14 days. Each step is billed separately. The final estimate shows both prices because the ID alone does not identify whether the original input included video.

### Shared Outputs

Generation nodes return `url` and `video_id` and leave `file_path` empty. Connect `url` to `Preview Video.video_url` to download and preview the result. Its `file_path` points to the saved `.mp4` or `.mov` in ComfyUI output. The remote URL expires after 24 hours.

### Voice Clone V3 Train

Inputs: `audio`, `custom_speaker_id`, `language`, `demo_text`, denoise/normalization controls, and optional `reference_text`.

Outputs: `custom_speaker_id`, status, remaining training count, audition `AUDIO`, and result JSON.

### Voice Clone V3 Query

Input: `custom_speaker_id`. Outputs status metadata, optional audition `AUDIO`, and result JSON without activating formal TTS.

### Voice Clone V3 TTS

Inputs: text, `custom_speaker_id`, speech rate, loudness, pitch, explicit language, tone fidelity, optional `voice_instruction` / `previous_context`, and `confirm_activation_fee`. Non-empty context fields are sent through `additions.context_texts` (previous context first, then the voice instruction). Outputs formal `AUDIO`, billed characters, and result JSON. This node is intentionally fixed to `seed-icl-2.0`; the separate `seed-audio-1.0 /tts/create` audio-generation API is not used.

## Examples

Starter workflow JSON files live in [examples/](./examples):

- [01_comfyui_seedance_text_workflow.json](./examples/01_comfyui_seedance_text_workflow.json)
- [02_comfyui_seedance_first_frame_workflow.json](./examples/02_comfyui_seedance_first_frame_workflow.json)
- [03_comfyui_seedance_first_last_frame_workflow.json](./examples/03_comfyui_seedance_first_last_frame_workflow.json)
- [04_comfyui_seedance_multimodal_mixed_workflow.json](./examples/04_comfyui_seedance_multimodal_mixed_workflow.json)
- [05_comfyui_seedance_trusted_person_asset_workflow.json](./examples/05_comfyui_seedance_trusted_person_asset_workflow.json)
- [06_comfyui_seedance_asset_group_and_upload_workflow.json](./examples/06_comfyui_seedance_asset_group_and_upload_workflow.json)
- [07_comfyui_seedance_asset_uri_multimodal_workflow.json](./examples/07_comfyui_seedance_asset_uri_multimodal_workflow.json)
- [08_comfyui_seedance_voice_clone_train_query_workflow.json](./examples/08_comfyui_seedance_voice_clone_train_query_workflow.json)
- [09_comfyui_seedance_voice_clone_tts_workflow.json](./examples/09_comfyui_seedance_voice_clone_tts_workflow.json)
- [10_comfyui_seedance_25_omni_workflow.json](./examples/10_comfyui_seedance_25_omni_workflow.json)
- [11_comfyui_seedance_25_asset_omni_workflow.json](./examples/11_comfyui_seedance_25_asset_omni_workflow.json)
- [12_comfyui_seedance_26_omni_workflow.json](./examples/12_comfyui_seedance_26_omni_workflow.json)

See [examples/README.md](./examples/README.md) for a quick description of each one.

## References

- [Volcengine Create Video Generation Task documentation (CN)](https://www.volcengine.com/docs/82379/1520757?lang=zh)
- [Volcengine Seedance 2.0 SDK examples (CN)](https://www.volcengine.com/docs/82379/2291680?lang=zh)
- [Volcengine private trusted asset library guide (CN)](https://www.volcengine.com/docs/82379/2333589?lang=zh)
- [Volcengine CreateAsset documentation (CN)](https://www.volcengine.com/docs/82379/2318271?lang=zh)
- [Volcengine CreateAssetGroup documentation (CN)](https://www.volcengine.com/docs/82379/2318270)
- [tmpfiles API](https://tmpfiles.org/api)
