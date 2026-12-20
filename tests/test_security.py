import tempfile
import unittest
import urllib.request
from pathlib import Path

from shaderdeck import net, neural
from shaderdeck.backups import BackupService
from shaderdeck.installer import InstallStore, Installer
from shaderdeck.models import Game
from test_installer import _archive, _pe
from test_neural import _model


class TransportTests(unittest.TestCase):
    def test_only_https_is_opened(self):
        for url in ("http://example.org/x.dll", "file:///etc/passwd", "ftp://example.org/x"):
            with self.assertRaises(net.InsecureURL, msg=url):
                urllib.request.urlopen(url, timeout=1)
        self.assertTrue(net.allowed_url("https://github.com/x"))
        self.assertTrue(net.allowed_url("http://127.0.0.1:8000/doc"))

    def test_credentials_are_dropped_on_a_redirect_to_another_host(self):
        handler = net._Redirects()
        request = urllib.request.Request("https://api.github.com/x", headers={
            "Authorization": "Bearer secret", "apikey": "key", "User-Agent": "ShaderDeck"})
        other = handler.redirect_request(request, None, 302, "Found", {}, "https://objects.example.net/y")
        self.assertNotIn("Authorization", other.headers)
        self.assertNotIn("Apikey", other.headers)
        self.assertEqual(other.headers.get("User-agent"), "ShaderDeck")
        same = handler.redirect_request(request, None, 301, "Moved", {}, "https://api.github.com/z")
        self.assertIn("Authorization", same.headers)


class BackupNeuralTests(unittest.TestCase):
    def test_neural_rendering_survives_a_backup(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            exe = _pe(root / "game/Game.exe")
            game = Game("g", "G", "Custom", exe.parent, exe, executables=[exe])
            installer = Installer(root / "cache", InstallStore(root / "state.json"))
            installer.install_reshade(game, archive=_archive(root / "reshade.exe"), version="6.9.0")
            sources = {name: _pe(root / "release" / name) for name in neural.FILES}
            installer.install_neural(game, _model(root / "dl" / neural.MODEL, 21 * 1024 * 1024), sources=sources)
            backups = BackupService(installer.store)
            backups.export(game, root / "backup.zip")
            installer.uninstall(game.id)
            backups.restore(game, root / "backup.zip")
            self.assertTrue((exe.parent / neural.FORWARDER).is_file())
            self.assertEqual(installer.store.get(game.id).neural_model, neural.MODEL_OTHER)


if __name__ == "__main__":
    unittest.main()
