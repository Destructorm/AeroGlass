import json
import unittest
from unittest.mock import MagicMock, patch

import AeroGlass


class UpdateTests(unittest.TestCase):
    def test_latest_release_uses_the_bundled_executable_name(self) -> None:
        asset = {
            "name": "AeroGlass.exe",
            "browser_download_url": "https://github.com/Destructorm/App-HUD-Win/releases/download/v1.7.0/AeroGlass.exe",
            "digest": f"sha256:{'a' * 64}",
        }
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            {"tag_name": "v1.7.0", "assets": [asset]}
        ).encode("utf-8")

        with (
            patch.object(AeroGlass.sys, "frozen", True, create=True),
            patch("AeroGlass.urllib.request.urlopen", return_value=response),
            patch.object(AeroGlass, "descargar_e_instalar") as install,
        ):
            AeroGlass.comprobar_actualizaciones()

        install.assert_called_once_with(
            asset["browser_download_url"],
            asset["digest"],
        )


if __name__ == "__main__":
    unittest.main()
