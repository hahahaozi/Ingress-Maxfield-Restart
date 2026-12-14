#! /usr/bin/env python
# -*- coding: utf-8 -*-
"""
Tests for the assistant settings (gear dialog) backend.

Covers both the llm settings store and the HTTP endpoints in app.py.
Run with::

    python -m unittest discover -s tests -v
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import llm  # noqa: E402

ENV_KEYS = (
    llm.ENV_BASE_URL, llm.ENV_API_KEY, llm.ENV_MODEL, llm.ENV_TIMEOUT,
)


class LlmSettingsStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = {key: os.environ.get(key) for key in ENV_KEYS}
        for key in ENV_KEYS:
            os.environ.pop(key, None)
        os.environ['MAXFIELD_DATA'] = self.tmp.name

    def tearDown(self):
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_roundtrip_and_empty_key_keeps_previous(self):
        llm.save_settings({
            'base_url': 'https://api.example.com/v1/',
            'api_key': 'sk-test-123',
            'model': 'test-model',
            'timeout': 12,
        })
        cfg = llm.config()
        self.assertTrue(cfg['configured'])
        self.assertEqual(cfg['base_url'], 'https://api.example.com/v1')
        self.assertEqual(cfg['model'], 'test-model')
        self.assertEqual(cfg['timeout'], 12)
        self.assertTrue(cfg['has_key'])
        self.assertEqual(cfg['source'], 'settings')
        self.assertNotIn('api_key', cfg)
        self.assertEqual(llm.load_settings()['api_key'], 'sk-test-123')

        # An empty key means "keep the stored key"; empty model/timeout too.
        llm.save_settings({
            'base_url': 'https://api.example.com/v1',
            'api_key': '',
            'model': '',
            'timeout': '',
        })
        cfg = llm.config()
        self.assertTrue(cfg['configured'])
        self.assertEqual(cfg['model'], 'test-model')
        self.assertEqual(cfg['timeout'], 12)

        llm.clear_settings()
        self.assertFalse(llm.config()['configured'])
        self.assertEqual(llm.load_settings(), {})

    def test_invalid_settings_rejected(self):
        with self.assertRaises(llm.SettingsError):
            llm.save_settings({'base_url': 'ftp://x', 'api_key': 'k'})
        with self.assertRaises(llm.SettingsError):
            llm.save_settings({'base_url': '', 'api_key': 'k'})
        with self.assertRaises(llm.SettingsError):
            llm.save_settings({'base_url': 'https://x', 'api_key': ''})
        with self.assertRaises(llm.SettingsError):
            llm.save_settings({'base_url': 'https://x', 'api_key': 'k', 'timeout': 0})
        with self.assertRaises(llm.SettingsError):
            llm.save_settings({'base_url': 'https://x', 'api_key': 'k', 'timeout': 'abc'})

    def test_environment_fallback(self):
        os.environ[llm.ENV_BASE_URL] = 'https://env.example/v1'
        os.environ[llm.ENV_API_KEY] = 'env-key'
        cfg = llm.config()
        self.assertTrue(cfg['configured'])
        self.assertEqual(cfg['source'], 'env')
        self.assertTrue(cfg['has_key'])

        # Saved settings win over the environment, field by field.
        llm.save_settings({'base_url': 'https://saved.example/v1', 'api_key': 'saved-key'})
        cfg = llm.config()
        self.assertEqual(cfg['base_url'], 'https://saved.example/v1')
        self.assertEqual(cfg['source'], 'settings')
        self.assertEqual(cfg['model'], llm.DEFAULT_MODEL)

    def test_extract_params_passes_api_key_to_chat(self):
        """Regression: _chat needs the key, which config() must not expose."""
        os.environ[llm.ENV_BASE_URL] = 'https://env.example/v1'
        os.environ[llm.ENV_API_KEY] = 'env-key'
        captured = {}

        def fake_chat(messages, cfg):
            captured['cfg'] = cfg
            return '{"params": {"num_agents": 2}, "explain": "ok"}'

        with mock.patch.object(llm, '_chat', fake_chat):
            params, explain = llm.extract_params('两个探员')
        self.assertEqual(captured['cfg']['api_key'], 'env-key')
        self.assertEqual(params.get('num_agents'), 2)
        self.assertEqual(explain, 'ok')

    def test_extract_params_without_config_raises(self):
        with self.assertRaises(llm.LLMNotConfigured):
            llm.extract_params('随便')


class AssistantSettingsEndpointTest(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient

        self.tmp = tempfile.TemporaryDirectory()
        self._old = {key: os.environ.get(key) for key in ENV_KEYS}
        for key in ENV_KEYS:
            os.environ.pop(key, None)
        os.environ['MAXFIELD_DATA'] = self.tmp.name
        from server.app import create_app

        self.client = TestClient(create_app(ROOT))

    def tearDown(self):
        for key, value in self._old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def test_save_get_clear_endpoints(self):
        payload = {
            'base_url': 'https://api.example.com/v1',
            'api_key': 'sk-secret-xyz',
            'model': 'test-model',
            'timeout': 15,
        }
        res = self.client.post('/api/assistant/config', json=payload)
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertTrue(data['assistant']['configured'])
        self.assertNotIn('api_key', data['assistant'])
        self.assertNotIn('sk-secret-xyz', res.text)

        res = self.client.get('/api/assistant/config')
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('api_key', res.text)
        self.assertNotIn('sk-secret-xyz', res.text)

        res = self.client.delete('/api/assistant/config')
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()['assistant']['configured'])

    def test_bad_settings_returns_400(self):
        res = self.client.post('/api/assistant/config',
                               json={'base_url': 'ftp://nope', 'api_key': 'k'})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('/api/assistant/config',
                               json={'base_url': '', 'api_key': ''})
        self.assertEqual(res.status_code, 400)


class LlmWireFormatTest(unittest.TestCase):
    def _cfg(self, base_url):
        return {'base_url': base_url, 'api_key': 'k-123', 'model': 'm', 'timeout': 5}

    def test_openai_compatible_request(self):
        captured = {}

        def fake_post(url, payload, headers, timeout):
            captured.update(url=url, payload=payload, headers=headers)
            return '{"choices": [{"message": {"content": "hello"}}]}'

        with mock.patch.object(llm, '_post_json', fake_post):
            out = llm._chat([{'role': 'user', 'content': 'hi'}],
                            self._cfg('https://api.example.com/v1'))
        self.assertEqual(out, 'hello')
        self.assertTrue(captured['url'].endswith('/chat/completions'))
        self.assertEqual(captured['headers']['Authorization'], 'Bearer k-123')

    def test_anthropic_compatible_request(self):
        captured = {}

        def fake_post(url, payload, headers, timeout):
            captured.update(url=url, payload=payload, headers=headers)
            return ('{"content": [{"type": "text", "text": "hi from claude"}],'
                    ' "stop_reason": "end_turn"}')

        with mock.patch.object(llm, '_post_json', fake_post):
            out = llm._chat([
                {'role': 'system', 'content': 'sys'},
                {'role': 'user', 'content': 'hi'},
            ], self._cfg('https://api.deepseek.com/anthropic'))
        self.assertEqual(out, 'hi from claude')
        self.assertTrue(captured['url'].endswith('/anthropic/v1/messages'))
        self.assertEqual(captured['headers']['x-api-key'], 'k-123')
        self.assertEqual(captured['headers']['anthropic-version'], '2023-06-01')
        self.assertEqual(captured['payload']['system'], 'sys')
        self.assertEqual(captured['payload']['messages'], [{'role': 'user', 'content': 'hi'}])


if __name__ == '__main__':
    unittest.main()
