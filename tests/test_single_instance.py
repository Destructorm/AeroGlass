import unittest
from unittest.mock import MagicMock, patch

from AeroGlass import _acquire_single_instance_mutex


class SingleInstanceMutexTests(unittest.TestCase):
    def test_first_instance_acquires_mutex(self) -> None:
        kernel32 = MagicMock()
        kernel32.CreateMutexW.return_value = 123

        with patch("AeroGlass.ctypes.get_last_error", return_value=0):
            acquired, handle, returned_kernel32 = (
                _acquire_single_instance_mutex(kernel32)
            )

        self.assertTrue(acquired)
        self.assertEqual(handle, 123)
        self.assertIs(returned_kernel32, kernel32)
        kernel32.CloseHandle.assert_not_called()

    def test_second_instance_closes_duplicate_mutex_handle(self) -> None:
        kernel32 = MagicMock()
        kernel32.CreateMutexW.return_value = 456

        with patch("AeroGlass.ctypes.get_last_error", return_value=183):
            acquired, handle, returned_kernel32 = (
                _acquire_single_instance_mutex(kernel32)
            )

        self.assertFalse(acquired)
        self.assertIsNone(handle)
        self.assertIs(returned_kernel32, kernel32)
        kernel32.CloseHandle.assert_called_once_with(456)


if __name__ == "__main__":
    unittest.main()
