import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent.parent))
sys.path.insert(0, str(ROOT))
from py import NODE_CLASS_MAPPINGS, nodes, server_routes
from py.asset_bypass import filter_bypassed_assets, _GENERATORS


def fixture(kind, port, upload='Upload Asset'):
    group = 'ComfyUI-Seedance Create Asset Group'
    kind = 'ComfyUI-Seedance ' + kind
    workflow = {
        'nodes': [
            {'id': 1, 'type': group},
            {'id': 2, 'type': 'ComfyUI-Seedance ' + upload, 'mode': 4,
             'inputs': [{'name': 'group_id', 'link': 11}]},
            {'id': 3, 'type': kind, 'inputs': [{'name': port, 'link': 12}]},
        ],
        'links': [[11, 1, 0, 2, 0, 'STRING'], [12, 2, 0, 3, 0, 'STRING']],
    }
    prompt = {'1': {'class_type': group, 'inputs': {}},
              '3': {'class_type': kind, 'inputs': {port: ['1', 0], 'prompt': 'test'}}}
    return {'prompt': prompt, 'extra_data': {'extra_pnginfo': {'workflow': workflow}}}


class BypassTests(unittest.TestCase):
    def test_registered_once(self):
        server = mock.Mock()
        with mock.patch.object(server_routes, "_ROUTES_REGISTERED", False):
            for _ in range(2):
                self.assertTrue(server_routes.register_server_routes(server))
        server.instance.add_on_prompt_handler.assert_called_once_with(filter_bypassed_assets)

    def test_unknown_or_out_of_range_ports_are_not_silently_removed(self):
        for port in ["asset_00", "asset_51", "unknown_asset_uri", "image_asset_uri_1"]:
            data = fixture("2.5 Omni-to-Video", port)
            expected = copy.deepcopy(data)
            self.assertEqual(filter_bypassed_assets(data), expected)

    def test_all_registered_video_generators(self):
        kinds = {k for k in NODE_CLASS_MAPPINGS if k.endswith('-to-Video')}
        self.assertEqual(kinds - _GENERATORS.keys(), {'ComfyUI-Seedance Text-to-Video', 'ComfyUI-Seedance Draft-to-Video'})
        for kind in _GENERATORS:
            ports = [p for p in NODE_CLASS_MAPPINGS[kind].INPUT_TYPES()['optional'] if 'asset_uri' in p]
            if 'Omni' in kind:
                ports = ['asset_01', 'asset_50']
            self.assertTrue(ports, kind)
            for port in ports:
                for upload in ['Upload Asset', 'Upload Image Asset', 'Trusted Person Asset']:
                    with self.subTest(kind=kind, port=port, upload=upload):
                        data = fixture(kind.split(' ', 1)[1], port, upload)
                        expected = copy.deepcopy(data)
                        del expected['prompt']['3']['inputs'][port]
                        self.assertEqual(filter_bypassed_assets(data), expected)
                        self.assertEqual(filter_bypassed_assets(data), expected)

    def test_preserve_unverified_inputs(self):
        for case in ['direct', 'enabled', 'no_metadata', 'different_group', 'wrong_slot', 'literal', 'wrong_port', 'broken']:
            with self.subTest(case=case):
                data = fixture('2.5 Omni-to-Video', 'asset_05')
                w = data['extra_data']['extra_pnginfo']['workflow']
                if case == 'direct': w['links'][1][1] = 1
                if case == 'enabled': w['nodes'][1]['mode'] = 0
                if case == 'no_metadata': del data['extra_data']
                if case == 'different_group': w['links'][0][1] = 99
                if case == 'wrong_slot': w['links'][1][2] = 1
                if case == 'literal': data['prompt']['3']['inputs']['asset_05'] = 'group-123'
                if case == 'wrong_port': w['nodes'][1]['inputs'][0]['name'] = 'name'
                if case == 'broken': w['links'][0] = [11]
                expected = copy.deepcopy(data)
                self.assertEqual(filter_bypassed_assets(data), expected)

    def test_required_inputs_still_checked(self):
        for kind, port in [('Asset Model-to-Video', 'model_asset_uri'), ('Text-to-Video', 'prompt'),
                           ('Draft-to-Video', 'draft_task_id')]:
            data = fixture(kind, port)
            expected = copy.deepcopy(data)
            self.assertEqual(filter_bypassed_assets(data), expected)
        for build in [nodes._build_first_frame_content, nodes._build_first_last_frame_content,
                      lambda: nodes._build_asset_model_content('asset://asset-1'),
                      lambda: nodes._collect_reference_content([], [], [], [], [], []),
                      lambda: nodes._collect_seedance_25_reference_content({})]:
            with self.assertRaises(ValueError):
                build()


class AssetPreflightTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from types import SimpleNamespace

        self.queued = []

        async def queue(request):
            data = await request.json()
            self.queued.append(filter_bypassed_assets(data))
            return web.json_response({})

        app = web.Application()
        server = SimpleNamespace(instance=SimpleNamespace(app=app, routes=web.RouteTableDef()))
        with mock.patch.object(server_routes, '_ROUTES_REGISTERED', False):
            server_routes.register_server_routes(server)
        for path in ('/prompt', '/api/prompt'):
            app.router.add_post(path, queue)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.registry = SimpleNamespace(NODE_CLASS_MAPPINGS=NODE_CLASS_MAPPINGS)

    async def post(self, data, status, path='/prompt'):
        with mock.patch.dict(sys.modules, {'nodes': self.registry}):
            response = await self.client.post(path, json=data)
        self.assertEqual(response.status, status, await response.text())
        return await response.json()

    async def test_group_links_block_whole_queue(self):
        data = fixture('2.5 Omni-to-Video', 'asset_07')
        data['extra_data']['extra_pnginfo']['workflow']['links'][1][1] = 1
        data['prompt']['3']['inputs']['asset_08'] = ['1', 0]
        data['prompt']['4'] = {'class_type': 'ComfyUI-Seedance Text-to-Video', 'inputs': {}}
        for path in ('/prompt', '/api/prompt'):
            result = await self.post(data, 400, path)
            for part in ('#3', 'asset_07', 'asset_08', 'group_id', 'asset_uri'):
                self.assertIn(part, result['error']['message'])
            self.assertEqual(len(result['node_errors']['3']['errors']), 2)
        self.assertFalse(self.queued)
        data['partial_execution_targets'] = ['4']
        await self.post(data, 200)

    async def test_verified_bypass_and_api_literals(self):
        data = fixture('2.5 Omni-to-Video', 'asset_07')
        await self.post(data, 200)
        self.assertNotIn('asset_07', self.queued[-1]['prompt']['3']['inputs'])
        del data['extra_data']
        await self.post(data, 400)
        inputs = data['prompt']['3']['inputs']
        inputs['asset_07'] = 'group-123'
        await self.post(data, 400)
        inputs['asset_07'] = 'asset://asset-123'
        await self.post(data, 200)
        del inputs['asset_07']
        await self.post(data, 200)

    async def test_missing_media_and_valid_sources(self):
        data = fixture('2.5 Omni-to-Video', 'asset_01')
        del data['extra_data']
        prompt = data['prompt']
        prompt['3']['inputs']['asset_01'] = ['2', 0]
        for media in ('Image', 'Video', 'Audio'):
            inputs = {'asset_type': media, 'source_url': ' ', 'group_id': ['1', 0]}
            prompt['2'] = {'class_type': 'ComfyUI-Seedance Upload Asset', 'inputs': inputs}
            result = await self.post(data, 400)
            self.assertIn('2', result['node_errors'])
            inputs[media.lower()] = ['5', 0]
            await self.post(data, 200)
            del inputs[media.lower()]
            for source in ('https://example.org/media', ['6', 0]):
                inputs['source_url'] = source
                await self.post(data, 200)
        prompt['3']['inputs']['asset_01'] = ['2', 1]
        await self.post(data, 400)
