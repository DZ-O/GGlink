import http.client
import threading
import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlsplit

from gglink.__main__ import create_server
from gglink.instance import Instance, show_running_instance


class InstanceTests(unittest.TestCase):
    def test_running_instance_reuses_authenticated_settings_and_quits(self):
        temporary = TemporaryDirectory(prefix='gglink-instance-')
        self.addCleanup(temporary.cleanup)
        directory = temporary.name
        with Instance(directory) as first:
            self.assertTrue(first.owned)
            server, url = create_server(SimpleNamespace(state=lambda: {'ready': True}))
            shown = threading.Event()
            worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02})
            worker.start()
            try:
                first.publish(url)
                with Instance(directory) as reentry:
                    self.assertFalse(reentry.owned)
                    self.assertEqual(reentry.ready_url(wait=.5), url)
                    with self.assertRaisesRegex(OSError, '无窗口模式'):
                        show_running_instance(url)
                    server.request_show = shown.set
                    show_running_instance(url)
                    self.assertTrue(shown.wait(1))
                self.assertTrue(first.record.is_file())
                parsed = urlsplit(url)
                client = http.client.HTTPConnection('127.0.0.1', parsed.port, timeout=1)
                try:
                    # 拒绝未授权请求时立即关闭连接。使用空请求体避免系统因未读字节重置连接。
                    client.request('POST', '/api/action')
                    rejected = client.getresponse()
                    self.assertEqual(rejected.status, 403)
                    rejected.read()
                    self.assertTrue(worker.is_alive())
                    client.request('POST', '/api/action', b'{"action":"quit"}',
                                   {'X-GGlink': parsed.fragment})
                    accepted = client.getresponse()
                    self.assertEqual(accepted.status, 200)
                    accepted.read()
                finally:
                    client.close()
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive())
            finally:
                server.shutdown()
                worker.join(timeout=2)
                server.server_close()
        with Instance(directory) as restarted:
            self.assertTrue(restarted.owned)
            self.assertFalse(restarted.record.exists())
