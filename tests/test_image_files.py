import ast
import base64
import copy
import importlib
import io
import math
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

import httpx
import numpy as np
from PIL import Image
import requests
import torch

ROOT = Path(__file__).resolve().parents[1]
COMFY_ROOT = ROOT.parent.parent
sys.path.insert(0, str(COMFY_ROOT))
from comfy.cli_args import args
args.cpu = True
import execution
import nodes as core_nodes
import comfy.model_management as model_management
from comfy.utils import common_upscale
from comfy_execution.graph import DynamicPrompt
from comfy_extras.nodes_post_processing import BatchImagesNode

sys.path.insert(0, str(ROOT))
plugin = importlib.import_module("py.nodes")
image_files = importlib.import_module("py.image_files")


def kj_resize_class():
    path = COMFY_ROOT / "custom_nodes/comfyui-kjnodes/nodes/image_nodes.py"
    if not path.exists():
        raise unittest.SkipTest("Install KJNodes to check resize equivalence.")
    source = ast.parse(path.read_text(encoding="utf-8"))
    node = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == "ImageResizeKJv2")
    namespace = dict(torch=torch, math=math, model_management=model_management,
                     common_upscale=common_upscale, PromptServer=None, MAX_RESOLUTION=16384)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
    return namespace["ImageResizeKJv2"]


class Collect:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"value": ("STRING",)}}
    RETURN_TYPES = ()
    FUNCTION = "collect"
    OUTPUT_NODE = True
    def collect(self, value):
        return {"ui": {"value": [value]}}


class ImageFileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.owner = self.root / "alice"
        self.owner.mkdir()
        self.start_patch(patch.object(image_files.folder_paths, "get_input_directory", return_value=str(self.owner)))
        self.start_patch(patch.object(httpx.Client, "send", side_effect=AssertionError("Unexpected HTTP")))
        self.start_patch(patch.object(requests.Session, "send", side_effect=AssertionError("Unexpected HTTP")))
        self.start_patch(patch.dict(core_nodes.NODE_CLASS_MAPPINGS, {
            "LoadImage": core_nodes.LoadImage, "BatchImagesNode": BatchImagesNode, "Collect": Collect,
        }))

    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def picture(self, name="photo.png", size=(381, 529), mode="RGB", **options):
        pixels = np.random.default_rng(4).integers(0, 256, (size[1], size[0], len(mode)), dtype=np.uint8)
        path = self.owner / name
        Image.fromarray(pixels, mode).save(path, **options)
        return path

    def graph(self, filename="photo.png"):
        return {
            "source": {"class_type": "LoadImage", "inputs": {"image": filename}},
            "target": {"class_type": "Target", "inputs": {"image": ["source", 0]}},
        }

    def resized_graph(self, filename="photo.png", **options):
        graph = self.graph(filename)
        graph["resize"] = {"class_type": "ImageResizeKJv2", "inputs": {
            "image": ["source", 0], "width": 512, "height": 512, "divisible_by": 8,
            "keep_proportion": "total_pixels", "upscale_method": "lanczos",
            "pad_color": "0, 0, 0", "crop_position": "center", "device": "cpu", **options}}
        graph["target"]["inputs"]["image"] = ["resize", 0]
        return graph

    async def execute(self, graph):
        graph["collect"] = {"class_type": "Collect", "inputs": {"value": ["target", 0]}}
        server = SimpleNamespace(client_id=None, send_sync=Mock())
        executor = execution.PromptExecutor(server, cache_type=execution.CacheType.NONE,
                                            cache_args={"ram": 0, "ram_inactive": 0})
        await executor.execute_async(graph, "file-upload-test", execute_outputs=["collect"])
        self.assertTrue(executor.success, executor.status_messages)
        return executor

    def test_original_bytes_without_decoding(self):
        for extension in ("png", "jpg"):
            with self.subTest(extension=extension):
                path = self.picture("photo." + extension)
                with patch.object(Image.Image, "load", side_effect=AssertionError("Decoded pixels")):
                    source = image_files.image_input_files(DynamicPrompt(self.graph(path.name)), "target", "image")[0]
                    with source.upload_path() as upload:
                        self.assertEqual(Path(upload).read_bytes(), path.read_bytes())

    def test_preprocessed_pixels_match_load_and_kj_resize(self):
        resize = kj_resize_class()()
        for extension, mode in (("png", "RGB"), ("jpg", "RGB"), ("png", "RGBA")):
            path = self.picture("photo." + extension, mode=mode)
            tensor, _ = core_nodes.LoadImage().load_image(path.name)
            for settings in (
                {}, {"keep_proportion": "resize"}, {"keep_proportion": "stretch"},
                {"keep_proportion": "resize", "width": 0, "height": 300},
                {"keep_proportion": "resize", "width": 0, "height": 0, "divisible_by": 0},
            ):
                with self.subTest(extension=extension, mode=mode, settings=settings):
                    graph = self.resized_graph(path.name, **settings)
                    kwargs = dict(graph["resize"]["inputs"], image=tensor, unique_id=None)
                    expected = resize.resize(**kwargs)[0]
                    expected_pixels = np.clip(expected[0].numpy() * 255, 0, 255).astype(np.uint8)
                    source = image_files.image_input_files(DynamicPrompt(graph), "target", "image")[0]
                    with source.read_image() as result:
                        np.testing.assert_array_equal(np.asarray(result), expected_pixels)

    def test_rgba_upload_drops_alpha_like_load_image_and_cleans_temporary_file(self):
        path = self.picture(mode="RGBA")
        expected = core_nodes.LoadImage().load_image(path.name)[0][0].numpy()
        source = image_files.image_input_files(DynamicPrompt(self.graph()), "target", "image")[0]
        with source.upload_path() as upload:
            with Image.open(upload) as image:
                self.assertEqual(image.mode, "RGB")
                np.testing.assert_array_equal(np.asarray(image), (expected * 255).astype(np.uint8))
        self.assertFalse(Path(upload).exists())

    def test_changed_filename_suffix_preserves_mime_and_bytes(self):
        path = self.picture("photo.jpg")
        renamed = path.with_suffix(".png")
        path.rename(renamed)
        source = image_files.image_input_files(DynamicPrompt(self.graph()), "target", "image")[0]
        with source.upload_path() as upload:
            self.assertEqual(Path(upload).suffix, ".jpg")
            self.assertEqual(Path(upload).read_bytes(), renamed.read_bytes())
        self.assertFalse(Path(upload).exists())

    def test_batch_order_and_mixed_dimensions(self):
        first, second = self.picture(), self.picture("second.jpg")
        graph = self.graph()
        graph["second"] = {"class_type": "LoadImage", "inputs": {"image": second.name}}
        graph["batch"] = {"class_type": "BatchImagesNode", "inputs": {
            "images.image2": ["second", 0], "images.image0": ["source", 0], "images.image1": ["second", 0]}}
        graph["target"]["inputs"]["image"] = ["batch", 0]
        sources = image_files.image_input_files(DynamicPrompt(graph), "target", "image")
        self.assertEqual([s.path for s in sources], [first, second, second])
        self.picture("second.jpg", size=(320, 320))
        self.assertIsNone(image_files.image_input_files(DynamicPrompt(graph), "target", "image"))

    def test_unhandled_processing_uses_tensor_path(self):
        self.picture()
        for options in ({"upscale_method": "bilinear"}, {"keep_proportion": "crop"},
                        {"keep_proportion": "pad"}, {"device": "gpu"},
                        {"mask": ["source", 1]}, {"width": ["other", 0]}):
            graph = self.resized_graph(**options)
            self.assertEqual(image_files.required_image_inputs(DynamicPrompt(graph), "target", {"image": None}), ["image"])
        graph = self.graph()
        graph["target"]["inputs"]["image"] = ["source", 1]
        self.assertIsNone(image_files.image_input_files(DynamicPrompt(graph), "target", "image"))

    def test_orientation_animation_and_late_exif_use_tensor_path(self):
        exif = Image.Exif()
        exif[274] = 8
        rotated = self.picture("rotated.jpg", exif=exif)
        animated = self.owner / "animated.png"
        Image.new("RGB", (320, 320), "red").save(animated, save_all=True, append_images=[Image.new("RGB", (320, 320), "blue")])
        path = self.picture()
        data = exif.tobytes()[6:]
        chunk = b"eXIf" + data
        chunk = len(data).to_bytes(4, "big") + chunk + zlib.crc32(chunk).to_bytes(4, "big")
        raw = path.read_bytes()
        path.write_bytes(raw[:-12] + chunk + raw[-12:])
        for filename in (rotated.name, animated.name, path.name):
            with patch.object(Image.Image, "load", side_effect=AssertionError("Decoded pixels")):
                self.assertIsNone(image_files.image_input_files(DynamicPrompt(self.graph(filename)), "target", "image"))

    def test_account_directory_isolation(self):
        other = self.root / "bob"
        other.mkdir()
        path = other / "private.jpg"
        Image.new("RGB", (320, 320)).save(path)
        for filename in ("../bob/private.jpg", str(path)):
            with self.assertRaisesRegex(ValueError, "current input directory"):
                image_files.image_input_files(DynamicPrompt(self.graph(filename)), "target", "image")
        try:
            os.symlink(path, self.owner / "linked.jpg")
        except OSError:
            return
        with self.assertRaisesRegex(ValueError, "current input directory"):
            image_files.image_input_files(DynamicPrompt(self.graph("linked.jpg")), "target", "image")

    async def test_first_frame_executes_without_loading_or_resizing_tensors(self):
        path = self.picture()
        self.start_patch(patch.dict(core_nodes.NODE_CLASS_MAPPINGS, {
            "Target": plugin.SeedanceFirstFrameNode, "ImageResizeKJv2": kj_resize_class()}))
        captured = []
        def generation(*args, **kwargs):
            captured.append(kwargs["content"])
            return ("video", "id", "file")
        self.start_patch(patch.object(plugin, "_build_generation_result", side_effect=generation))
        for resize in (False, True):
            graph = self.resized_graph() if resize else self.graph()
            graph["target"]["inputs"].update(model="doubao-seedance-2-0-fast-260128",
                prompt="demo", resolution="720p", duration="5", ratio="adaptive",
                generate_audio=True, watermark=False)
            with patch.object(core_nodes.LoadImage, "load_image", side_effect=AssertionError("LoadImage executed")), \
                 patch.object(core_nodes.NODE_CLASS_MAPPINGS["ImageResizeKJv2"], "resize", side_effect=AssertionError("Resize executed")):
                await self.execute(graph)
            data_url = captured[-1][0]["image_url"]["url"]
            payload = base64.b64decode(data_url.split(",", 1)[1])
            if not resize:
                self.assertEqual(payload, path.read_bytes())
            else:
                with Image.open(io.BytesIO(payload)) as image:
                    self.assertEqual(image.size, (432, 600))

    async def test_asset_upload_uses_file_and_source_url_skips_connected_image(self):
        self.picture()
        self.start_patch(patch.dict(core_nodes.NODE_CLASS_MAPPINGS, {"Target": plugin.SeedanceUploadImageAssetNode}))
        captured = []
        def upload(path, **kwargs):
            captured.append(Path(path).read_bytes())
            return "https://example.com/image.png"
        self.start_patch(patch.object(plugin, "upload_file_to_public_url", side_effect=upload))
        def asset(**kwargs):
            url = plugin._resolve_asset_source_url(kwargs["asset_type"], kwargs["source_url"], image=kwargs["image"])
            return {"result": ("asset://asset-test", "group-test", "asset-test", "Image", "Active", url)}
        self.start_patch(patch.object(plugin, "_build_asset_upload_result", side_effect=asset))
        for url in ("", "https://example.com/already-uploaded.png"):
            graph = self.graph()
            graph["target"]["inputs"].update(group_id="group-test", source_url=url)
            with patch.object(core_nodes.LoadImage, "load_image", side_effect=AssertionError("LoadImage executed")):
                await self.execute(graph)
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0], (self.owner / "photo.png").read_bytes())

    async def test_unsupported_resize_runs_existing_tensor_path(self):
        self.picture()
        resize_class = kj_resize_class()
        self.start_patch(patch.dict(core_nodes.NODE_CLASS_MAPPINGS, {
            "Target": plugin.SeedanceFirstFrameNode, "ImageResizeKJv2": resize_class}))
        self.start_patch(patch.object(plugin, "_build_generation_result", return_value=("video", "id", "file")))
        graph = self.resized_graph(upscale_method="bilinear")
        graph["target"]["inputs"].update(model="doubao-seedance-2-0-fast-260128",
            prompt="demo", resolution="720p", duration="5", ratio="adaptive",
            generate_audio=True, watermark=False)
        original = core_nodes.LoadImage.load_image
        with patch.object(core_nodes.LoadImage, "load_image", autospec=True, side_effect=original) as load:
            await self.execute(graph)
            self.assertEqual(load.call_count, 1)

    async def test_dynamic_omni_images_are_resolved_in_numeric_order(self):
        self.picture("first.jpg")
        self.picture("second.jpg")
        self.start_patch(patch.dict(core_nodes.NODE_CLASS_MAPPINGS, {"Target": plugin.Seedance25OmniNode}))
        self.start_patch(patch.object(plugin, "_load_json_config", return_value={"api_provider": "ark"}))
        self.start_patch(patch.object(plugin, "_runtime_client"))
        self.start_patch(patch.object(plugin, "_submit_and_wait", return_value=("task", {})))
        self.start_patch(patch.object(plugin, "_build_cost_summary", return_value="cost"))
        self.start_patch(patch.object(plugin, "_build_video_result", return_value=("video", "id", "file")))
        graph = {
            "first": {"class_type": "LoadImage", "inputs": {"image": "first.jpg"}},
            "second": {"class_type": "LoadImage", "inputs": {"image": "second.jpg"}},
            "target": {"class_type": "Target", "inputs": dict(
                model=plugin.SEEDANCE_25_MODEL, omni_reference_task_type="auto", prompt="demo",
                resolution="720p", duration="-1", ratio="adaptive", generate_audio="开启", watermark=False,
                image_10=["second", 0], image_02=["first", 0])},
        }
        with patch.object(core_nodes.LoadImage, "load_image", side_effect=AssertionError("LoadImage executed")), \
             patch.object(plugin, "build_seedance_25_omni_payload", wraps=plugin.build_seedance_25_omni_payload) as build:
            await self.execute(graph)
        content = build.call_args.args[-1]
        self.assertEqual([base64.b64decode(item["image_url"]["url"].split(",", 1)[1]) for item in content],
                         [(self.owner / filename).read_bytes() for filename in ("first.jpg", "second.jpg")])

    async def test_26_omni_graph_preserves_format_and_direct_image(self):
        picture = self.picture()
        graph = self.graph()
        graph["target"]["inputs"] = dict(
            model="doubao-seedance-2-6-261215", omni_reference_task_type="reference", prompt="demo",
            resolution="4k", duration="30", ratio="16:9", generate_audio="开启", watermark=False,
            output_format="mov", draft=False, image_01=["source", 0],
        )
        with patch.dict(core_nodes.NODE_CLASS_MAPPINGS, {"Target": plugin.Seedance25OmniNode}), \
             patch.object(plugin, "_load_json_config", return_value={}), \
             patch.object(core_nodes.LoadImage, "load_image", side_effect=AssertionError("LoadImage executed")), \
             patch.object(plugin, "_run_video_payload", return_value=("video", "id", "file")) as run:
            await self.execute(graph)
        payload, provider = run.call_args.args
        self.assertEqual(provider, "ark")
        self.assertEqual(payload["model"], "doubao-seedance-2-6-261215")
        self.assertEqual((payload["resolution"], payload["duration"], payload["output_format"]), ("4k", 30, "mov"))
        self.assertNotIn("draft", payload)
        self.assertEqual(base64.b64decode(payload["content"][1]["image_url"]["url"].split(",", 1)[1]), picture.read_bytes())

    def test_first_image_conversion_never_converts_remaining_batch(self):
        class FirstOnly:
            ndim = 4
            def __getitem__(self, index):
                if index != 0:
                    raise AssertionError("Selected an unexpected image")
                return torch.zeros((320, 320, 3))
            def cpu(self):
                raise AssertionError("Converted entire batch")
        with plugin._tensor_to_pil_image(FirstOnly()) as image:
            self.assertEqual(image.size, (320, 320))

    async def test_replacing_source_invalidates_cached_upload(self):
        path = self.picture()
        self.start_patch(patch.dict(core_nodes.NODE_CLASS_MAPPINGS, {"Target": plugin.SeedanceFirstFrameNode}))
        captured = []
        def generation(*args, **kwargs):
            captured.append(kwargs["content"][0]["image_url"]["url"])
            return ("video", "id", "file")
        self.start_patch(patch.object(plugin, "_build_generation_result", side_effect=generation))
        graph = self.graph()
        graph["target"]["inputs"].update(model="doubao-seedance-2-0-fast-260128",
            prompt="demo", resolution="720p", duration="5", ratio="adaptive",
            generate_audio=True, watermark=False)
        executor = execution.PromptExecutor(SimpleNamespace(client_id=None, send_sync=Mock()),
                                            cache_type=execution.CacheType.CLASSIC,
                                            cache_args={"ram": 0, "ram_inactive": 0})
        with patch.object(core_nodes.LoadImage, "load_image", side_effect=AssertionError("LoadImage executed")):
            await executor.execute_async(copy.deepcopy(graph), "first", execute_outputs=["target"])
            self.assertTrue(executor.success, executor.status_messages)
            Image.new("RGB", (381, 529), "green").save(path)
            await executor.execute_async(copy.deepcopy(graph), "second", execute_outputs=["target"])
            self.assertTrue(executor.success, executor.status_messages)
        self.assertEqual(len(captured), 2)
        self.assertNotEqual(captured[0], captured[1])

    async def test_other_generation_image_inputs_use_file_path(self):
        self.picture()
        self.start_patch(patch.object(plugin, "_build_generation_result", return_value=("video", "id", "file")))
        for node, inputs in (
            (plugin.SeedanceFirstLastFrameNode, {"first_image": ["source", 0], "last_image": ["source", 0]}),
            (plugin.SeedanceAssetModelNode, {"model_asset_uri": "asset://asset-test", "outfit_image": ["source", 0]}),
            (plugin.SeedanceMultimodalNode, {"image_1": ["source", 0], "image_9": ["source", 0]}),
        ):
            with self.subTest(node=node.__name__):
                graph = self.graph()
                graph["target"]["inputs"] = dict(model="doubao-seedance-2-0-fast-260128",
                    prompt="demo", resolution="720p", duration="5", ratio="adaptive",
                    generate_audio=True, watermark=False, **inputs)
                with patch.dict(core_nodes.NODE_CLASS_MAPPINGS, {"Target": node}), \
                     patch.object(core_nodes.LoadImage, "load_image", side_effect=AssertionError("LoadImage executed")):
                    await self.execute(graph)

    def test_failed_upload_removes_preprocessed_file(self):
        self.picture(mode="RGBA")
        source = image_files.image_input_files(DynamicPrompt(self.graph()), "target", "image")[0]
        paths = []
        def fail(path, **kwargs):
            paths.append(path)
            self.assertTrue(Path(path).exists())
            raise ConnectionError("upload failed")
        with patch.object(plugin, "upload_file_to_public_url", side_effect=fail), \
             self.assertRaisesRegex(ConnectionError, "upload failed"):
            plugin._upload_image_for_asset(source)
        self.assertFalse(Path(paths[0]).exists())
