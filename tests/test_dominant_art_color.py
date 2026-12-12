import unittest

from PyQt6.QtGui import QColor, QImage

from AeroGlass import _dominant_art_color


class DominantArtColorTests(unittest.TestCase):
    def test_selects_the_most_common_saturated_cover_color(self) -> None:
        image = QImage(24, 24, QImage.Format.Format_RGB32)
        image.fill(QColor("#2040E0"))
        for y in range(24):
            for x in range(16):
                image.setPixelColor(x, y, QColor("#E02020"))

        color = _dominant_art_color(image)

        if color is None:
            self.fail("Se esperaba un color dominante.")
        self.assertGreater(color.red(), color.blue())

    def test_ignores_a_grayscale_cover(self) -> None:
        image = QImage(24, 24, QImage.Format.Format_RGB32)
        image.fill(QColor("#808080"))

        self.assertIsNone(_dominant_art_color(image))


if __name__ == "__main__":
    unittest.main()
