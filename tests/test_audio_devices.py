import unittest
from unittest.mock import Mock, call, patch

from pycaw.constants import DEVICE_STATE, EDataFlow, ERole

from AeroGlass import AudioEndpoint, AudioVolumeWorker, AudioUtilities


class AudioDeviceTests(unittest.TestCase):
    def test_lists_active_inputs_and_outputs_with_current_defaults(self) -> None:
        enumerator = Mock()
        enumerator.GetDefaultAudioEndpoint.side_effect = [
            Mock(GetId=Mock(return_value="default-output")),
            Mock(GetId=Mock(return_value="default-input")),
        ]
        output_devices = [
            Mock(id="default-output", FriendlyName="Headset"),
            Mock(id="other-output", FriendlyName="Monitor"),
        ]
        input_devices = [
            Mock(id="default-input", FriendlyName="Headset microphone"),
        ]

        with (
            patch.object(AudioUtilities, "GetDeviceEnumerator", return_value=enumerator),
            patch.object(
                AudioUtilities,
                "GetAllDevices",
                side_effect=[output_devices, input_devices],
            ) as get_all_devices,
        ):
            outputs, inputs = AudioVolumeWorker._get_audio_devices()

        self.assertEqual(
            outputs,
            [
                AudioEndpoint("default-output", "Headset", True),
                AudioEndpoint("other-output", "Monitor", False),
            ],
        )
        self.assertEqual(
            inputs,
            [AudioEndpoint("default-input", "Headset microphone", True)],
        )
        self.assertEqual(
            get_all_devices.call_args_list,
            [
                call(
                    data_flow=EDataFlow.eRender.value,
                    device_state=DEVICE_STATE.ACTIVE.value,
                ),
                call(
                    data_flow=EDataFlow.eCapture.value,
                    device_state=DEVICE_STATE.ACTIVE.value,
                ),
            ],
        )

    def test_switches_all_windows_audio_roles(self) -> None:
        with patch.object(AudioUtilities, "SetDefaultDevice") as set_default_device:
            AudioVolumeWorker._set_default_audio_device("selected-device")

        set_default_device.assert_called_once_with(
            "selected-device",
            roles=[ERole.eConsole, ERole.eMultimedia, ERole.eCommunications],
        )


if __name__ == "__main__":
    unittest.main()
